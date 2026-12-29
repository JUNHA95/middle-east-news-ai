"""검증된 사건의 대표 제목과 한국어 요약을 임베딩해 과거 사건 검색용 벡터로 저장한다."""

import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import database
from core.config import DB_PATH
from core import analysis_state as refresh
from core.pipeline_result import reported, complete, Progress
from search.embedding import embed_text, MODEL


# 1. 사건 검색용 벡터 저장 테이블

def prepare_db(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS news_event_embeddings (
            group_id INTEGER PRIMARY KEY,
            embedding TEXT NOT NULL,
            model TEXT NOT NULL,
            FOREIGN KEY (group_id)
                REFERENCES news_event_groups(id)
        )
    """)


# 2. 아직 벡터가 없는 사건 조회


def check_embedding_model(connection):
    columns = {
        row[1]
        for row in connection.execute(
            "PRAGMA table_info(news_event_embeddings)"
        )
    }

    if not columns:
        return

    if "model" not in columns:
        raise RuntimeError(
            "벡터 생성 모델 정보가 없습니다. "
            "기존 벡터 테이블을 마이그레이션하거나 "
            "벡터를 재구축해야 합니다."
        )

    mismatch = connection.execute("""
        SELECT DISTINCT model
        FROM news_event_embeddings
        WHERE model IS NULL OR model != ?
    """, (MODEL,)).fetchall()

    if mismatch:
        stored = ", ".join(
            str(row[0]) for row in mismatch
        )

        raise RuntimeError(
            f"임베딩 모델 불일치: "
            f"현재={MODEL}, 기존={stored}. "
            "기존 검색 벡터를 재구축해야 합니다."
        )


def load_pending_events(connection):
    with refresh.read_snapshot(connection):
        check_embedding_model(connection)
        rows = connection.execute("""
            SELECT
                g.id,
                g.representative_title,
                s.summary_ko
            FROM news_event_groups AS g
            JOIN news_event_summaries AS s
                ON g.id = s.group_id
            JOIN news_event_validation AS v
                ON g.id = v.group_id
            LEFT JOIN news_event_embeddings AS e
                ON g.id = e.group_id
            WHERE v.is_valid = 1
              AND e.group_id IS NULL
        """ + refresh.visible(connection) + """
            ORDER BY g.id
        """).fetchall()

    return rows


# 3. 검색에서 비교할 대표 제목과 요약을 하나의 벡터로 저장한다.

def index_events(connection, progress=None):
    progress = progress or Progress("index_events")
    events = load_pending_events(connection)

    counts = progress.start("vector", len(events))
    print(f"벡터 생성 대상: {len(events)}개 사건")

    for group_id, title, summary in events:
        text = f"{title}\n{summary}"
        progress.scope = "embedding"
        try:
            vector = embed_text(text)
        except Exception:
            complete(counts, failed=True)
            raise
        progress.scope = "database"

        # 모델 호출 중 내용이 바뀌었을 수 있어 저장 직전에 제목과 요약을 다시 대조한다.
        connection.execute("BEGIN IMMEDIATE")
        try:
            check_embedding_model(connection)
        except Exception:
            database.rollback(connection)
            complete(counts, failed=True)
            raise
        inserted = connection.execute("""
            INSERT INTO news_event_embeddings (
                group_id, embedding, model
            )
            SELECT g.id, ?, ?
            FROM news_event_groups AS g
            JOIN news_event_summaries AS s ON s.group_id=g.id
            JOIN news_event_validation AS v ON v.group_id=g.id
            WHERE g.id=? AND g.representative_title=? AND s.summary_ko=? AND v.is_valid=1
        """ + refresh.visible(connection), (json.dumps(vector), MODEL, group_id, title, summary))
        if inserted.rowcount != 1:
            database.rollback(connection)
            progress.scope = "embedding"
            progress.record(RuntimeError("색인 입력 변경으로 저장 보류"), group_id=group_id)
            complete(counts, failed=True)
            continue

        progress.commit(connection)
        complete(counts)
        progress.scope = "output"

        print(f"그룹 {group_id}: 벡터 저장 완료")



# 4. 실행

@reported("index_events")
def main(progress):
    with database.session(DB_PATH) as connection:
        progress.scope = "database"
        prepare_db(connection)
        index_events(connection, progress)


if __name__ == "__main__":
    raise SystemExit(main())
