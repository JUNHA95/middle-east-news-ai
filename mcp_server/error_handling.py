"""MCP Tool 실행 오류를 구분하고 내부 정보 노출을 방지한다."""

import logging
import sqlite3
from functools import wraps

import requests
from pydantic import ValidationError
from mcp.server.fastmcp.exceptions import ToolError


logger = logging.getLogger(__name__)


# 1. 클라이언트에 전달할 오류 메시지
ERROR_MESSAGES = {
    "INVALID_INPUT":
        "입력 조건이 올바르지 않습니다. 입력값을 확인하세요.",

    "DATABASE_ERROR":
        "뉴스 데이터베이스를 조회하지 못했습니다.",

    "MODEL_TIMEOUT":
        "검색 모델의 응답 시간이 초과되었습니다.",

    "MODEL_CONNECTION_ERROR":
        "검색 모델에 연결하지 못했습니다. Ollama 상태를 확인하세요.",

    "MODEL_REQUEST_ERROR":
        "검색 모델 요청을 처리하지 못했습니다.",

    "OUTPUT_VALIDATION_ERROR":
        "검색 결과가 정의된 출력 구조와 일치하지 않습니다.",

    "INTERNAL_ERROR":
        "뉴스 시스템 내부에서 오류가 발생했습니다.",
}


# 2. 발생한 오류의 유형 구분
def classify_error(error):

    if isinstance(error, ValidationError):
        return "OUTPUT_VALIDATION_ERROR"

    if isinstance(error, sqlite3.Error):
        return "DATABASE_ERROR"

    if isinstance(error, requests.exceptions.Timeout):
        return "MODEL_TIMEOUT"

    if isinstance(error, requests.exceptions.ConnectionError):
        return "MODEL_CONNECTION_ERROR"

    if isinstance(error, requests.exceptions.RequestException):
        return "MODEL_REQUEST_ERROR"

    return "INTERNAL_ERROR"


# 3. 날짜 범위 등 Tool 내부 입력 조건 검증
def validate_input(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)

    except ValueError:
        raise ToolError(
            "[INVALID_INPUT] "
            + ERROR_MESSAGES["INVALID_INPUT"]
        ) from None


# 4. MCP Tool 공통 오류 처리
def handle_tool_errors(function):

    @wraps(function)
    def wrapped(*args, **kwargs):

        try:
            return function(*args, **kwargs)

        except ToolError:
            raise

        except Exception as error:
            code = classify_error(error)

            # 상세 오류는 서버 로그에만 기록한다.
            logger.exception(
                "Tool execution failed: %s [%s]",
                function.__name__,
                code,
            )

            # 클라이언트에는 정해진 메시지만 전달한다.
            raise ToolError(
                f"[{code}] {ERROR_MESSAGES[code]}"
            ) from None

    return wrapped
