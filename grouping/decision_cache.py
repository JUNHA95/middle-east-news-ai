"""입력 및 판단 정책에 따라 비교 결과를 재사용한다."""

import hashlib
import json

from core.config import (
    GROUP_MODEL,
    GROUP_JUDGE_POLICY_VERSION,
    GROUP_JUDGE_BATCH_SIZE,
)

from grouping.batch_judge import SYSTEM_PROMPT, event_data


def prepare_db(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS event_pair_cache (
            cache_key TEXT PRIMARY KEY,
            decision TEXT NOT NULL CHECK (
                decision IN (
                    'same', 'different', 'uncertain'
                )
            ),
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)


def cache_key(reference, batch, position):
    # 일괄 판단은 함께 제공된 후보들의 영향을 받을 수 있으므로
    # 기준 사건과 전체 배치 내용을 캐시 키에 포함한다.
    payload = [
        GROUP_MODEL,
        GROUP_JUDGE_POLICY_VERSION,
        GROUP_JUDGE_BATCH_SIZE,
        SYSTEM_PROMPT,
        event_data(reference),
        [
            [item["event_id"], event_data(item)]
            for item in batch
        ],
        position,
    ]

    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")

    return hashlib.sha256(encoded).hexdigest()


def load(conn, key):
    row = conn.execute("""
        SELECT decision
        FROM event_pair_cache
        WHERE cache_key = ?
    """, (key,)).fetchone()

    if row is None:
        return False, None

    return True, {
        "same": True,
        "different": False,
        "uncertain": None,
    }[row[0]]


def save(conn, key, decision):
    value = {
        True: "same",
        False: "different",
        None: "uncertain",
    }[decision]

    conn.execute("""
        INSERT INTO event_pair_cache (
            cache_key, decision
        )
        VALUES (?, ?)
        ON CONFLICT(cache_key) DO NOTHING
    """, (key, value))
