"""검증 실패한 사건 요약을 수정하고 다시 검증한다."""

import argparse
import json
import sqlite3
import urllib.request
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import database
from core.config import DB_PATH, MAX_RETRIES
from core import analysis_state as refresh
from core.pipeline_result import reported, complete

from processing.summarize_events import (
    MODEL,
    OLLAMA_URL,
    SYSTEM_PROMPT,
)
from processing.validate_events import validate_event


# 1. 검증 실패한 사건과 원문 조회

def load_failed_events(connection, target_date):
    rows = connection.execute(refresh.inputs(connection, 'summaries', 'validation') + """
        SELECT
            g.id,
            s.summary_ko,
            v.errors,
            a.title,
            a.description,
            m.language
        FROM news_event_groups AS g
        JOIN active_summaries AS s ON g.id = s.group_id
        JOIN active_validation AS v ON g.id = v.group_id
        JOIN news_event_members AS m ON g.id = m.group_id
        JOIN articles AS a
            ON m.language = 'ar' AND m.article_url = a.url
        WHERE g.target_date = ? AND v.is_valid = 0

        UNION ALL

        SELECT
            g.id,
            s.summary_ko,
            v.errors,
            a.title,
            a.description,
            m.language
        FROM news_event_groups AS g
        JOIN active_summaries AS s ON g.id = s.group_id
        JOIN active_validation AS v ON g.id = v.group_id
        JOIN news_event_members AS m ON g.id = m.group_id
        JOIN english_articles AS a
            ON m.language = 'en' AND m.article_url = a.url
        WHERE g.target_date = ? AND v.is_valid = 0

        ORDER BY 1
    """, (target_date, target_date)).fetchall()

    events = {}

    for group_id, summary, errors_json, title, description, language in rows:
        if group_id not in events:
            events[group_id] = {
                "summary": summary,
                "errors": json.loads(errors_json),
                "articles": [],
            }

        events[group_id]["articles"].append({
            "title": title,
            "description": description or "",
            "language": language,
        })

    return events


# 2. 기존 오류를 참고해 요약 재생성

def regenerate_summary(articles, previous_summary, errors):
    sources = "\n\n".join(
        f"Article {index} ({article['language']}):\n"
        f"Title: {article['title']}\n"
        f"Description: {article['description']}"
        for index, article in enumerate(articles, start=1)
    )

    content = (
        f"Source articles:\n{sources}\n\n"
        f"Previous Korean summary:\n{previous_summary}\n\n"
        f"Validation errors:\n"
        f"{json.dumps(errors, ensure_ascii=False)}\n\n"
        "Rewrite the summary in 1-2 Korean sentences. "
        "Correct all validation errors. "
        "Do not add unsupported information."
    )

    payload = {
        "model": MODEL,
        "stream": False,
        "format": "json",
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": content},
        ],
    }

    request = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with urllib.request.urlopen(request, timeout=120) as response:
        result = json.load(response)

    summary = json.loads(result["message"]["content"]).get("summary_ko")

    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("재생성된 요약이 비어 있습니다.")

    return summary.strip()


# 3. 재생성 → 검증 → 결과 저장

@reported("retry_events")
def main(progress):
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", required=True)
    parser.add_argument("--max-retries", type=int, default=MAX_RETRIES)
    args = parser.parse_args()

    if args.max_retries < 1:
        parser.error("--max-retries는 1 이상이어야 합니다.")

    with database.session(DB_PATH) as connection:
        events, tokens = refresh.batch(
            connection, load_failed_events, args.date
        )

        counts = progress.start("event", len(events))
        print(f"재검증 대상: {len(events)}개 사건\n")

        for group_id, event in events.items():
            if not refresh.claim(connection, group_id, tokens, progress, counts):
                continue
            summary = event["summary"]
            errors = event["errors"]

            for attempt in range(1, args.max_retries + 1):
                progress.count("attempts")
                progress.scope = "model"
                try:
                    candidate = regenerate_summary(
                        event["articles"], summary, errors
                    )

                    is_valid, new_errors = validate_event(
                        event["articles"], candidate
                    )

                except Exception as error:
                    refresh.model_failure(connection, group_id, tokens[group_id],
                                          progress, counts, error, attempt=attempt)
                    break

                progress.scope = "output"
                print(
                    f"그룹 {group_id} | 시도 {attempt} | "
                    f"{'PASS' if is_valid else 'FAIL'}"
                )
                print(f"요약: {candidate}")

                if is_valid:
                    progress.scope = "database"
                    with refresh.save(connection, group_id, tokens[group_id], progress, counts) as draft:
                        if draft is None:
                            break
                        if draft:
                            refresh.publish(connection, group_id, candidate, [])
                        else:
                            updated = connection.execute("""
                                UPDATE news_event_summaries
                                SET summary_ko = ?
                                WHERE group_id = ?
                            """, (candidate, group_id))

                            if updated.rowcount != 1:
                                raise sqlite3.IntegrityError("요약 갱신 대상 불일치")
                            updated = connection.execute("""
                                UPDATE news_event_validation
                                SET is_valid = 1, errors = '[]'
                                WHERE group_id = ?
                            """, (group_id,))

                            if updated.rowcount != 1:
                                raise sqlite3.IntegrityError("검증 갱신 대상 불일치")
                            refresh.mark_current(connection, group_id)
                    progress.count("corrected")
                    progress.scope = "output"
                    print("수정된 요약 저장 완료\n")
                    break

                summary = candidate
                errors = new_errors

                for error in errors:
                    print(f"  - {error}")

            else:
                if tokens[group_id][2] == "running":
                    with refresh.save(connection, group_id, tokens[group_id], progress, counts) as draft:
                        if draft is None:
                            continue
                        refresh.reject(connection, group_id, event["errors"])
                else:
                    complete(counts)
                progress.count("unresolved")
                print(f"그룹 {group_id}: 재검증 통과 실패\n")


if __name__ == "__main__":
    raise SystemExit(main())
