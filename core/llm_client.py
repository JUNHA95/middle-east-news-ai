"""LangChain 기반 공통 Ollama 모델 호출 모듈."""

from langchain_ollama import ChatOllama
from langchain_core.messages import (
    SystemMessage,
    HumanMessage,
    AIMessage,
)


def invoke_chat(payload, *, url, timeout):
    """기존 Ollama 요청 설정과 응답 구조를 유지한다."""

    supported = {
        "model", "messages", "stream",
        "think", "format", "options",
    }

    unknown = set(payload) - supported

    if unknown:
        raise ValueError(
            f"지원하지 않는 모델 호출 설정: {unknown}"
        )

    if payload.get("stream", False):
        raise ValueError("스트리밍 호출은 지원하지 않습니다.")

    kwargs = {
        "model": payload["model"],
        # 호출부는 전체 API 주소를 넘기지만 ChatOllama는 기본 주소에 요청 경로를 붙인다.
        "base_url": url.rsplit("/api/", 1)[0],
        "client_kwargs": {"timeout": timeout},
    }

    if "format" in payload:
        kwargs["format"] = payload["format"]

    if "think" in payload:
        kwargs["reasoning"] = payload["think"]

    options = payload.get("options", {})

    if set(options) - {"temperature"}:
        raise ValueError("지원하지 않는 모델 옵션")

    kwargs.update(options)

    message_types = {
        "system": SystemMessage,
        "user": HumanMessage,
        "assistant": AIMessage,
    }

    messages = [
        message_types[item["role"]](
            content=item["content"]
        )
        for item in payload["messages"]
    ]

    model = ChatOllama(**kwargs)
    response = model.invoke(messages)

    if not isinstance(response.content, str):
        raise ValueError("모델 응답이 문자열이 아닙니다.")

    return {
        "message": {
            "role": "assistant",
            "content": response.content,
        }
    }
