"""사건 그룹화용 임베딩 저장 및 재사용."""

import hashlib
import json
import math

from search.embedding import MODEL

POLICY_VERSION = "event-embedding-v1"


def prepare_db(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS extracted_event_embeddings (
            cache_key TEXT PRIMARY KEY,
            model TEXT NOT NULL,
            embedding TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)


def cache_key(text):
    payload = json.dumps(
        [MODEL, POLICY_VERSION, text],
        ensure_ascii=False,
    )

    return hashlib.sha256(
        payload.encode("utf-8")
    ).hexdigest()


def validate_vector(vector):
    if (
        not isinstance(vector, list)
        or not vector
        or not all(
            type(v) in (int, float)
            and math.isfinite(v)
            for v in vector
        )
        or not any(vector)
    ):
        raise ValueError("유효하지 않은 임베딩")

    return vector


def load(conn, key):
    row = conn.execute("""
        SELECT embedding
        FROM extracted_event_embeddings
        WHERE cache_key = ? AND model = ?
    """, (key, MODEL)).fetchone()

    if row is None:
        return None

    return validate_vector(json.loads(row[0]))


def save(conn, key, vector):
    validate_vector(vector)

    conn.execute("""
        INSERT INTO extracted_event_embeddings (
            cache_key, model, embedding
        )
        VALUES (?, ?, ?)
        ON CONFLICT(cache_key) DO NOTHING
    """, (
        key,
        MODEL,
        json.dumps(vector, allow_nan=False),
    ))


# 같은 입력은 한 번만 생성한다. 입력 순서의 벡터 목록, 캐시 적중 수, 새로 만든 고유 벡터 수를 반환한다.
def resolve(conn, texts, generate, persist):
    texts = list(texts)
    keys = [cache_key(text) for text in texts]

    resolved = {}
    missing = {}

    for key, text in zip(keys, texts):
        if key in resolved or key in missing:
            continue

        vector = load(conn, key)

        if vector is None:
            missing[key] = text
        else:
            resolved[key] = vector

    hits = sum(key in resolved for key in keys)

    if missing:
        vectors = generate(list(missing.values()))

        if len(vectors) != len(missing):
            raise ValueError("임베딩 개수 불일치")

        generated = {
            key: validate_vector(vector)
            for key, vector in zip(missing, vectors)
        }

        resolved.update(generated)

    result = [resolved[key] for key in keys]

    if len({len(v) for v in result}) > 1:
        raise ValueError("임베딩 차원 불일치")

    if missing:
        persist(generated)

    return result, hits, len(missing)
