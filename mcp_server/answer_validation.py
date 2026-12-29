"""MCP 조회 결과를 기준으로 최종 답변을 검사한다."""

import re
import json


NEWS_TOOLS = {
    "search_news_by_date",
    "get_daily_briefing",
    "search_news_history",
    "get_event_details",
}



class SourceRegistry:
    """한 번의 사용자 질문에서 출처 번호와 URL을 관리한다."""

    def __init__(self):
        self.id_to_url = {}
        self.url_to_id = {}

    def register(self, url):

        if not isinstance(url, str) or not url.startswith(
            ("https://", "http://")
        ):
            raise ValueError("Invalid source URL")

        if url not in self.url_to_id:

            source_id = f"S{len(self.id_to_url) + 1}"

            self.url_to_id[url] = source_id
            self.id_to_url[source_id] = url

        return self.url_to_id[url]

    def prepare(self, name, result):
        """모델에 전달할 복사본에서 URL을 출처 번호로 바꾼다."""

        from copy import deepcopy

        prepared = deepcopy(result)

        if name not in NEWS_TOOLS:
            return prepared

        if prepared.get("status") != "success":
            return prepared

        data = prepared.get("data", {})
        items = data.get("result")

        if name == "get_event_details":

            if not isinstance(items, dict):
                return prepared

            if items.get("found") is not True:
                return prepared

            items = [items]

        if not isinstance(items, list):
            return prepared

        for item in items:

            if name == "search_news_by_date":
                sources = [item]

            elif name == "get_event_details":
                sources = item.get("articles", [])

            else:
                sources = item.get("sources", [])

            for source in sources:

                url = source.pop("url", None)

                if url is not None:
                    source["source_id"] = self.register(url)

        return prepared


def collect_evidence(messages):
    """실제 Tool 반환값에서 출처와 조회 상태를 추출한다."""

    urls = set()
    successful = 0
    failed = 0
    records = 0
    resources = 0

    for message in messages:

        if message.get("role") != "tool":
            continue

        name = message.get("tool_name")
        result = json.loads(message["content"])

        if name == "read_mcp_resource":

            if result.get("status") == "success":
                resources += 1
            else:
                failed += 1

            continue

        if name not in NEWS_TOOLS:
            continue

        if result.get("status") != "success":
            failed += 1
            continue

        data = result.get("data", {})

        if not isinstance(data, dict) or "result" not in data:
            failed += 1
            continue

        items = data["result"]

        if name == "get_event_details":

            if not isinstance(items, dict):
                failed += 1
                continue

            if items.get("found") is False:
                successful += 1
                continue

            if items.get("found") is not True:
                failed += 1
                continue

            items = [items]

        if not isinstance(items, list):
            failed += 1
            continue

        successful += 1

        for item in items:

            records += 1

            if name == "search_news_by_date":
                sources = [item]

            elif name == "get_event_details":
                sources = item.get("articles", [])

            else:
                sources = item.get("sources", [])

            for source in sources:

                url = source.get("url")

                if isinstance(url, str) and url.startswith(
                    ("https://", "http://")
                ):
                    urls.add(url)

    return {
        "urls": urls,
        "successful": successful,
        "failed": failed,
        "records": records,
        "resources": resources,
    }


def extract_urls(answer):
    """답변에 포함된 HTTP 및 HTTPS URL을 추출한다."""

    matches = re.findall(
        r'https?://[^\s<>"\'\[\]()]+',
        answer,
        flags=re.IGNORECASE,
    )

    return {
        url.rstrip(".,;:!?")
        for url in matches
    }



def normalize_citations(answer, registered_ids):
    """등록된 출처의 괄호 표기를 대괄호 표기로 통일한다.

    미등록 번호가 발견되면 정규화하지 않고 오류로 반환한다.
    """
    pattern = re.compile(
        r"\(\s*(S[1-9][0-9]*(?:\s*[,，]\s*S[1-9][0-9]*)*)\s*\)",
        flags=re.IGNORECASE,
    )

    invalid = False

    def replace(match):
        nonlocal invalid

        ids = re.split(r"\s*[,，]\s*", match.group(1))

        if any(source_id not in registered_ids for source_id in ids):
            invalid = True
            return match.group(0)

        return " ".join(f"[{source_id}]" for source_id in ids)

    normalized = pattern.sub(replace, answer)
    return normalized, invalid


def validate_answer(answer, messages, registry=None):
    """답변과 실제 조회된 출처를 비교한다."""

    evidence = collect_evidence(messages)

    def result(text, status):
        return {
            "answer": text,
            "status": status,
        }

    if not answer.strip():
        return result(
            "모델이 답변을 생성하지 못했습니다.",
            "empty_answer",
        )

    # 조회 실패와 정상적인 빈 결과를 구분한다.
    if evidence["failed"]:

        if not evidence["records"]:
            return result(
                "자료 조회 중 오류가 발생했습니다.",
                "tool_error",
            )

    if evidence["successful"] and not evidence["records"]:
        return result(
            "요청한 조건에 해당하는 자료가 "
            "시스템에서 조회되지 않았습니다.",
            "no_results",
        )

    # 뉴스 근거가 없는 답변은 그대로 반환하지 않는다.
    if not evidence["records"] and not evidence["resources"]:
        return result(
            "검색할 날짜, 기간 또는 관심 주제를 "
            "조금 더 구체적으로 알려주세요.",
            "needs_clarification",
        )

    # Resource만 조회한 답변은 기사 URL 검사 대상이 아니다.
    if not evidence["records"]:
        return result(answer, "resource_answer")


    if registry is not None:

        if not registry.id_to_url:
            return result(
                "조회된 뉴스의 출처를 확인할 수 없습니다.",
                "missing_evidence",
            )

        answer, invalid_parenthetical = normalize_citations(
            answer, registry.id_to_url
        )

        if invalid_parenthetical:
            return result(
                "확인되지 않은 출처 식별번호가 포함되어 "
                "결과를 제공하지 못했습니다.",
                "invalid_citation",
            )

        if re.search(r"https?://", answer, re.IGNORECASE):
            return result(
                "답변에 직접 생성된 URL이 포함되어 "
                "결과를 제공하지 못했습니다.",
                "invalid_citation",
            )

        markers = re.findall(
            r"\[S[^\]\n]*\]",
            answer,
            flags=re.IGNORECASE,
        )

        cited_ids = {
            marker[1:-1]
            for marker in markers
        }

        if cited_ids - registry.id_to_url.keys():
            return result(
                "확인되지 않은 출처 식별번호가 포함되어 "
                "결과를 제공하지 못했습니다.",
                "invalid_citation",
            )

        if not cited_ids:
            return result(
                "답변에 출처 식별번호가 누락되어 "
                "결과를 제공하지 못했습니다.",
                "missing_citation",
            )

        if any(
            registry.id_to_url[source_id] not in evidence["urls"]
            for source_id in cited_ids
        ):
            return result(
                "실제 조회 근거와 출처가 일치하지 않습니다.",
                "invalid_citation",
            )

        answer = re.sub(
            r"\[(S[1-9][0-9]*)\]",
            lambda match: (
                "[출처]("
                + registry.id_to_url[match.group(1)]
                + ")"
            ),
            answer,
        )

        if evidence["failed"]:
            answer += (
                "\n\n참고: 일부 자료 조회에 실패하여 "
                "확보된 자료를 기준으로 답변했습니다."
            )

        return result(answer, "passed")

    allowed = evidence["urls"]

    if not allowed:
        return result(
            "조회된 뉴스의 출처를 확인할 수 없습니다.",
            "missing_evidence",
        )

    cited = extract_urls(answer)

    # 실제 Tool이 반환하지 않은 URL은 허용하지 않는다.
    if cited - allowed:
        return result(
            "답변에 확인되지 않은 출처가 포함되어 "
            "결과를 제공하지 못했습니다.",
            "invalid_citation",
        )

    # 출처가 전혀 없다면 실제 조회된 URL을 첨부한다.
    if not cited:

        sources = "\n".join(
            f"- {url}" for url in sorted(allowed)
        )

        answer += (
            "\n\n[조회된 자료의 출처 목록]\n"
            + sources
        )

        status = "sources_appended"

    else:
        status = "passed"

    # 일부 조회가 실패했다면 사용자에게 알린다.
    if evidence["failed"]:

        answer += (
            "\n\n참고: 일부 자료 조회에 실패하여 "
            "확보된 자료를 기준으로 답변했습니다."
        )

    return result(answer, status)
