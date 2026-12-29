"""모델의 사건 경계 판단을 RSS 근거와 대조한다."""

from itertools import combinations

from processing.extract_events import normalize_source


def verify_boundaries(article, events, model_decisions):
    """
    모델 판단을 최종 처리용 판단으로 변환한다.

    - different: 별개 사건으로 유지
    - same: 동일 사건이라는 직접 근거가 확인된 경우에만 허용
    - uncertain: 근거 부족 또는 판단 보류

    원문 근거의 존재와 사건의 동일성은 서로 다른 문제다.
    """

    source = normalize_source(
        (article.get("title") or "") + " " +
        (article.get("description") or "")
    )

    decisions = {}

    for a, b in combinations(range(len(events)), 2):
        result = model_decisions.get((a, b))

        if not isinstance(result, dict):
            raise ValueError("사건 경계 검증 결과가 누락됐습니다.")

        decision = result.get("decision")
        evidence = result.get("supporting_evidence", [])

        if decision not in {"same", "different", "uncertain"}:
            raise ValueError("유효하지 않은 사건 경계 판단입니다.")

        if (
            not isinstance(evidence, list)
            or not evidence
            or any(
                not isinstance(item, str)
                or not item.strip()
                or item not in source
                for item in evidence
            )
        ):
            decisions[(a, b)] = "uncertain"
            continue

        if decision == "same":
            # 원문에 근거 문구가 존재한다는 것만으로
            # 두 사건이 동일하다고 확정할 수 없다.
            decisions[(a, b)] = "uncertain"
        else:
            decisions[(a, b)] = decision

    return decisions
