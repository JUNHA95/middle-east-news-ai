"""RSS 제목과 설명에서 사건별 제목, 관련 사실, 원문 근거를 추출해 경계 검증에 넘긴다."""

import argparse
import hashlib
import html
import json

from processing.source_evidence import (
    build_evidence_units,
    resolve_evidence,
)
from core import database
from core.config import DB_PATH
from search.news_by_date import search_news, validate_date

from core.config import EXTRACTION_MODEL as MODEL
from core.llm_client import invoke_chat
from core.config import OLLAMA_CHAT_URL as OLLAMA_URL

EXTRACTION_VERSION = "event-structured-v6-evidence-ids"

SYSTEM_PROMPT = """
You are a news event segmentation system.

Identify distinct real-world incidents from the complete RSS title
and description.

RULES:
1. First identify the underlying real-world occurrences.
2. Attach all related facts, casualties, causes, reactions,
   uncertainty, and conflicting reports to their occurrence.
3. A casualty report, reaction, or uncertainty is not automatically
   a separate event.
4. Do not split one incident into multiple events just because
   different sentences describe different aspects of it.
5. Separate incidents only when the supplied source supports
   their independence.
5a. Check every distinct action or occurrence mentioned in BOTH
    the title and description before finalizing the event list.
5b. Do not attach an independently identifiable occurrence to
    another event merely because they share a topic or appear
    in the same news update.
5c. A diplomatic statement and a separate physical incident,
    for example, must remain separate when both are supported.
5d. If a broad trend or overview lacks an identifiable occurrence,
    do not invent a specific incident.
5e. Never infer a causal relationship from proximity in the text.
6. Do not assume incidents are the same without evidence.
7. Do not invent details or relationships.
8. Preserve attribution and uncertainty.
9. Return the smallest defensible set of independent events.
10. Use only the supplied RSS title and description.
11. Select evidence_ids from the numbered RSS source units.
    Never write or paraphrase evidence quotations.
    Select only units that directly support the event.
    Do not assign unrelated units merely because they share a topic.
12. Related facts must be supported by the source.
13. Return JSON only.

Return JSON:
{
  "events": [
    {
      "event": "Concise description of the occurrence",
      "related_facts": ["Supporting fact from the source"],
      "evidence_ids": [1]
    }
  ]
}
"""


def prepare_db(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS extracted_news_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            language TEXT NOT NULL,
            article_url TEXT NOT NULL,
            source_hash TEXT NOT NULL,
            event_index INTEGER NOT NULL,
            event_title TEXT NOT NULL,
            evidence TEXT NOT NULL,
            related_facts_json TEXT,
            evidence_json TEXT,
            UNIQUE(language, article_url, source_hash, event_index)
        )
    """)

    columns = {
        row[1]
        for row in conn.execute(
            "PRAGMA table_info(extracted_news_events)"
        )
    }

    if "related_facts_json" not in columns:
        conn.execute("""
            ALTER TABLE extracted_news_events
            ADD COLUMN related_facts_json TEXT
        """)

    if "evidence_json" not in columns:
        conn.execute("""
            ALTER TABLE extracted_news_events
            ADD COLUMN evidence_json TEXT
        """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS event_extraction_reviews (
            language TEXT NOT NULL,
            article_url TEXT NOT NULL,
            source_hash TEXT NOT NULL,
            error_type TEXT NOT NULL,
            error_message TEXT NOT NULL,
            review_status TEXT NOT NULL DEFAULT 'review_required',
            PRIMARY KEY (language, article_url, source_hash)
        )
    """)



def normalize_source(text):
    """RSS에 포함된 HTML 특수문자를 실제 문자로 변환한다."""
    return html.unescape(text or "")


def source_hash(article):
    text = json.dumps(
        [
            EXTRACTION_VERSION,
            article["language"],
            normalize_source(article["title"]),
            normalize_source(article["description"]),
        ],
        ensure_ascii=False,
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# 사건별로 제목, 관련 사실 목록, RSS 근거 목록을 반환한다. 근거 번호가 잘못되면 한 번만 재시도한다.
def extract(article, retry_on_evidence=True):
    title = normalize_source(article["title"])
    description = normalize_source(article["description"])
    units = build_evidence_units(article)

    payload = {
        "model": MODEL,
        "stream": False,
        "think": False,
        "format": "json",
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps({
                "title": title,
                "description": description,
                "source_units": units,
            }, ensure_ascii=False)},
        ],
    }

    if not retry_on_evidence:
        payload["messages"].append({
            "role": "user",
            "content": (
                "Select valid integer evidence_ids from source_units. "
                "Every event must have at least one supporting ID. "
                "Do not generate evidence quotations."
            ),
        })

    result = invoke_chat(payload, url=OLLAMA_URL, timeout=240)

    data = json.loads(result["message"]["content"])
    events = data.get("events")

    if not isinstance(events, list) or not events:
        raise ValueError("사건 추출 결과가 비어 있거나 형식이 올바르지 않습니다.")

    valid = []

    for event in events:
        if not isinstance(event, dict):
            raise ValueError("사건 형식이 올바르지 않습니다.")

        event_title = event.get("event")
        facts = event.get("related_facts")
        evidence_ids = event.get("evidence_ids")

        if not isinstance(event_title, str) or not event_title.strip():
            raise ValueError("사건 설명이 비어 있습니다.")

        if not isinstance(facts, list) or any(
            not isinstance(item, str) or not item.strip()
            for item in facts
        ):
            raise ValueError("관련 정보 형식이 올바르지 않습니다.")

        try:
            evidence = resolve_evidence(units, evidence_ids)
        except ValueError:
            if retry_on_evidence:
                print(
                    "[근거 번호 검증] 잘못된 선택 — 1회 재추출",
                    flush=True,
                )
                return extract(article, retry_on_evidence=False)
            raise

        valid.append((
            event_title.strip(),
            [item.strip() for item in facts],
            [item.strip() for item in evidence],
        ))

    return valid


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", type=validate_date, required=True)
    args = parser.parse_args()

    articles = search_news(args.date, args.date)
    print(f"추출 대상 RSS 기사: {len(articles)}건", flush=True)

    with database.session(DB_PATH) as conn:
        prepare_db(conn)
        conn.commit()

        completed = 0
        skipped = 0

        for article in articles:
            digest = source_hash(article)

            existing = conn.execute("""
                SELECT 1
                FROM extracted_news_events
                WHERE language = ?
                  AND article_url = ?
                  AND source_hash = ?
                LIMIT 1
            """, (article["language"], article["url"], digest)).fetchone()

            if existing:
                skipped += 1
                continue

            try:
                events = extract(article)
            except ValueError as error:
                # 근거 또는 결과 형식 검증에 실패한 기사는
                # 정상 추출 결과로 저장하지 않고 검토 대상으로 남긴다.
                with database.atomic(conn):
                    conn.execute(
                        """
                        INSERT INTO event_extraction_reviews (
                            language, article_url, source_hash,
                            error_type, error_message, review_status
                        )
                        VALUES (?, ?, ?, ?, ?, 'review_required')
                        ON CONFLICT(language, article_url, source_hash)
                        DO UPDATE SET
                            error_type = excluded.error_type,
                            error_message = excluded.error_message,
                            review_status = excluded.review_status
                        """,
                        (
                            article["language"],
                            article["url"],
                            digest,
                            type(error).__name__,
                            str(error),
                        ),
                    )

                print(
                    f"검토 필요: {article['url']} | {error}",
                    flush=True,
                )
                continue

            with database.atomic(conn):
                for index, (title, facts, evidence) in enumerate(events):
                    conn.execute("""
                        INSERT INTO extracted_news_events (
                            language, article_url, source_hash,
                            event_index, event_title, evidence,
                            related_facts_json, evidence_json
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        article["language"],
                        article["url"],
                        digest,
                        index,
                        title,
                        evidence[0],
                        json.dumps(facts, ensure_ascii=False),
                        json.dumps(evidence, ensure_ascii=False),
                    ))

            completed += 1
            print(
                f"기사 처리: {completed} | 추출 사건: {len(events)}",
                flush=True,
            )

    print(f"완료: 신규 기사 {completed}건 / 기존 처리 {skipped}건")


if __name__ == "__main__":
    main()
