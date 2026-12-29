"""날짜별 기사 처리 상태를 확인하고 그룹에 배정할 사건과 기존 그룹의 비교 자료를 준비한다."""

import json

from processing.extract_events import source_hash
from processing.run_event_boundary_pipeline import (
    load_saved_events,
    boundary_results_exist,
)


def table_exists(conn, name):
    return conn.execute("""
        SELECT 1 FROM sqlite_master
        WHERE type='table' AND name=?
    """, (name,)).fetchone() is not None





def requires_review(conn, article):
    if not table_exists(conn, "event_extraction_reviews"):
        return False

    return conn.execute("""
        SELECT 1
        FROM event_extraction_reviews
        WHERE language=?
          AND article_url=?
          AND source_hash=?
          AND review_status='review_required'
    """, (
        article["language"],
        article["url"],
        source_hash(article),
    )).fetchone() is not None


def extraction_complete(conn, article):
    if not table_exists(conn, "extracted_news_events"):
        return False

    if not table_exists(conn, "event_boundary_decisions"):
        return False

    events = load_saved_events(conn, article)

    if not events:
        return False

    if any(not event[2] for event in events):
        return False

    return boundary_results_exist(
        conn, article, len(events)
    )


# 같은 날짜의 언어와 URL 조합별로 추출 필요, 재사용 가능, 검토 대기 목록을 나눈다.
def select_articles(conn, articles, target_date):
    result = {
        "extract": [],
        "ready": [],
        "review": [],
    }

    seen = set()

    for article in articles:
        if article["published_date"] != target_date:
            continue

        key = (article["language"], article["url"])

        if key in seen:
            continue

        seen.add(key)

        if requires_review(conn, article):
            result["review"].append(article)
        elif extraction_complete(conn, article):
            result["ready"].append(article)
        else:
            result["extract"].append(article)

    return result


# 추출과 경계 검증이 끝난 자료에서 미배정 사건 목록과 그룹 ID별 기존 사건 목록을 반환한다.
def load_assignment_workset(conn, articles, target_date):
    selected = select_articles(conn, articles, target_date)

    if not selected["ready"]:
        return [], {}

    has_members = table_exists(
        conn, "news_extracted_event_members"
    )

    pending = []
    existing = {}

    for article in selected["ready"]:
        rows = conn.execute("""
            SELECT id, language, article_url,
                   event_title, related_facts_json,
                   evidence_json
            FROM extracted_news_events
            WHERE language=?
              AND article_url=?
              AND source_hash=?
            ORDER BY id
        """, (
            article["language"],
            article["url"],
            source_hash(article),
        )).fetchall()

        for row in rows:
            event_id, language, url, title, facts, evidence = row

            evidence = json.loads(evidence or "[]")
            facts = json.loads(facts or "[]")

            if not evidence:
                raise ValueError("원문 근거가 없는 사건입니다.")

            event = {
                "event_id": event_id,
                "language": language,
                "url": url,
                "title": title,
                "description": " ".join(facts + evidence),
            }

            membership = None

            if has_members:
                membership = conn.execute("""
                    SELECT m.group_id, g.target_date
                    FROM news_extracted_event_members AS m
                    JOIN news_event_groups AS g
                        ON g.id=m.group_id
                    WHERE m.extracted_event_id=?
                """, (event_id,)).fetchone()

            if membership is None:
                pending.append(event)

            else:
                group_id, group_date = membership

                if group_date != target_date:
                    raise ValueError("사건 그룹 날짜 불일치")

                existing.setdefault(group_id, []).append(event)

    return pending, existing
