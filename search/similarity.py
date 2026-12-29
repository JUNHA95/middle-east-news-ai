"""그룹 후보와 검색 결과를 비교할 코사인 유사도를 구한다. 차원이 다르면 오류를 내고 영벡터는 0으로 처리한다."""

import math


def cosine_similarity(vector_a, vector_b):
    if len(vector_a) != len(vector_b):
        raise ValueError("벡터의 차원이 일치하지 않습니다.")

    dot_product = sum(a * b for a, b in zip(vector_a, vector_b))
    norm_a = math.sqrt(sum(a * a for a in vector_a))
    norm_b = math.sqrt(sum(b * b for b in vector_b))

    if norm_a == 0 or norm_b == 0:
        return 0.0

    return dot_product / (norm_a * norm_b)
