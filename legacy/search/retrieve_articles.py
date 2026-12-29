"""질문 벡터를 article_embeddings와 비교해 관련 Markdown 기사를 찾는다."""
import json
import math

import requests
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core import database
from core.config import DB_PATH

MODEL = "nomic-embed-text"
OLLAMA_URL = "http://localhost:11434/api/embed"
TOP_K = 5


# 1. 질문을 기사와 동일한 모델로 임베딩
def embed_query(question):
    response = requests.post(
        OLLAMA_URL,
        json={"model": MODEL, "input": question},
        timeout=120,
    )
    response.raise_for_status()
    return response.json()["embeddings"][0]


# 2. 두 벡터의 코사인 유사도 계산
def cosine_similarity(vector_a, vector_b):
    if len(vector_a) != len(vector_b):
        raise ValueError("벡터의 차원이 일치하지 않습니다.")

    dot_product = sum(a * b for a, b in zip(vector_a, vector_b))
    norm_a = math.sqrt(sum(a * a for a in vector_a))
    norm_b = math.sqrt(sum(b * b for b in vector_b))

    if norm_a == 0 or norm_b == 0:
        return 0.0

    return dot_product / (norm_a * norm_b)


# 3. SQLite에서 기사 벡터 조회
def load_articles():
    with database.session(DB_PATH, read_only=True) as connection:

        rows = connection.execute(
            """
            SELECT filename, content, embedding
            FROM article_embeddings
            WHERE model = ?
            """,
            (MODEL,),
        ).fetchall()

    return rows


# 4. 질문과 모든 기사를 비교하고 상위 K개 선택
def retrieve(question, top_k=TOP_K):
    query_vector = embed_query(question)
    articles = load_articles()

    results = []

    for filename, content, embedding_json in articles:
        article_vector = json.loads(embedding_json)
        similarity = cosine_similarity(query_vector, article_vector)

        results.append({
            "filename": filename,
            "content": content,
            "similarity": similarity,
        })

    results.sort(key=lambda item: item["similarity"], reverse=True)

    return results[:top_k]


# 5. 검색 결과 출력
def main():
    question = input("질문을 입력하세요: ").strip()

    if not question:
        print("질문이 비어 있습니다.")
        return

    results = retrieve(question)

    print("\n[검색 결과]")

    for index, article in enumerate(results, start=1):
        print(f"\n{index}. {article['filename']}")
        print(f"   코사인 유사도: {article['similarity']:.4f}")

        # 기사 전체가 아닌 앞부분만 미리보기
        preview = article["content"][:200].replace("\n", " ")
        print(f"   내용: {preview}...")


if __name__ == "__main__":
    main()
