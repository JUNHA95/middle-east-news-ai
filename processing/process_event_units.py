"""RSS 사건 추출, 경계 검증, 그룹 배정을 통합한다."""

import argparse
import json
import sqlite3
from contextlib import nullcontext

from core.performance import Performance
from core import database
from core import analysis_state as refresh
from core.config import (
    DB_PATH, GROUP_THRESHOLD, GROUP_MODEL,
    GROUP_CROSS_LANGUAGE_K,
)
from core.pipeline_result import reported, complete
from core.event_workset import (
    select_articles, load_assignment_workset,
)

from grouping.common import (
    prepare_db as prepare_groups,
    checked_vector, is_same_event,
)
from grouping.event_membership import (
    prepare_db as prepare_membership,
)
from grouping.deferred_events import (
    prepare_db as prepare_deferred, mark_deferred,
)
from grouping.plan_extracted_events import plan_event_assignments
from grouping.save_event_assignments import save_assignments

from processing.extract_events import source_hash
from processing.store_event_boundaries import prepare_boundary_db
from processing.run_event_boundary_pipeline import process_article

from search.embedding import embed_text, embed_texts
from grouping.batch_judge import judge_batch
from grouping import decision_cache, embedding_cache
from core.config import (
    GROUP_JUDGE_BATCH_SIZE,
    GROUP_JUDGE_POLICY_VERSION,
    EMBED_BATCH_SIZE,
)
from search.news_by_date import search_news, validate_date


def table_exists(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone() is not None





def prepare(conn):
    prepare_groups(conn)
    prepare_boundary_db(conn)
    prepare_membership(conn)
    prepare_deferred(conn)
    decision_cache.prepare_db(conn)
    embedding_cache.prepare_db(conn)
    refresh.migrate(conn)


def guarded_judge(conn, judge, first, second):
    # 동일 RSS 기사에서 이미 검증한 사건 경계를 우선한다.
    rows = conn.execute("""
        SELECT id, language, article_url,
               source_hash, event_index
        FROM extracted_news_events
        WHERE id IN (?, ?)
    """, (
        first["event_id"], second["event_id"],
    )).fetchall()

    if len(rows) != 2:
        raise sqlite3.IntegrityError("사건 식별 정보 불일치")

    a, b = rows

    if a[1:3] == b[1:3]:
        if a[3] != b[3]:
            return None

        low, high = sorted((a[4], b[4]))

        row = conn.execute("""
            SELECT verified_decision
            FROM event_boundary_decisions
            WHERE language = ?
              AND article_url = ?
              AND source_hash = ?
              AND event_a_index = ?
              AND event_b_index = ?
        """, (
            a[1], a[2], a[3], low, high,
        )).fetchone()

        if row and row[0] == "different":
            return False

        # 독립적으로 확인되지 않은 동일 사건은 자동 병합하지 않는다.
        return None

    return judge(first, second)


def record_review(conn, article, error):
    conn.execute("""
        INSERT INTO event_extraction_reviews (
            language, article_url, source_hash,
            error_type, error_message, review_status
        )
        VALUES (?, ?, ?, ?, ?, 'review_required')
        ON CONFLICT(language, article_url, source_hash)
        DO UPDATE SET
            error_type = excluded.error_type,
            error_message = excluded.error_message,
            review_status = excluded.review_status
    """, (
        article["language"], article["url"],
        source_hash(article),
        type(error).__name__, str(error),
    ))


def process_day(conn, articles, target_date, progress,
                embed=embed_text, judge=is_same_event, perf=None,
                batch_embed=None, batch_model=None):

    # DB 준비는 실제 뉴스 처리 커밋과 구분한다.
    with database.atomic(conn):
        prepare(conn)

    selected = select_articles(conn, articles, target_date)
    tasks = selected["extract"]

    if perf:
        perf.note(
            f"기사 추출 대상: {len(tasks)}건 | "
            f"기존 추출 완료: {len(selected['ready'])}건",
            console=True,
        )

    article_counts = progress.start("article", len(tasks))

    for article_index, article in enumerate(tasks, 1):
        if perf:
            perf.note(
                f"기사 추출 및 경계 검증: "
                f"{article_index}/{len(tasks)}",
                console=True,
            )
        progress.scope = "model"

        try:
            if perf:
                with perf.measure("article_processing"):
                    result = process_article(conn, article)
            else:
                result = process_article(conn, article)
        except ValueError as error:
            with database.atomic(conn, progress):
                record_review(conn, article, error)

            progress.scope = "model"
            progress.record(error)
            complete(article_counts, failed=True)
            continue

        complete(article_counts)
        progress.count("extracted_events", result["events"])

    pending, existing = load_assignment_workset(
        conn, articles, target_date,
    )

    event_counts = progress.start("event", len(pending))

    if perf:
        perf.note(
            f"그룹 배정 대상 사건: {len(pending)}건",
            console=True,
        )

    if not pending:
        return

    # 이미 그룹에 배정된 사건이 후보 집합에서 누락되면
    # 불완전한 상태로 새로운 그룹을 만들지 않는다.
    stored_ids = {
        row[0] for row in conn.execute("""
            SELECT m.extracted_event_id
            FROM news_extracted_event_members m
            JOIN news_event_groups g ON g.id = m.group_id
            WHERE g.target_date = ?
        """, (target_date,))
    }

    loaded_ids = {
        item["event_id"]
        for items in existing.values()
        for item in items
    }

    if stored_ids != loaded_ids:
        raise sqlite3.IntegrityError("기존 사건 비교 대상 누락")

    progress.scope = "embedding"

    def vector(text):
        if perf:
            with perf.measure("embedding"):
                return checked_vector(embed, text)

        return checked_vector(embed, text)

    def measured_judge(first, second):
        if perf:
            with perf.measure("group_model"):
                return judge(first, second)

        return judge(first, second)

    def measured_batch_embed(texts):
        if EMBED_BATCH_SIZE < 1:
            raise ValueError("잘못된 임베딩 배치 크기")

        vectors = []

        for start in range(0, len(texts), EMBED_BATCH_SIZE):
            batch = texts[start:start + EMBED_BATCH_SIZE]

            if perf:
                with perf.measure("embedding_batch"):
                    result = batch_embed(batch)
            else:
                result = batch_embed(batch)

            if len(result) != len(batch):
                raise ValueError("임베딩 배치 개수 불일치")

            vectors.extend(result)

        return vectors

    def cached_batch_judge(reference, candidates):
        if GROUP_JUDGE_BATCH_SIZE < 1:
            raise ValueError("잘못된 판단 배치 크기")

        answers = {}
        external = []

        # 동일 기사 내 사건은 기존 경계 검증 결과를 사용한다.
        for item in candidates:
            if (
                reference["language"] == item["language"]
                and reference["url"] == item["url"]
            ):
                answers[item["event_id"]] = guarded_judge(
                    conn, measured_judge, reference, item
                )
            else:
                external.append(item)

        for start in range(
            0, len(external), GROUP_JUDGE_BATCH_SIZE
        ):
            batch = external[
                start:start + GROUP_JUDGE_BATCH_SIZE
            ]

            keys = [
                decision_cache.cache_key(
                    reference, batch, position
                )
                for position in range(len(batch))
            ]

            cached = [
                decision_cache.load(conn, key)
                for key in keys
            ]

            if all(found for found, _ in cached):
                decisions = [
                    value for _, value in cached
                ]

                if perf:
                    perf.note(
                        f"캐시 재사용: {len(batch)}건"
                    )
            else:
                if perf:
                    with perf.measure("group_model_batch"):
                        decisions = batch_model(
                            reference, batch
                        )
                else:
                    decisions = batch_model(
                        reference, batch
                    )

                if len(decisions) != len(batch):
                    raise ValueError("판단 개수 불일치")

                if any(
                    value is not None
                    and type(value) is not bool
                    for value in decisions
                ):
                    raise ValueError("잘못된 판단값")

                # 검증된 배치만 저장한다.
                with database.atomic(conn, progress):
                    for key, value in zip(keys, decisions):
                        decision_cache.save(
                            conn, key, value
                        )

            for item, value in zip(batch, decisions):
                answers[item["event_id"]] = value

        return [
            answers[item["event_id"]]
            for item in candidates
        ]

    def cached_batch_embed(texts):
        def persist(generated):
            with database.atomic(conn, progress):
                for key, value in generated.items():
                    embedding_cache.save(
                        conn, key, value
                    )

        vectors, hits, misses = embedding_cache.resolve(
            conn,
            texts,
            measured_batch_embed,
            persist,
        )

        if perf:
            perf.note(
                f"임베딩 캐시: 재사용 {hits}건 | "
                f"신규 생성 {misses}건",
                console=True,
            )

        return vectors

    prepared_existing = {}

    if batch_embed is not None:
        existing_items = [
            item
            for items in existing.values()
            for item in items
        ]

        all_items = existing_items + pending

        texts = [
            item["title"] + "\\n" + item["description"]
            for item in all_items
        ]

        all_vectors = cached_batch_embed(texts)

        vector_map = {
            item["event_id"]: value
            for item, value in zip(all_items, all_vectors)
        }

        prepared_existing = {
            gid: [
                {
                    **item,
                    "vector": vector_map[item["event_id"]],
                }
                for item in items
            ]
            for gid, items in existing.items()
        }

        pending_vectors = {
            item["title"] + "\\n" + item["description"]:
                vector_map[item["event_id"]]
            for item in pending
        }

        def prepared_batch_embed(texts):
            return [
                pending_vectors[text]
                for text in texts
            ]

    else:
        prepared_existing = {
            gid: [
                {
                    **item,
                    "vector": vector(
                        item["title"] + "\\n"
                        + item["description"]
                    ),
                }
                for item in items
            ]
            for gid, items in existing.items()
        }

    progress.scope = "grouping"
    deferred_updates = []

    policy = json.dumps([
        "event-unit-v1",
        GROUP_JUDGE_POLICY_VERSION if batch_model else "single",
        GROUP_MODEL,
        GROUP_CROSS_LANGUAGE_K,
    ])

    assignments, deferred = plan_event_assignments(
        pending,
        prepared_existing,
        GROUP_THRESHOLD,
        lambda a, b: guarded_judge(conn, measured_judge, a, b),
        vector,
        conn=conn,
        policy_version=policy,
        deferred_updates=deferred_updates,
        perf=perf,
        batch_embed=(
            prepared_batch_embed if batch_embed else None
        ),
        batch_judge=(
            cached_batch_judge if batch_model else None
        ),
    )

    with (perf.measure("group_save") if perf else nullcontext()):
        with database.atomic(conn, progress):
            # 모델 호출 중 입력이 바뀌었다면 이전 내용으로 만든 그룹 배정을 저장하지 않는다.
            database.check_group_articles(conn, articles)

            latest_pending, latest_existing = load_assignment_workset(
                conn, articles, target_date,
            )

            if latest_pending != pending or latest_existing != existing:
                raise sqlite3.IntegrityError("판정 중 사건 입력 변경")

            for event_id, digest in deferred_updates:
                mark_deferred(conn, event_id, digest)

            if assignments:
                result = save_assignments(
                    conn, assignments, pending, target_date,
                )
            else:
                result = {"saved_events": 0, "created_groups": 0}

    for _ in assignments:
        complete(event_counts)

    event_counts.skipped += len(deferred)
    event_counts.unprocessed -= len(deferred)

    progress.count("groups_created", result["created_groups"])
    progress.count("deferred", len(deferred))

    print(
        f"사건 배정: {result['saved_events']}건 / "
        f"신규 그룹: {result['created_groups']}개 / "
        f"보류: {len(deferred)}건",
        flush=True,
    )


@reported("process_event_units")
def main(progress):
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", required=True, type=validate_date)
    args = parser.parse_args()

    articles = search_news(
        args.date, args.date, progress=progress,
    )

    perf = Performance()

    try:
        with perf.measure("total"):
            with database.session(DB_PATH) as conn:
                process_day(
                    conn, articles, args.date,
                    progress, perf=perf,
                    batch_embed=embed_texts,
                    batch_model=judge_batch,
                )
    finally:
        perf.report()


if __name__ == "__main__":
    raise SystemExit(main())
