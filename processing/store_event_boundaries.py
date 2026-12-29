"""사건 추출 결과와 경계 검증 결과를 SQLite에 저장한다."""

import json

from processing.extract_events import prepare_db, source_hash


def prepare_boundary_db(conn):
    """기존 추출 테이블을 유지하면서 경계 판단 테이블을 추가한다."""
    prepare_db(conn)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS event_boundary_decisions (
            language TEXT NOT NULL,
            article_url TEXT NOT NULL,
            source_hash TEXT NOT NULL,
            event_a_index INTEGER NOT NULL,
            event_b_index INTEGER NOT NULL,
            model_decision TEXT NOT NULL,
            verified_decision TEXT NOT NULL,
            reason TEXT NOT NULL,
            supporting_evidence_json TEXT NOT NULL,
            PRIMARY KEY (
                language, article_url, source_hash,
                event_a_index, event_b_index
            )
        )
    """)


def save_article_results(conn, article, events, model_decisions, verified):
    """한 기사에 대한 사건과 검증 결과를 하나의 트랜잭션으로 저장한다."""
    digest = source_hash(article)
    language = article["language"]
    url = article["url"]

    conn.execute("SAVEPOINT article_event_save")

    try:
        conn.execute("""
            DELETE FROM event_boundary_decisions
            WHERE language = ? AND article_url = ? AND source_hash = ?
        """, (language, url, digest))

        existing = conn.execute("""
            SELECT event_index, event_title,
                   related_facts_json, evidence_json
            FROM extracted_news_events
            WHERE language = ? AND article_url = ? AND source_hash = ?
            ORDER BY event_index
        """, (language, url, digest)).fetchall()

        if existing:
            saved = [
                (
                    row[0], row[1],
                    json.loads(row[2] or "[]"),
                    json.loads(row[3] or "[]"),
                )
                for row in existing
            ]

            incoming = [
                (index, title, facts, evidence)
                for index, (title, facts, evidence)
                in enumerate(events)
            ]

            if saved != incoming:
                raise ValueError(
                    "Stored extraction differs from incoming extraction"
                )

        else:
            for index, (title, facts, evidence) in enumerate(events):
                conn.execute("""
                    INSERT INTO extracted_news_events (
                        language, article_url, source_hash,
                        event_index, event_title, evidence,
                        related_facts_json, evidence_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    language, url, digest, index, title,
                    evidence[0],
                    json.dumps(facts, ensure_ascii=False),
                    json.dumps(evidence, ensure_ascii=False),
                ))

        for (a, b), result in model_decisions.items():
            conn.execute("""
                INSERT INTO event_boundary_decisions (
                    language, article_url, source_hash,
                    event_a_index, event_b_index,
                    model_decision, verified_decision,
                    reason, supporting_evidence_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                language, url, digest, a, b,
                result["decision"],
                verified[(a, b)],
                result["reason"],
                json.dumps(
                    result["supporting_evidence"],
                    ensure_ascii=False,
                ),
            ))

        conn.execute("RELEASE SAVEPOINT article_event_save")

    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT article_event_save")
        conn.execute("RELEASE SAVEPOINT article_event_save")
        raise
