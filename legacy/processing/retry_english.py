import json
import sqlite3
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core import database
from core.execution_lock import standalone_writer
from core.config import DB_PATH

from legacy.processing.summarize_english import summarize_article
from legacy.processing.validate_english import validate_article

MAX_ATTEMPTS = 3


# 1. 검증에 실패한 기사만 조회
def load_failed_articles(connection):
    return connection.execute("""
        SELECT
            a.id,
            a.title,
            a.description,
            s.summary_ko,
            v.errors
        FROM english_articles AS a
        JOIN english_analysis AS s
            ON a.id = s.article_id
        JOIN english_validation AS v
            ON a.id = v.article_id
        WHERE v.is_valid = 0
        ORDER BY a.id
    """).fetchall()


# 2. 실패 원인을 참고하여 요약 재생성
def regenerate_summary(title, description, previous_summary, errors):
    from legacy.processing import summarize_english

    # 기존 요약 함수와 동일한 모델을 사용
    # 이전 오류를 전달하기 위해 별도 요청 구성
    payload = {
        "model": summarize_english.MODEL,
        "stream": False,
        "think": False,
        "format": "json",
        "messages": [
            {
                "role": "system",
                "content": summarize_english.SYSTEM_PROMPT,
            },
            {
                "role": "user",
                "content": (
                    f"English title:\n{title}\n\n"
                    f"English RSS description:\n{description or ''}\n\n"
                    f"Previous incorrect Korean summary:\n"
                    f"{previous_summary}\n\n"
                    f"Detected errors:\n{errors}\n\n"
                    "Generate a corrected Korean summary using "
                    "only the English source."
                ),
            },
        ],
    }

    import urllib.request

    request = urllib.request.Request(
        summarize_english.OLLAMA_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with urllib.request.urlopen(request, timeout=180) as response:
        result = json.load(response)

    analysis = json.loads(result["message"]["content"])
    summary = analysis.get("summary_ko")

    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("재생성한 요약이 올바르지 않습니다.")

    return summary.strip()


# 3. 재요약 → 검증 → 통과 시 저장
@standalone_writer
def main():
    with database.session(DB_PATH) as connection:
        connection.row_factory = sqlite3.Row

        articles = load_failed_articles(connection)

        print(f"[재처리 대상] {len(articles)}건\n")

        for article in articles:
            previous_summary = article["summary_ko"]
            errors = article["errors"]

            for attempt in range(1, MAX_ATTEMPTS + 1):
                try:
                    print(f"[{attempt}차 시도] {article['title']}")

                    new_summary = regenerate_summary(
                        article["title"],
                        article["description"],
                        previous_summary,
                        errors,
                    )

                    is_valid, new_errors = validate_article(
                        article["title"],
                        article["description"],
                        new_summary,
                    )

                    print(f"  요약: {new_summary}")
                    print(f"  검증: {'통과' if is_valid else '실패'}")

                except Exception as error:
                    print(f"  실행 오류: {error}")
                    continue

                if is_valid:
                    with database.atomic(connection):
                        database.check_article(connection, "en", article["id"], article["title"], article["description"])
                        database.require_one(connection.execute("""
                            UPDATE english_analysis
                            SET summary_ko = ?
                            WHERE article_id = ? AND summary_ko = ?
                        """, (new_summary, article["id"], article["summary_ko"])))

                        database.require_one(connection.execute("""
                            UPDATE english_validation
                            SET is_valid = 1,
                                errors = '[]'
                            WHERE article_id = ? AND is_valid = 0 AND errors = ?
                        """, (article["id"], article["errors"])))

                    print("  저장 완료\n")
                    break

                errors = json.dumps(new_errors, ensure_ascii=False)
                previous_summary = new_summary

                for error in new_errors:
                    print(f"  오류: {error}")

            else:
                print("  재시도 횟수 초과: 기존 요약 유지\n")



if __name__ == "__main__":
    raise SystemExit(main())
