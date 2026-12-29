"""이전 영어 기사 요약을 기사 자료와 대조해 english_validation에 판정 결과를 저장한다."""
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
You are a strict fact-checking assistant.

Compare a Korean news summary against its English RSS title and description.

Rules:
1. Use ONLY the supplied English title and description as evidence.
2. Check whether the Korean summary preserves the original meaning.
3. Detect incorrect countries, people, organizations, places, numbers, and events.
4. Detect claims presented as confirmed facts.
5. Detect information added without support from the source.
6. Do not use external knowledge.
7. Do not rewrite the summary.
8. If an error exists, explain it briefly in Korean.
9. If the summary is fully supported, return valid=true.

Return JSON only:
{
  "valid": true,
  "errors": []
}

For an invalid summary, return:
{
  "valid": false,
  "errors": ["Brief explanation in Korean"]
}
"""


# 2. 검증 결과 저장 테이블 생성
def prepare_db(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS english_validation (
            article_id INTEGER PRIMARY KEY,
            is_valid INTEGER NOT NULL CHECK (is_valid IN (0, 1)),
            errors TEXT NOT NULL,
            FOREIGN KEY(article_id) REFERENCES english_articles(id)
        )
    """)


# 3. 검증할 기사와 요약 조회
def load_articles(connection):
    return connection.execute("""
        SELECT
            a.id,
            a.title,
            a.description,
            s.summary_ko
        FROM english_articles AS a
        JOIN english_relevance AS r
            ON a.id = r.article_id
        JOIN english_analysis AS s
            ON a.id = s.article_id
        WHERE r.is_related = 1
        ORDER BY a.id
    """).fetchall()


# 4. Ollama에 원문과 요약 비교 요청
def validate_article(title, description, summary):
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
                    f"English title:\n{title}\n\n"
                    f"English RSS description:\n{description or ''}\n\n"
                    f"Korean summary:\n{summary}"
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


# 5. 검증 결과 저장
@standalone_writer
def main():
    with database.session(DB_PATH) as connection:
        connection.row_factory = sqlite3.Row

        prepare_db(connection)
        articles = load_articles(connection)

        print(f"[검증 대상] {len(articles)}건\n")

        for article in articles:
            try:
                is_valid, errors = validate_article(
                    article["title"],
                    article["description"],
                    article["summary_ko"],
                )

            except Exception as error:
                print(f"[실패] {article['title']}")
                print(f"  오류: {error}")
                continue

            with database.atomic(connection):
                database.check_article(connection, "en", article["id"], article["title"], article["description"])
                if not connection.execute("""
                    SELECT 1 FROM english_analysis s
                    JOIN english_relevance r ON s.article_id=r.article_id
                    WHERE s.article_id=? AND s.summary_ko=? AND r.is_related=1
                """, (article["id"], article["summary_ko"])).fetchone():
                    raise sqlite3.IntegrityError("검증 입력 변경")
                database.require_one(connection.execute("""
                    INSERT INTO english_validation
                    (article_id, is_valid, errors)
                    VALUES (?, ?, ?)
                    ON CONFLICT(article_id) DO UPDATE SET
                        is_valid = excluded.is_valid,
                        errors = excluded.errors
                """, (
                    article["id"],
                    int(is_valid),
                    json.dumps(errors, ensure_ascii=False),
                )))

            status = "통과" if is_valid else "검토 필요"
            print(f"[{status}] {article['title']}")

            for error in errors:
                print(f"  - {error}")

        total, passed = connection.execute("""
            SELECT COUNT(*), COALESCE(SUM(is_valid), 0)
            FROM english_validation
        """).fetchone()

        print("\n[검증 결과]")
        print(f"검증 완료: {total}건")
        print(f"통과: {passed}건")
        print(f"검토 필요: {total - passed}건")



if __name__ == "__main__":
    raise SystemExit(main())
