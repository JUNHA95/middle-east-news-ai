"""영어 분류 모듈의 공통 판별 함수로 미분류 아랍어 기사를 평가해 arabic_relevance에 저장한다."""

import sqlite3
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import database
from core.config import DB_PATH
from core.pipeline_result import reported, complete

try:
    from processing.classify_english import classify_article
except ModuleNotFoundError:
    from classify_english import classify_article


# 1. 판정 결과 저장 테이블 준비

def prepare_db(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS arabic_relevance (
            article_id INTEGER PRIMARY KEY,
            is_related INTEGER NOT NULL CHECK (is_related IN (0, 1)),
            FOREIGN KEY (article_id) REFERENCES articles(id)
        )
    """)


# 2. 아직 판정하지 않은 아랍어 기사 조회

def load_pending_articles(connection):
    return connection.execute("""
        SELECT a.id, a.title, a.description
        FROM articles AS a
        LEFT JOIN arabic_relevance AS r
            ON a.id = r.article_id
        WHERE r.article_id IS NULL
        ORDER BY a.id
    """).fetchall()


# 3. Ollama로 관련성 판단 후 저장

@reported("classify_arabic")
def main(progress):
    with database.session(DB_PATH) as connection:
        prepare_db(connection)

        articles = load_pending_articles(connection)
        counts = progress.start("article", len(articles))
        print(f"분류 대상: {len(articles)}건")

        for article_id, title, description in articles:
            progress.scope = "model"
            try:
                is_related = classify_article(
                    title or "",
                    description or "",
                )
            except Exception as error:
                if isinstance(error, sqlite3.Error):
                    raise
                progress.record(error, article_id=article_id)
                complete(counts, failed=True)
                continue

            progress.scope = "database"
            with database.atomic(connection, progress):
                database.check_article(connection, "ar", article_id, title, description, pending=True)
                database.require_one(connection.execute("""
                    INSERT INTO arabic_relevance (
                        article_id,
                        is_related
                    )
                    VALUES (?, ?)
                """, (article_id, int(is_related))))
            complete(counts)
            progress.count("related" if is_related else "unrelated")
            progress.scope = "output"

            print(
                f"[{article_id}] "
                f"{'관련' if is_related else '무관'} | {title}"
            )


if __name__ == "__main__":
    raise SystemExit(main())
