"""영어 뉴스의 중동 관련성을 Ollama로 판단하고 SQLite에 저장한다."""

import json
import sqlite3
import urllib.request
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import database
from core.config import DB_PATH
from core.pipeline_result import reported, complete

OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL = "qwen3:14b"

SYSTEM_PROMPT = """
You classify whether a news article directly concerns
the Middle East and North Africa (MENA).

Use only the supplied title and RSS description.

Rules:
1. Return true for articles directly concerning:
   Algeria, Bahrain, Egypt, Iran, Iraq, Israel, Jordan,
   Kuwait, Lebanon, Libya, Mauritania, Morocco, Oman,
   Palestine, Qatar, Saudi Arabia, Syria, Tunisia,
   Turkey, United Arab Emirates, or Yemen.

2. Include Gaza, the West Bank, and the Strait of Hormuz.

3. Include events outside MENA only when they directly
   concern the region's politics, diplomacy, security,
   economy, energy, society, or culture.

4. Do not classify an article as related merely because
   Arab or Muslim people appear in it.

5. Return false for unrelated international news.

6. Use only the information provided.
   Do not invent facts.

Return JSON only:
{"is_related": true}
"""


# 1. 분석 결과를 저장할 테이블 준비
def prepare_db(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS english_relevance (
            article_id INTEGER PRIMARY KEY,
            is_related INTEGER NOT NULL CHECK (is_related IN (0, 1)),
            reason TEXT NOT NULL,
            FOREIGN KEY(article_id) REFERENCES english_articles(id)
        )
    """)


# 2. 아직 판단하지 않은 기사 가져오기
def load_pending_articles(connection):
    return connection.execute("""
        SELECT a.id, a.title, a.description
        FROM english_articles AS a
        LEFT JOIN english_relevance AS r
            ON a.id = r.article_id
        WHERE r.article_id IS NULL
        ORDER BY a.id
    """).fetchall()


# 3. Ollama에 관련성 판단 요청
def classify_article(title, description):
    payload = {
        "model": MODEL,
        "stream": False,
        "think": False,
        "format": "json",
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    f"Title:\n{title}\n\n"
                    f"RSS description:\n{description}"
                ),
            },
        ],
    }

    request = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with urllib.request.urlopen(request, timeout=120) as response:
        result = json.load(response)

    analysis = json.loads(result["message"]["content"])

    is_related = analysis.get("is_related")

    if not isinstance(is_related, bool):
        raise ValueError("is_related는 true 또는 false여야 합니다.")

    return is_related

# 4. 기사별 판단 결과 저장
@reported("classify_english")
def main(progress):
    with database.session(DB_PATH) as connection:
        connection.row_factory = sqlite3.Row

        prepare_db(connection)
        articles = load_pending_articles(connection)
        counts = progress.start("article", len(articles))

        print(f"[분석 대상] {len(articles)}건\n")

        for article in articles:
            progress.scope = "model"
            try:
                is_related = classify_article(
                    article["title"],
                    article["description"],
                )
            except Exception as error:
                if isinstance(error, sqlite3.Error):
                    raise
                progress.record(error, article_id=article["id"])
                complete(counts, failed=True)
                continue

            progress.scope = "database"
            with database.atomic(connection, progress):
                database.check_article(connection, "en", article["id"], article["title"], article["description"], pending=True)
                database.require_one(connection.execute("""
                    INSERT INTO english_relevance
                    (article_id, is_related, reason)
                    VALUES (?, ?, '')
                    ON CONFLICT(article_id) DO UPDATE SET
                        is_related = excluded.is_related,
                        reason = excluded.reason
                """, (
                    article["id"],
                    int(is_related),
                )))
            complete(counts)
            progress.count("related" if is_related else "unrelated")
            progress.scope = "output"

            status = "관련" if is_related else "무관"
            print(f"[{status}] {article['title']}")

        progress.scope = "database_statistics"
        total, related = connection.execute("""
            SELECT COUNT(*), COALESCE(SUM(is_related), 0)
            FROM english_relevance
        """).fetchone()

        print("\n[중동 관련성 판단 결과]")
        print(f"분석 완료: {total}건")
        print(f"중동 관련: {related}건")
        print(f"중동 무관: {total - related}건")


if __name__ == "__main__":
    raise SystemExit(main())
