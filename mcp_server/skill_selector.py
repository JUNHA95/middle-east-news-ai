"""복수 임베딩 기반 Skill 선택."""

import json
import math
import os
import tempfile

from functools import lru_cache
from threading import RLock

from mcp_server.skill_loader import SKILLS_DIR, discover_skills
from search.embedding import embed_text, MODEL
from search.similarity import cosine_similarity
from core.config import MCP_QUERY_MAX_LENGTH


INDEX_PATH = SKILLS_DIR / "skill_embeddings.json"
PROFILE_PATH = SKILLS_DIR / "routing_profiles.json"

# 평가 자료를 기반으로 설정한 보수적 선택 기준.
MIN_SCORE = 0.55
MIN_MARGIN = 0.10

_LOCK = RLock()


def validate_vector(vector, dimension):

    if not isinstance(vector, list) or len(vector) != dimension:
        raise ValueError("Invalid embedding dimension")

    if not all(
        type(value) in (int, float) and math.isfinite(value)
        for value in vector
    ):
        raise ValueError("Invalid embedding value")

    if not any(vector):
        raise ValueError("Zero embedding")


@lru_cache(maxsize=1)
def read_profiles(signature):

    return json.loads(
        PROFILE_PATH.read_text(encoding="utf-8")
    )


def get_profiles():

    stat = PROFILE_PATH.stat()

    profiles = read_profiles(
        (stat.st_mtime_ns, stat.st_size)
    )

    skills = discover_skills()

    result = {}

    for name, skill in skills.items():

        expressions = profiles.get(name, [])

        if not isinstance(expressions, list):
            raise ValueError("Invalid routing profile")

        if not all(
            isinstance(value, str) and value.strip()
            for value in expressions
        ):
            raise ValueError("Invalid routing expression")

        result[name] = list(dict.fromkeys(
            [skill["description"]] + expressions
        ))

    if not result:
        raise ValueError("No Skills registered")

    return result


def save_index(index):

    fd, temporary = tempfile.mkstemp(
        dir=INDEX_PATH.parent,
        suffix=".tmp",
    )

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(
                index,
                file,
                ensure_ascii=False,
                indent=2,
                allow_nan=False,
            )

        os.replace(temporary, INDEX_PATH)

    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@lru_cache(maxsize=1)
def read_index(signature):

    return json.loads(
        INDEX_PATH.read_text(encoding="utf-8")
    )


def load_index():

    with _LOCK:

        profiles = get_profiles()

        old = {}

        if INDEX_PATH.exists():

            stat = INDEX_PATH.stat()

            try:
                old = read_index(
                    (stat.st_mtime_ns, stat.st_size)
                )
            except (ValueError, OSError):
                old = {}

        reusable = {}

        if old.get("model") == MODEL:

            dimension = old.get("dimension")

            if type(dimension) is int and dimension > 0:

                for item in old.get("skills", {}).values():

                    entries = item.get("vectors", {})

                    # 기존 단일 임베딩도 재사용한다.
                    if "description" in item and "embedding" in item:
                        entries = {
                            item["description"]: item["embedding"]
                        }

                    for expression, vector in entries.items():

                        try:
                            validate_vector(vector, dimension)
                        except ValueError:
                            continue

                        reusable[expression] = vector

        index = {
            "model": MODEL,
            "dimension": None,
            "skills": {},
        }

        for name, expressions in profiles.items():

            vectors = {}

            for expression in expressions:

                vector = reusable.get(expression)

                if vector is None:
                    vector = embed_text(expression)

                if index["dimension"] is None:
                    index["dimension"] = len(vector)

                validate_vector(vector, index["dimension"])

                vectors[expression] = vector
                reusable[expression] = vector

            index["skills"][name] = {"vectors": vectors}

        if index != old:
            save_index(index)
            read_index.cache_clear()

        return index


def rank_skills(question):

    question = question.strip()

    if not question:
        raise ValueError("질문을 입력하세요.")

    if len(question) > MCP_QUERY_MAX_LENGTH:
        raise ValueError("질문이 너무 깁니다.")

    index = load_index()

    # 질문 임베딩은 한 번만 생성한다.
    query_vector = embed_text(question)

    validate_vector(query_vector, index["dimension"])

    results = []

    for name, skill in index["skills"].items():

        scores = [
            cosine_similarity(query_vector, vector)
            for vector in skill["vectors"].values()
        ]

        if not all(math.isfinite(score) for score in scores):
            raise ValueError("Invalid similarity score")

        results.append({
            "name": name,
            "score": max(-1.0, min(1.0, max(scores))),
        })

    return sorted(
        results,
        key=lambda item: item["score"],
        reverse=True,
    )


def select_skill(question):

    ranking = rank_skills(question)

    best = ranking[0]

    margin = (
        best["score"] - ranking[1]["score"]
        if len(ranking) > 1 else None
    )

    # 최고 점수가 충분해도 차순위와 구분하기 어려우면 지침을 선택하지 않는다.
    selected = (
        best["score"] >= MIN_SCORE
        and (margin is None or margin >= MIN_MARGIN)
    )

    return {
        "name": best["name"] if selected else None,
        "score": best["score"],
        "margin": margin,
        "ranking": ranking,
        "status": "selected" if selected else "deferred",
    }
