"""MCP 도구 선택과 검색 조건을 실행 전에 검증한다."""

import re


BRIEFING_TERMS = (
    "브리핑", "주요 뉴스", "주요 사건", "중요도순",
    "중요도 순", "최고 점수", "전체 사건", "모두",
)

TOPIC_TERMS = (
    "사건", "관련", "관한", "찾아", "검색",
    "움직임", "제안", "대응", "비교",
)

IMPORTANCE_PATTERN = re.compile(
    r"(?:중요도|점수|등급)\s*(?:가|는|이|를|의)?\s*"
    r"(?:[1-5]\s*(?:점|등급|이상|이하)?|최고|최소|순)"
)


def requested_importance(question):
    return bool(IMPORTANCE_PATTERN.search(question))


def wants_briefing(question):
    return any(term in question for term in BRIEFING_TERMS)


def wants_topic_search(question):
    return (
        any(term in question for term in TOPIC_TERMS)
        and not wants_briefing(question)
    )


def observed_event_ids(evidence_messages):
    """실제로 반환된 브리핑·검색 결과에서 사건 ID를 수집한다."""
    import json

    ids = set()

    for message in evidence_messages:
        if message.get("tool_name") not in (
            "get_daily_briefing", "search_news_history"
        ):
            continue

        try:
            payload = json.loads(message["content"])
        except (KeyError, TypeError, ValueError):
            continue

        if payload.get("status") != "success":
            continue

        data = payload.get("data")
        if not isinstance(data, dict):
            continue

        records = data.get("result")
        if not isinstance(records, list):
            continue

        for record in records:
            if isinstance(record, dict):
                group_id = record.get("group_id")
                if isinstance(group_id, int) and not isinstance(group_id, bool):
                    ids.add(group_id)

    return ids


def explicit_event_ids(question):
    """사용자가 명시한 사건 번호만 추출한다."""
    return {
        int(match)
        for match in re.findall(
            r"사건\s*(?:번호|ID|아이디)\s*[:：#]?\s*(\d+)",
            question,
            flags=re.IGNORECASE,
        )
    }


def check_call(question, name, arguments, evidence_messages):
    """교정한 도구·인자 또는 실행 차단 이유를 반환한다."""
    arguments = dict(arguments)

    if name in ("search_news_by_date", "get_daily_briefing"):
        if wants_topic_search(question):
            start = arguments.get("target_date")
            end = arguments.get("end_date")

            converted = {"query": question}

            if start is not None:
                converted["start_date"] = start
            if end is not None:
                converted["end_date"] = end

            return "search_news_history", converted, None

    if name == "search_news_history":
        if not requested_importance(question):
            arguments.pop("min_importance", None)

    if name == "get_daily_briefing":
        if not requested_importance(question):
            arguments.pop("min_importance", None)

    if name == "get_event_details":
        group_id = arguments.get("group_id")
        allowed = (
            observed_event_ids(evidence_messages)
            | explicit_event_ids(question)
        )

        if group_id not in allowed:
            return name, arguments, (
                "사건 ID가 사용자 질문이나 실제 조회 결과에서 "
                "확인되지 않았습니다. 먼저 사건을 검색하세요."
            )

    return name, arguments, None
