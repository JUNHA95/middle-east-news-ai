"""기존 Markdown 기사에 대한 검색 벡터를 생성해 article_embeddings에 저장한다."""
import json
import sqlite3

import requests
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core import database
from core.execution_lock import standalone_writer
from core.config import DB_PATH, PROJECT_ROOT

ARTICLES_DIR = PROJECT_ROOT / "knowledge" / "articles"
MODEL = "nomic-embed-text"
OLLAMA_URL = "http://localhost:11434/api/embed"


def create_table(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS article_embeddings (
            filename TEXT PRIMARY KEY,
            content TEXT NOT NULL,
            embedding TEXT NOT NULL,
            model TEXT NOT NULL
        )
    """)


def embed_text(text):
    response = requests.post(
        OLLAMA_URL,
        json={
            "model": MODEL,
            "input": text,
        },
        timeout=120,
    )
    response.raise_for_status()
    return response.json()["embeddings"][0]


def current_embedding(connection, filename):
    return connection.execute(
                """
                SELECT content, model
                FROM article_embeddings
                WHERE filename = ?
                """,
                (filename,),
            ).fetchone()


@standalone_writer
def main():
    with database.session(DB_PATH) as connection:
        create_table(connection)

        files = sorted(ARTICLES_DIR.glob("*.md"))
        created = 0
        skipped = 0

        for path in files:
            filename = path.name

            existing = current_embedding(connection, path.name)

            if existing and existing[1] == MODEL:
                skipped += 1
                continue

            content = path.read_text(encoding="utf-8")
            embedding = embed_text(content)

            if path.read_text(encoding="utf-8") != content:
                raise ValueError("임베딩 도중 원본 파일 변경")
            with database.atomic(connection):
                if current_embedding(connection, path.name) != existing:
                    raise sqlite3.IntegrityError("임베딩 대상 변경")
                database.require_one(connection.execute(
                    """
                    INSERT INTO article_embeddings
                        (filename, content, embedding, model)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(filename) DO UPDATE SET
                        content = excluded.content,
                        embedding = excluded.embedding,
                        model = excluded.model
                    """,
                    (
                        filename,
                        content,
                        json.dumps(embedding),
                        MODEL,
                    ),
                ))

            created += 1
            print(f"[완료] {filename}")


    print("\n[Embedding 결과]")
    print(f"전체 파일: {len(files)}건")
    print(f"새로 처리: {created}건")
    print(f"기존 데이터 유지: {skipped}건")


if __name__ == "__main__":
    raise SystemExit(main())
