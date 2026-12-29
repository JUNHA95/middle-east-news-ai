"""Markdown에서 검색할 내용을 추출해 article_embeddings_v2에 저장한다. 사건 색인과 별개다."""
import hashlib
import json
import re
import sqlite3

import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core import database
from core.execution_lock import standalone_writer
from core.config import DB_PATH, PROJECT_ROOT
from search.embedding import MODEL, OLLAMA_URL, embed_text

ARTICLES_DIR = PROJECT_ROOT / "knowledge" / "articles"


# 1. Markdown에서 검색에 필요한 내용만 추출
def extract_search_text(content):
    # YAML 메타데이터 제거
    body = re.sub(r"\A---\s*\n.*?\n---\s*\n", "", content, flags=re.DOTALL)

    # 제목과 각 섹션 추출
    title_match = re.search(r"^# (.+)$", body, re.MULTILINE)
    title = title_match.group(1).strip() if title_match else ""

    sections = re.split(r"^## (.+)$", body, flags=re.MULTILINE)

    selected = []

    for index in range(1, len(sections), 2):
        heading = sections[index].strip()
        text = sections[index + 1].strip()

        if heading in ("한국어 요약", "요약", "원문 설명", "영어 RSS 설명"):
            selected.append(text)

    # 요약이 없는 문서는 실제 본문을 사용
    if not selected:
        selected = [body]

    return "\n\n".join(part for part in [title, *selected] if part)


# 2. 새 테이블 생성
def create_table(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS article_embeddings_v2 (
            filename TEXT PRIMARY KEY,
            content TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            embedding TEXT NOT NULL,
            model TEXT NOT NULL
        )
    """)


# 3. 파일별 임베딩 처리
def current_embedding(connection, filename):
    return connection.execute(
                """
                SELECT content_hash, model
                FROM article_embeddings_v2
                WHERE filename = ?
                """,
                (filename,),
            ).fetchone()


@standalone_writer
def main():
    with database.session(DB_PATH) as connection:
        create_table(connection)

        files = sorted(ARTICLES_DIR.glob("*.md"))
        created = updated = skipped = 0

        for path in files:
            content = extract_search_text(path.read_text(encoding="utf-8"))

            if not content.strip():
                print(f"[제외] 내용 없음: {path.name}")
                continue

            content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()

            existing = current_embedding(connection, path.name)

            if existing and existing == (content_hash, MODEL):
                skipped += 1
                continue

            embedding = embed_text(content)

            if extract_search_text(path.read_text(encoding="utf-8")) != content:
                raise ValueError("임베딩 도중 원본 파일 변경")
            with database.atomic(connection):
                if current_embedding(connection, path.name) != existing:
                    raise sqlite3.IntegrityError("임베딩 대상 변경")
                database.require_one(connection.execute(
                    """
                    INSERT INTO article_embeddings_v2
                        (filename, content, content_hash, embedding, model)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(filename) DO UPDATE SET
                        content = excluded.content,
                        content_hash = excluded.content_hash,
                        embedding = excluded.embedding,
                        model = excluded.model
                    """,
                    (
                        path.name,
                        content,
                        content_hash,
                        json.dumps(embedding),
                        MODEL,
                    ),
                ))

            if existing:
                updated += 1
            else:
                created += 1

            print(f"[완료] {path.name}")


    print("\n[Embedding v2 결과]")
    print(f"전체 파일: {len(files)}건")
    print(f"새로 생성: {created}건")
    print(f"내용 변경으로 갱신: {updated}건")
    print(f"변경 없어 유지: {skipped}건")


if __name__ == "__main__":
    raise SystemExit(main())
