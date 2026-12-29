"""중동 관련 영어 기사를 기사별로 요약해 english_analysis에 저장한다. 사건 요약과 별도로 관리한다."""
import json
import sqlite3
import urllib.request
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core import database
from core.execution_lock import standalone_writer
from core.config import DB_PATH

# 1. 기본 설정
OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL = "gemma3:12b"

SYSTEM_PROMPT = """
You summarize English RSS news in Korean.

Rules:
1. Use only the supplied title and RSS description.
2. Write a concise Korean summary of 1-2 sentences.
3. If one sentence is sufficient, do not add another.
4. Preserve names, places, organizations, and numbers accurately.
5. Do not add information that is not explicitly stated in the input.
6. Distinguish reported facts from claims and allegations.
7. Use natural Korean expressions.
8. Do not add opinions, explanations, or background information.

Return JSON only:
{"summary_ko": "Korean summary"}
"""


# 2. 영어 기사 요약 저장 테이블 준비
def prepare_db(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS english_analysis (
            article_id INTEGER PRIMARY KEY,
            summary_ko TEXT NOT NULL,
            FOREIGN KEY(article_id) REFERENCES english_articles(id)
        )
    """)


# 3. MENA 관련 기사 중 아직 요약하지 않은 기사 조회
def load_pending_articles(connection):
    return connection.execute("""
        SELECT a.id, a.title, a.description, s.summary_ko
        FROM english_articles AS a
        JOIN english_relevance AS r
            ON a.id = r.article_id
        LEFT JOIN english_analysis AS s
            ON a.id = s.article_id
        WHERE r.is_related = 1
        ORDER BY a.id
    """).fetchall()


# 4. Ollama에 기사 요약 요청
def summarize_article(title, description):
    payload = {
        "model": MODEL,
        "stream": False,
        "think": False,
        "format": "json",
        "messages": [
            {
                "role": "system",
                "content": SYSTEM_PROMPT,
            },
            {
                "role": "user",
                "content": (
                    f"Title:\n{title}\n\n"
                    f"RSS description:\n{description or ''}"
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

    with urllib.request.urlopen(request, timeout=180) as response:
        result = json.load(response)

    analysis = json.loads(result["message"]["content"])
    summary = analysis.get("summary_ko")

    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("한국어 요약이 비어 있거나 형식이 올바르지 않습니다.")

    return summary.strip()


# 5. 기사별 요약 실행 및 저장
@standalone_writer
def main():
    with database.session(DB_PATH) as connection:
        connection.row_factory = sqlite3.Row

        prepare_db(connection)
        articles = load_pending_articles(connection)

        print(f"[요약 대상] {len(articles)}건\n")

        for article in articles:
            try:
                summary = summarize_article(
                    article["title"],
                    article["description"],
                )

            except Exception as error:
                print(f"[실패] {article['title']}")
                print(f"  오류: {error}\n")
                continue

            with database.atomic(connection):
                database.check_article(connection, "en", article["id"], article["title"], article["description"])
                row = connection.execute("""
                    SELECT s.summary_ko FROM english_relevance r
                    LEFT JOIN english_analysis s ON s.article_id=r.article_id
                    WHERE r.article_id=? AND r.is_related=1
                """, (article["id"],)).fetchone()
                if row is None or row[0] != article["summary_ko"]:
                    raise sqlite3.IntegrityError("요약 입력 변경")
                database.require_one(connection.execute("""
                    INSERT INTO english_analysis (article_id, summary_ko)
                    VALUES (?, ?)
                    ON CONFLICT(article_id) DO UPDATE SET
                        summary_ko = excluded.summary_ko
                """, (article["id"], summary)))

            print(f"[완료] {article['title']}")
            print(f"  요약: {summary}\n")

        total = connection.execute("""
            SELECT COUNT(*)
            FROM english_analysis AS s
            JOIN english_relevance AS r
                ON s.article_id = r.article_id
            WHERE r.is_related = 1
        """).fetchone()[0]

        print("[영어 기사 요약 결과]")
        print(f"MENA 관련 기사 요약 완료: {total}건")



if __name__ == "__main__":
    raise SystemExit(main())
