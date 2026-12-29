"""로컬 Ollama 모델 호출 기능."""

import asyncio
from urllib.parse import urlsplit

import requests

from core.config import (
    MCP_AGENT_MODEL,
    MCP_AGENT_OLLAMA_URL,
    MCP_AGENT_TIMEOUT,
    MCP_AGENT_TEMPERATURE,
    MCP_AGENT_MAX_OUTPUT_TOKENS,
)


def chat_sync(messages, tools, response_format=None):

    # 외부 API 호출 방지
    endpoint = urlsplit(MCP_AGENT_OLLAMA_URL)

    if (
        endpoint.scheme != "http"
        or endpoint.hostname not in {
            "localhost", "127.0.0.1", "::1"
        }
        or endpoint.username is not None
        or endpoint.password is not None
    ):
        raise ValueError("Only local Ollama is allowed")

    payload = {
        "model": MCP_AGENT_MODEL,
        "messages": messages,
        "tools": tools,
        "think": bool(tools),
        "stream": False,
        "options": {
            "temperature": MCP_AGENT_TEMPERATURE,
            "num_predict": MCP_AGENT_MAX_OUTPUT_TOKENS,
        },
    }

    # 구조화 출력은 최종 답변 생성에만 사용한다.
    if response_format is not None:

        if tools:
            raise ValueError(
                "Structured output requires tools to be disabled"
            )

        payload["format"] = response_format

    with requests.Session() as session:

        # 시스템 프록시와 외부 리다이렉트 사용 방지
        session.trust_env = False

        response = session.post(
            MCP_AGENT_OLLAMA_URL,
            json=payload,
            timeout=MCP_AGENT_TIMEOUT,
            allow_redirects=False,
        )

        if response.status_code != 200:
            response.raise_for_status()
            raise RuntimeError("Unexpected Ollama response")

        message = response.json()["message"]

    if not isinstance(message, dict):
        raise RuntimeError("Invalid Ollama message")

    return message


async def chat(messages, tools, response_format=None):

    return await asyncio.to_thread(
        chat_sync,
        messages,
        tools,
        response_format,
    )
