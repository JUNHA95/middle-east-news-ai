"""추가 처리가 필요한 기사 발행일과 사건 분석 날짜를 조회한다."""

from core import database
from core.config import DB_PATH
from search.news_by_date import to_kst
from core import analysis_state as refresh


def table_exists(connection, name):
    return connection.execute("""
        SELECT 1
        FROM sqlite_master
        WHERE type = 'table' AND name = ?
    """, (name,)).fetchone() is not None


# 1. 아직 그룹에 연결되지 않은 기사 발행일 조회

def pending_article_dates(connection, target_date):
    dates = set()
    invalid_dates = 0

    has_groups = table_exists(connection, "news_event_groups")
    has_members = table_exists(connection, "news_event_members")

    if has_groups != has_members:
        raise ValueError("사건 그룹 테이블 구조 불일치")

    linked = set()

    if has_groups:
        linked = set(connection.execute("""
            SELECT g.target_date, m.article_url
            FROM news_event_groups AS g
            JOIN news_event_members AS m
                ON g.id = m.group_id
        """).fetchall())

    sources = (
        ("articles", "arabic_relevance"),
        ("english_articles", "english_relevance"),
    )

    for article_table, relevance_table in sources:
        if not table_exists(connection, relevance_table):
            continue

        rows = connection.execute(f"""
            SELECT a.url, a.published_at
            FROM {article_table} AS a
            JOIN {relevance_table} AS r
                ON a.id = r.article_id
            WHERE r.is_related = 1
        """)

        for url, published_at in rows:
            try:
                day = to_kst(published_at).date().isoformat()
            except (TypeError, ValueError, IndexError, OverflowError):
                invalid_dates += 1
                continue

            if day <= target_date and (day, url) not in linked:
                dates.add(day)

    return dates, invalid_dates


# 2. 분석이 완료되지 않은 사건의 날짜 조회

def pending_analysis_dates(connection, target_date, minimum):
    if not table_exists(connection, "news_event_groups"):
        return set()

    fields = {
        "importance": "group_id, importance, reason",
        "summaries": "group_id, summary_ko",
        "validation": "group_id, is_valid, errors",
    }

    parts = []

    for name, columns in fields.items():
        if table_exists(connection, f"news_event_{name}"):
            parts.append(refresh.inputs(connection, name)[5:])
        else:
            empty_columns = ", ".join(
                f"NULL AS {column.strip()}"
                for column in columns.split(",")
            )

            if refresh.installed(connection):
                draft_fields, present = refresh._FIELDS[name]
                parts.append(f"""
                    active_{name} AS (
                        SELECT group_id, {draft_fields}
                        FROM news_event_refresh
                        WHERE state NOT IN ('base','current','verified')
                          AND {present}
                    )
                """)
            else:
                parts.append(f"""
                    active_{name} AS (
                        SELECT {empty_columns} WHERE 0
                    )
                """)

    rows = connection.execute(
        "WITH " + ", ".join(parts) + """
        SELECT DISTINCT g.target_date
        FROM news_event_groups AS g
        LEFT JOIN active_importance AS i
            ON g.id = i.group_id
        LEFT JOIN active_summaries AS s
            ON g.id = s.group_id
        LEFT JOIN active_validation AS v
            ON g.id = v.group_id
        WHERE g.target_date <= ?
          AND (
              i.group_id IS NULL
              OR (i.importance >= ? AND s.group_id IS NULL)
              OR (s.group_id IS NOT NULL AND v.group_id IS NULL)
              OR (s.group_id IS NOT NULL AND v.is_valid = 0)
          )
        """,
        (target_date, minimum),
    )

    return {row[0] for row in rows}


# 3. 최종 처리 날짜 선정

def discover_dates(target_date, minimum):
    with database.session(DB_PATH, read_only=True) as connection:
        with refresh.read_snapshot(connection):
            article_dates, invalid_dates = pending_article_dates(
                connection, target_date
            )

            analysis_dates = pending_analysis_dates(
                connection, target_date, minimum
            )

    dates = {target_date} | article_dates | analysis_dates

    return {
        "dates": sorted(dates),
        "article_dates": sorted(article_dates),
        "analysis_dates": sorted(analysis_dates),
        "invalid_publication_dates": invalid_dates,
    }
