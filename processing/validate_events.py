"""영어·아랍어 기사 원문을 근거로 한국어 사건 요약을 검증한다."""

import argparse
import json
import sqlite3
import urllib.request
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import database
from core.config import DB_PATH
from core import analysis_state as refresh
from core.pipeline_result import reported

OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL = "gemma3:12b"

SYSTEM_PROMPT = """
You are a strict multilingual fact-checking assistant.

Compare a Korean news summary against the supplied
Arabic and/or English RSS titles and descriptions.

Rules:
1. Use ONLY the supplied titles and descriptions as evidence.
2. Check whether the Korean summary preserves the original meaning.
3. Detect incorrect countries, people, organizations, places,
   numbers, dates, and events.
4. Check whether causal relationships are supported by the sources.
5. Detect allegations or claims presented as confirmed facts.
6. Detect information added without support from the sources.
7. Multiple articles about the same event may provide
   complementary evidence.
8. Do not use external knowledge.
9. Do not rewrite the summary.
10. If an error exists, explain it briefly in Korean.
11. If every factual claim is supported, return valid=true.

Return JSON only:
{"valid": true, "errors": []}

For an invalid summary:
{"valid": false, "errors": ["Brief explanation in Korean"]}
"""


# 1. 검증 결과 저장 테이블 준비

def prepare_db(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS news_event_validation (
            group_id INTEGER PRIMARY KEY,
            is_valid INTEGER NOT NULL CHECK (is_valid IN (0, 1)),
            errors TEXT NOT NULL,
            FOREIGN KEY (group_id)
                REFERENCES news_event_groups(id)
        )
    """)


# 2. 검증하지 않은 요약과 원문 조회

def load_pending_events(connection, target_date):
    rows = connection.execute(refresh.inputs(connection, 'summaries', 'validation') + """
        SELECT
            g.id,
            s.summary_ko,
            a.title,
            a.description,
            m.language
        FROM news_event_groups AS g
        JOIN active_summaries AS s
            ON g.id = s.group_id
        JOIN news_event_members AS m
            ON g.id = m.group_id
        JOIN articles AS a
            ON m.language = 'ar'
            AND m.article_url = a.url
        LEFT JOIN active_validation AS v
            ON g.id = v.group_id
        WHERE g.target_date = ?
          AND v.group_id IS NULL

        UNION ALL

        SELECT
            g.id,
            s.summary_ko,
            a.title,
            a.description,
            m.language
        FROM news_event_groups AS g
        JOIN active_summaries AS s
            ON g.id = s.group_id
        JOIN news_event_members AS m
            ON g.id = m.group_id
        JOIN english_articles AS a
            ON m.language = 'en'
            AND m.article_url = a.url
        LEFT JOIN active_validation AS v
            ON g.id = v.group_id
        WHERE g.target_date = ?
          AND v.group_id IS NULL

        ORDER BY 1
    """, (target_date, target_date)).fetchall()

    events = {}

    for group_id, summary, title, description, language in rows:
        if group_id not in events:
            events[group_id] = {
                "summary": summary,
                "articles": [],
            }

        events[group_id]["articles"].append({
            "title": title,
            "description": description or "",
            "language": language,
        })

    return events


# 3. Gemma3로 원문과 요약 비교

def validate_event(articles, summary):
    sources = "\n\n".join(
        f"Article {index} ({article['language']}):\n"
        f"Title: {article['title']}\n"
        f"Description: {article['description']}"
        for index, article in enumerate(articles, start=1)
    )

    content = (
        f"Source articles:\n{sources}\n\n"
        f"Korean summary:\n{summary}"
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

    with urllib.request.urlopen(request, timeout=180) as response:
        result = json.load(response)

    validation = json.loads(result["message"]["content"])

    is_valid = validation.get("valid")
    errors = validation.get("errors")

    if not isinstance(is_valid, bool):
        raise ValueError("valid 값이 올바르지 않습니다.")

    if not isinstance(errors, list) or not all(
        isinstance(error, str) for error in errors
    ):
        raise ValueError("errors 값이 올바르지 않습니다.")

    return is_valid, errors


# 4. 검증 결과 저장

@reported("validate_events")
def main(progress):
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", required=True)
    args = parser.parse_args()

    with database.session(DB_PATH) as connection:
        prepare_db(connection)
        events, tokens = refresh.batch(
            connection, load_pending_events, args.date
        )

        counts = progress.start("event", len(events))
        print(f"검증 대상: {len(events)}개 사건\n")

        for index, (group_id, event) in enumerate(
            events.items(), start=1
        ):
            if not refresh.claim(connection, group_id, tokens, progress, counts):
                continue
            try:
                is_valid, errors = validate_event(
                    event["articles"],
                    event["summary"],
                )
            except Exception as error:
                refresh.model_failure(connection, group_id, tokens[group_id], progress, counts, error)
                continue

            with refresh.save(connection, group_id, tokens[group_id], progress, counts) as draft:
                if draft is None:
                    continue
                if draft:
                    if is_valid:
                        refresh.publish(connection, group_id, event["summary"], errors)
                    else:
                        refresh.reject(connection, group_id, errors)
                else:
                    database.require_one(connection.execute("""
                        INSERT INTO news_event_validation (
                            group_id, is_valid, errors
                        )
                        VALUES (?, ?, ?)
                    """, (
                        group_id,
                        int(is_valid),
                        json.dumps(errors, ensure_ascii=False),
                    )))
                    if is_valid:
                        refresh.mark_current(connection, group_id)
            progress.count("passed" if is_valid else "rejected")

            print(
                f"[{index}/{len(events)}] "
                f"그룹 {group_id} | "
                f"{'PASS' if is_valid else 'FAIL'}"
            )

            for error in errors:
                print(f"  - {error}")


if __name__ == "__main__":
    raise SystemExit(main())
