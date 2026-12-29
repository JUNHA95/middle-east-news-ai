"""기존 추출 결과를 재사용해 사건 경계 검증을 수행한다."""

import json
from itertools import combinations

from processing.extract_events import extract, source_hash
from processing.validate_event_boundaries import validate_boundary
from processing.verify_event_boundaries import verify_boundaries
from processing.store_event_boundaries import save_article_results


def load_saved_events(conn, article):
    """현재 RSS 원문과 일치하는 기존 사건 추출 결과를 읽는다."""
    digest = source_hash(article)

    rows = conn.execute("""
        SELECT event_index, event_title,
               related_facts_json, evidence_json
        FROM extracted_news_events
        WHERE language = ?
          AND article_url = ?
          AND source_hash = ?
        ORDER BY event_index
    """, (
        article["language"], article["url"], digest
    )).fetchall()

    if not rows:
        return None

    events = []

    for row in rows:
        title = row[1]
        facts = json.loads(row[2])
        evidence = json.loads(row[3])
        events.append((title, facts, evidence))

    return events


def boundary_results_exist(conn, article, event_count):
    """현재 사건 수에 필요한 경계 검증 결과가 모두 저장됐는지 확인한다."""
    digest = source_hash(article)
    expected = event_count * (event_count - 1) // 2

    count = conn.execute("""
        SELECT COUNT(*)
        FROM event_boundary_decisions
        WHERE language = ?
          AND article_url = ?
          AND source_hash = ?
    """, (
        article["language"], article["url"], digest
    )).fetchone()[0]

    return count == expected


def process_article(conn, article):
    """기존 결과 재사용 → 필요할 때만 모델 호출 → 저장."""

    events = load_saved_events(conn, article)

    if events is None:
        events = extract(article)
        extraction_source = "new"
    else:
        extraction_source = "cached"

    if (
        extraction_source == "cached"
        and boundary_results_exist(conn, article, len(events))
    ):
        return {
            "status": "cached",
            "events": len(events),
            "extraction_source": extraction_source,
        }

    digest = source_hash(article)

    previous_version = conn.execute("""
        SELECT 1
        FROM extracted_news_events
        WHERE language = ?
          AND article_url = ?
          AND source_hash != ?
        LIMIT 1
    """, (
        article["language"], article["url"], digest
    )).fetchone()

    model_decisions = {}

    for a, b in combinations(range(len(events)), 2):
        model_decisions[(a, b)] = validate_boundary(
            article, events[a], events[b]
        )

    verified = verify_boundaries(
        article, events, model_decisions
    )

    conn.execute("SAVEPOINT version_review_save")

    try:
        save_article_results(
            conn, article, events, model_decisions, verified
        )

        if previous_version and extraction_source == "new":
            conn.execute("""
                INSERT INTO event_extraction_reviews (
                    language, article_url, source_hash,
                    error_type, error_message, review_status
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(language, article_url, source_hash)
                DO NOTHING
            """, (
                article["language"],
                article["url"],
                digest,
                "source_version_changed",
                "Previous extraction version exists",
                "review_required",
            ))

        conn.execute("RELEASE SAVEPOINT version_review_save")

    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT version_review_save")
        conn.execute("RELEASE SAVEPOINT version_review_save")
        raise

    return {
        "status": "processed",
        "events": len(events),
        "boundaries": len(model_decisions),
        "extraction_source": extraction_source,
    }
