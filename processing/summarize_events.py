"""중요 사건을 한국어 1~2문장으로 요약하고 SQLite에 저장한다."""

import argparse
import json
import sqlite3
import urllib.request
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import database
from core.config import DB_PATH, MIN_IMPORTANCE
from core import analysis_state as refresh
from core.pipeline_result import reported

OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL = "gemma3:12b"

SYSTEM_PROMPT = """
You summarize major Middle East and North Africa news events
for Korean readers.

Rules:
1. Write the summary in natural Korean.
2. Use only the supplied article titles and RSS descriptions.
3. Summarize each event in 1 or 2 sentences.
4. Include the most important development and relevant context.
5. Do not invent facts, numbers, dates, or quotations.
6. Clearly distinguish reported facts from allegations or claims.
7. Do not add information that is not supported by the articles.
8. If multiple articles describe the same event, combine them
   without repeating information.
9. Do not include opinions or predictions.

Return JSON only:
{"summary_ko": "Korean summary"}
"""


# 1. 요약 저장 테이블 준비

def prepare_db(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS news_event_summaries (
            group_id INTEGER PRIMARY KEY,
            summary_ko TEXT NOT NULL,
            FOREIGN KEY (group_id)
                REFERENCES news_event_groups(id)
        )
    """)


# 2. 중요도 기준에 맞는 미요약 사건 조회

def load_pending_events(connection, target_date, min_importance):
    rows = connection.execute(refresh.inputs(connection, 'importance', 'summaries') + """
        SELECT
            g.id,
            i.importance,
            a.title,
            a.description,
            m.language
        FROM news_event_groups AS g
        JOIN active_importance AS i
            ON g.id = i.group_id
        JOIN news_event_members AS m
            ON g.id = m.group_id
        JOIN articles AS a
            ON m.language = 'ar'
            AND m.article_url = a.url
        LEFT JOIN active_summaries AS s
            ON g.id = s.group_id
        WHERE g.target_date = ?
          AND i.importance >= ?
          AND s.group_id IS NULL

        UNION ALL

        SELECT
            g.id,
            i.importance,
            a.title,
            a.description,
            m.language
        FROM news_event_groups AS g
        JOIN active_importance AS i
            ON g.id = i.group_id
        JOIN news_event_members AS m
            ON g.id = m.group_id
        JOIN english_articles AS a
            ON m.language = 'en'
            AND m.article_url = a.url
        LEFT JOIN active_summaries AS s
            ON g.id = s.group_id
        WHERE g.target_date = ?
          AND i.importance >= ?
          AND s.group_id IS NULL

        ORDER BY 2 DESC, 1
    """, (
        target_date, min_importance,
        target_date, min_importance,
    )).fetchall()

    events = {}

    for group_id, importance, title, description, language in rows:
        if group_id not in events:
            events[group_id] = {
                "importance": importance,
                "articles": [],
            }

        events[group_id]["articles"].append({
            "title": title,
            "description": description or "",
            "language": language,
        })

    return events


# 3. Gemma3로 한국어 요약 생성

def summarize_event(articles):
    content = "\n\n".join(
        f"Article {index} ({article['language']}):\n"
        f"Title: {article['title']}\n"
        f"Description: {article['description']}"
        for index, article in enumerate(articles, start=1)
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

    analysis = json.loads(result["message"]["content"])
    summary = analysis.get("summary_ko")

    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("summary_ko가 비어 있습니다.")

    return summary.strip()


# 4. 요약 생성 및 저장

@reported("summarize_events")
def main(progress):
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", required=True)
    parser.add_argument("--min-importance", type=int, default=MIN_IMPORTANCE)
    args = parser.parse_args()

    if not 1 <= args.min_importance <= 5:
        parser.error("--min-importance는 1~5 사이여야 합니다.")

    with database.session(DB_PATH) as connection:
        prepare_db(connection)

        events, tokens = refresh.batch(
            connection, load_pending_events, args.date, args.min_importance
        )

        counts = progress.start("event", len(events))
        print(f"요약 대상: {len(events)}개 사건\n")

        for index, (group_id, event) in enumerate(
            events.items(), start=1
        ):
            if not refresh.claim(connection, group_id, tokens, progress, counts):
                continue
            try:
                summary = summarize_event(event["articles"])
            except Exception as error:
                refresh.model_failure(connection, group_id, tokens[group_id], progress, counts, error)
                continue

            with refresh.save(connection, group_id, tokens[group_id], progress, counts) as draft:
                if draft is None:
                    continue
                if draft:
                    refresh.summarize(connection, group_id, summary)
                else:
                    database.require_one(connection.execute("""
                        INSERT INTO news_event_summaries (
                            group_id, summary_ko
                        )
                        VALUES (?, ?)
                    """, (group_id, summary)))

            print(
                f"[{index}/{len(events)}] "
                f"그룹 {group_id} | 중요도 {event['importance']}"
            )
            print(f"요약: {summary}\n")


if __name__ == "__main__":
    raise SystemExit(main())
