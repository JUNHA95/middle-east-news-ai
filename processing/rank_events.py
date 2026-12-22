"""사건별 중요도를 Qwen3로 평가하고 SQLite에 저장한다."""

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
MODEL = "qwen3:14b"

SYSTEM_PROMPT = """
You evaluate the news importance of events concerning
the Middle East and North Africa.

Evaluate importance for a Korean-language daily briefing
about major regional developments.

Score each event from 1 to 5.

5: Major wars, large-scale conflicts, critical diplomatic
   or security developments, or events with major regional impact.
4: Significant government policies, diplomatic relations,
   economic developments, or major social consequences.
3: Meaningful developments affecting a country or local region.
2: Events with limited impact.
1: General information, entertainment, sports, or minor events.

Rules:
- Evaluate the event itself, not the number of articles.
- Consider political, diplomatic, security, economic,
  and social significance.
- Use only the supplied article information.
- Do not invent facts.
- If information is insufficient, avoid assigning
  an unjustifiably high score.
- Return JSON only.

Required JSON:
{"importance": 3, "reason": "Brief explanation in Korean"}
"""


# 1. 중요도 저장 테이블 준비

def prepare_db(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS news_event_importance (
            group_id INTEGER PRIMARY KEY,
            importance INTEGER NOT NULL
                CHECK (importance BETWEEN 1 AND 5),
            reason TEXT NOT NULL,
            FOREIGN KEY (group_id)
                REFERENCES news_event_groups(id)
        )
    """)


# 2. 아직 평가하지 않은 사건과 소속 기사 조회

def load_pending_events(connection, target_date):
    rows = connection.execute(refresh.inputs(connection, 'importance') + """
        SELECT
            g.id,
            a.title,
            a.description,
            m.language
        FROM news_event_groups AS g
        JOIN news_event_members AS m
            ON g.id = m.group_id
        JOIN articles AS a
            ON m.language = 'ar'
            AND m.article_url = a.url
        LEFT JOIN active_importance AS i
            ON g.id = i.group_id
        WHERE g.target_date = ?
          AND i.group_id IS NULL

        UNION ALL

        SELECT
            g.id,
            a.title,
            a.description,
            m.language
        FROM news_event_groups AS g
        JOIN news_event_members AS m
            ON g.id = m.group_id
        JOIN english_articles AS a
            ON m.language = 'en'
            AND m.article_url = a.url
        LEFT JOIN active_importance AS i
            ON g.id = i.group_id
        WHERE g.target_date = ?
          AND i.group_id IS NULL

        ORDER BY 1
    """, (target_date, target_date)).fetchall()

    events = {}

    for group_id, title, description, language in rows:
        events.setdefault(group_id, []).append({
            "title": title,
            "description": description or "",
            "language": language,
        })

    return events


# 3. Qwen3로 중요도 평가

def evaluate_event(articles):
    content = "\n\n".join(
        f"Article {index} ({article['language']}):\n"
        f"Title: {article['title']}\n"
        f"Description: {article['description']}"
        for index, article in enumerate(articles, start=1)
    )

    payload = {
        "model": MODEL,
        "stream": False,
        "think": False,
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

    importance = analysis.get("importance")
    reason = analysis.get("reason")

    if type(importance) is not int or not 1 <= importance <= 5:
        raise ValueError("importance는 1~5 사이의 정수여야 합니다.")

    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("reason은 비어 있지 않은 문자열이어야 합니다.")

    return importance, reason.strip()


# 4. 평가 결과 저장

@reported("rank_events")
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
            connection, load_pending_events, args.date
        )

        counts = progress.start("event", len(events))
        print(f"중요도 평가 대상: {len(events)}개 사건\n")

        for index, (group_id, articles) in enumerate(
            events.items(), start=1
        ):
            if not refresh.claim(connection, group_id, tokens, progress, counts):
                continue
            try:
                importance, reason = evaluate_event(articles)
            except Exception as error:
                refresh.model_failure(connection, group_id, tokens[group_id], progress, counts, error)
                continue

            with refresh.save(connection, group_id, tokens[group_id], progress, counts) as draft:
                if draft is None:
                    continue
                if draft:
                    refresh.rank(connection, group_id, importance, reason, args.min_importance)
                else:
                    database.require_one(connection.execute("""
                        INSERT INTO news_event_importance (
                            group_id, importance, reason
                        )
                        VALUES (?, ?, ?)
                    """, (group_id, importance, reason)))
            if importance < args.min_importance:
                progress.count("below_threshold")

            print(
                f"[{index}/{len(events)}] "
                f"그룹 {group_id} | 중요도 {importance} | "
                f"{articles[0]['title']}"
            )


if __name__ == "__main__":
    raise SystemExit(main())
