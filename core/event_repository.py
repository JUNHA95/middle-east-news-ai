"""사건 그룹과 추출 사건을 연결해 분석용 근거와 검색 결과에 표시할 기사 출처를 조회한다."""

import json

from processing.extract_events import prepare_db as prepare_extraction_db
from grouping.event_membership import prepare_db as prepare_membership_db


# 1. SQLite VIEW 구성
def prepare_db(conn):
    if not conn.in_transaction:
        raise ValueError("명시적인 트랜잭션이 필요합니다.")

    prepare_extraction_db(conn)
    prepare_membership_db(conn)

    conn.execute("""
        CREATE VIEW IF NOT EXISTS news_event_source_inputs AS
        SELECT
            m.group_id,
            e.id AS event_id,
            e.language,
            e.article_url,
            'extracted_event' AS source_type,
            NULL AS source_title,
            NULL AS source_description,
            e.event_title,
            e.related_facts_json,
            e.evidence_json
        FROM news_extracted_event_members m
        JOIN extracted_news_events e
            ON m.extracted_event_id = e.id
    """)


# 2. JSON 데이터 변환
def decode_strings(value):
    if value is None:
        return []

    result = json.loads(value)

    if not isinstance(result, list) or not all(
        isinstance(item, str) for item in result
    ):
        raise ValueError("사건 데이터 형식이 올바르지 않습니다.")

    return result


# 3. 그룹별 사건 정보 조회
def load_group_sources(conn, group_id):
    rows = conn.execute("""
        SELECT
            group_id,
            event_id,
            language,
            article_url,
            source_type,
            source_title,
            source_description,
            event_title,
            related_facts_json,
            evidence_json
        FROM news_event_source_inputs
        WHERE group_id = ?
        ORDER BY source_type, language, article_url, event_id
    """, (group_id,)).fetchall()

    sources = []

    for row in rows:
        (
            gid, event_id, language, url, source_type,
            title, description, event_title,
            facts_json, evidence_json
        ) = row

        evidence = decode_strings(evidence_json)
        facts = decode_strings(facts_json)

        if not evidence or not any(
            text.strip() for text in evidence
        ):
            raise ValueError("원문 근거가 없는 사건입니다.")

        sources.append({
            "group_id": gid,
            "event_id": event_id,
            "language": language,
            "article_url": url,
            "source_type": source_type,
            "source_title": title,
            "source_description": description,
            "event_title": event_title,
            "related_facts": facts,
            "evidence": evidence,
        })

    return sources


def require_group_sources(conn, group_id):
    sources = load_group_sources(conn, group_id)

    if not sources:
        raise ValueError("그룹의 원문 근거가 없습니다.")

    return sources


def format_model_sources(sources, evidence_only=False):
    """AI 생성 정보와 원문 근거를 구분한다."""
    blocks = []

    for index, source in enumerate(sources, start=1):
        lines = [f"Source {index} ({source['language']}):"]

        if not evidence_only:
            lines.extend([
                "Target event title (scope only, NOT evidence):",
                source["event_title"] or "",
                "Target event facts (scope only, NOT evidence):",
                json.dumps(
                    source["related_facts"],
                    ensure_ascii=False,
                ),
            ])

        lines.extend([
            "Original RSS evidence excerpts (may contain other events):",
            json.dumps(
                source["evidence"],
                ensure_ascii=False,
            ),
        ])

        blocks.append("\n".join(lines))

    if not blocks:
        raise ValueError("모델에 전달할 원문 근거가 없습니다.")

    return "\n\n".join(blocks)


def source_view_exists(conn):
    return conn.execute("""
        SELECT 1 FROM sqlite_master
        WHERE type='view'
          AND name='news_event_source_inputs'
    """).fetchone() is not None


def load_source_links(conn, group_id):
    return [
        {"language": language, "url": url}
        for language, url in conn.execute("""
            SELECT DISTINCT language, article_url
            FROM news_event_source_inputs
            WHERE group_id=?
            ORDER BY article_url, language
        """, (group_id,))
    ]


def load_article_details(conn, group_id):
    sources = require_group_sources(conn, group_id)
    articles = []

    tables = {
        "ar": "articles",
        "en": "english_articles",
    }

    for source in sources:
        language = source["language"]
        url = source["article_url"]

        if language not in tables:
            raise ValueError("지원하지 않는 기사 언어입니다.")

        table = tables[language]

        row = conn.execute(
            f"SELECT title, published_at FROM {table} WHERE url=?",
            (url,),
        ).fetchone()

        if row is None:
            raise ValueError("원본 기사가 누락되었습니다.")

        articles.append({
            "language": language,
            "url": url,
            "title": row[0],
            "description": "\\n".join(source["evidence"]),
            "published_at": row[1],
            "event_id": source["event_id"],
            "event_title": source["event_title"],
            "evidence": source["evidence"],
            "source_type": "extracted_event",
        })

    return articles


EVENT_SCOPE_RULES = '\nEvent scope rules:\n\n- Target event titles and target event facts define\n  the intended scope, not factual evidence.\n- Original RSS evidence may contain multiple distinct events.\n- Do not assume that every fact in an evidence excerpt\n  belongs to the target event.\n- Use only evidence directly concerning the target event.\n- Include contextual facts only when original evidence\n  explicitly connects them to the target event.\n- Shared actors, countries, conflicts, dates, or articles\n  do not establish an event connection.\n- Never use AI-generated scope information as proof.\n- Do not treat unsupported scope claims as established facts.\n- For legacy articles without explicit event scope,\n  identify the central event from original RSS sources.\n'
