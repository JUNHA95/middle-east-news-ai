"""기존 그룹 배정 보류 기록을 관리한다. 현재 배정 단계는 판단이 모호하면 독립 그룹을 만든다."""

import hashlib
import json


def prepare_db(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS deferred_event_assignments (
            event_id INTEGER PRIMARY KEY,
            context_hash TEXT NOT NULL,
            attempt_count INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (event_id)
                REFERENCES extracted_news_events(id)
        )
    """)


def context_hash(event, candidates, policy_version):
    """판정 대상과 비교 근거의 변경 여부를 식별한다."""
    def payload(item):
        return [
            item["event_id"],
            item["language"],
            item["title"],
            item["description"],
        ]

    data = [
        policy_version,
        payload(event),
        sorted(
            [payload(item) for item in candidates],
            key=lambda item: item[0],
        ),
    ]

    text = json.dumps(data, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def should_retry(conn, event_id, digest):
    row = conn.execute("""
        SELECT context_hash
        FROM deferred_event_assignments
        WHERE event_id = ?
    """, (event_id,)).fetchone()

    return row is None or row[0] != digest


def mark_deferred(conn, event_id, digest):
    conn.execute("""
        INSERT INTO deferred_event_assignments (
            event_id, context_hash
        )
        VALUES (?, ?)
        ON CONFLICT(event_id) DO UPDATE SET
            context_hash = excluded.context_hash,
            attempt_count = attempt_count + 1,
            updated_at = CURRENT_TIMESTAMP
        WHERE context_hash != excluded.context_hash
    """, (event_id, digest))


def clear_deferred(conn, event_id):
    conn.execute("""
        DELETE FROM deferred_event_assignments
        WHERE event_id = ?
    """, (event_id,))
