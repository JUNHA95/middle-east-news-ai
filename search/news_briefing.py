"""날짜별 주요 중동 뉴스를 한국어로 출력한다."""

import argparse
import sqlite3
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import database
from core.config import DB_PATH, MIN_IMPORTANCE
from core import analysis_state as refresh
from core.pipeline_result import reported, complete

try:
    from search.news_by_date import validate_date
except ModuleNotFoundError:
    from news_by_date import validate_date


# 1. 검증을 통과한 중요 사건 조회

def load_briefing(
    target_date,
    min_importance,
    *,
    end_date=None,
    limit=None,
):
    if end_date is None:
        end_date = target_date

    if target_date > end_date:
        raise ValueError("시작 날짜가 종료 날짜보다 늦을 수 없습니다.")

    if limit is not None and limit < 1:
        raise ValueError("limit은 1 이상이어야 합니다.")

    with database.session(DB_PATH, read_only=True) as connection:
        connection.row_factory = sqlite3.Row

        connection.execute("BEGIN")
        rows = connection.execute("""
            SELECT
                g.id AS group_id,
                g.target_date,
                g.representative_title,
                i.importance,
                s.summary_ko,
                m.language,
                m.article_url
            FROM news_event_groups AS g
            JOIN news_event_importance AS i
                ON g.id = i.group_id
            JOIN news_event_summaries AS s
                ON g.id = s.group_id
            JOIN news_event_validation AS v
                ON g.id = v.group_id
            JOIN news_event_members AS m
                ON g.id = m.group_id
            WHERE g.target_date BETWEEN ? AND ?
              AND i.importance >= ?
              AND v.is_valid = 1
        """ + refresh.visible(connection) + """
            ORDER BY i.importance DESC, g.target_date DESC, g.id, m.article_url
        """, (target_date, end_date, min_importance)).fetchall()

    events = {}

    for row in rows:
        group_id = row["group_id"]

        if group_id not in events:
            events[group_id] = {
                "group_id": group_id,
                "date": row["target_date"],
                "title": row["representative_title"],
                "importance": row["importance"],
                "summary": row["summary_ko"],
                "sources": [],
            }

        events[group_id]["sources"].append({
            "language": row["language"],
            "url": row["article_url"],
        })

    results = list(events.values())

    if limit is not None:
        return results[:limit]

    return results


# 2. 한국어 브리핑 출력

def print_briefing(target_date, events, counts=None):
    print(f"\n[{target_date} 중동 주요 뉴스 브리핑]")
    print(f"주요 사건: {len(events)}건\n")

    for index, event in enumerate(events, start=1):
        print(f"{index}. [중요도 {event['importance']}]")
        print(event["summary"])

        print("출처:")
        for source in event["sources"]:
            print(f"  - [{source['language']}] {source['url']}")

        print()
        if counts is not None:
            complete(counts)


# 3. 실행

@reported("news_briefing", read_only=True)
def main(progress):
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", type=validate_date, required=True)
    parser.add_argument(
        "--min-importance",
        type=int,
        default=MIN_IMPORTANCE,
    )
    args = parser.parse_args()

    if not 1 <= args.min_importance <= 5:
        parser.error("--min-importance는 1~5 사이여야 합니다.")

    events = load_briefing(args.date, args.min_importance)
    counts = progress.start("briefing", len(events))
    progress.scope = "output"
    print_briefing(args.date, events, counts)


if __name__ == "__main__":
    raise SystemExit(main())
