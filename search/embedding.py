"""Ollama로 텍스트를 벡터로 변환한다. 그룹화, 사건 검색, Skill 선택에서 함께 사용한다."""

import requests

from core.config import EMBEDDING_MODEL as MODEL
from core.config import OLLAMA_EMBED_URL as OLLAMA_URL


def embed_text(text):
    response = requests.post(
        OLLAMA_URL,
        json={"model": MODEL, "input": text},
        timeout=120,
    )
    response.raise_for_status()
    return response.json()["embeddings"][0]


def embed_texts(texts):
    """입력 순서대로 여러 텍스트의 임베딩을 반환한다."""
    import math
    from core.config import EMBED_BATCH_SIZE

    texts = list(texts)

    if EMBED_BATCH_SIZE < 1:
        raise ValueError("잘못된 임베딩 배치 크기")

    vectors = []

    for start in range(0, len(texts), EMBED_BATCH_SIZE):
        batch = texts[start:start + EMBED_BATCH_SIZE]

        response = requests.post(
            OLLAMA_URL,
            json={
                "model": MODEL,
                "input": batch,
                "truncate": False,
            },
            timeout=120,
        )

        response.raise_for_status()
        result = response.json()["embeddings"]

        if len(result) != len(batch):
            raise ValueError("임베딩 반환 개수 불일치")

        for vector in result:
            if (
                not vector
                or not all(math.isfinite(v) for v in vector)
                or not any(vector)
            ):
                raise ValueError("유효하지 않은 임베딩")

        vectors.extend(result)

    if len({len(v) for v in vectors}) > 1:
        raise ValueError("임베딩 차원 불일치")

    return vectors
