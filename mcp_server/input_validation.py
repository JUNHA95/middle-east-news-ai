"""MCP Tool의 입력 자료형과 허용 범위를 정의한다."""

from datetime import date
from typing import Annotated

from pydantic import Field, Strict, AfterValidator

from core.config import (
    MCP_ARTICLE_MAX_LIMIT,
    MCP_BRIEFING_MAX_LIMIT,
    MCP_HISTORY_MAX_TOP_K,
    MCP_QUERY_MAX_LENGTH,
)


# 1. 날짜 검증
def check_date(value: str) -> str:
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ValueError(
            "날짜는 YYYY-MM-DD 형식이어야 합니다."
        ) from None

    if parsed.isoformat() != value:
        raise ValueError(
            "날짜는 YYYY-MM-DD 형식이어야 합니다."
        )

    return value


def check_date_range(start_date, end_date):
    if start_date is not None:
        check_date(start_date)

    if end_date is not None:
        check_date(end_date)

    if (
        start_date is not None
        and end_date is not None
        and start_date > end_date
    ):
        raise ValueError(
            "시작 날짜가 종료 날짜보다 늦을 수 없습니다."
        )


# 2. 검색어 검증
def check_query(value: str) -> str:
    value = value.strip()

    if not value:
        raise ValueError("검색어를 입력해야 합니다.")

    return value


# 3. 엄격한 입력 자료형
DateInput = Annotated[
    str,
    Strict(),
    Field(min_length=10, max_length=10),
    AfterValidator(check_date),
]

ArticleLimit = Annotated[
    int,
    Strict(),
    Field(ge=1, le=MCP_ARTICLE_MAX_LIMIT),
]

BriefingLimit = Annotated[
    int,
    Strict(),
    Field(ge=1, le=MCP_BRIEFING_MAX_LIMIT),
]

HistoryTopK = Annotated[
    int,
    Strict(),
    Field(ge=1, le=MCP_HISTORY_MAX_TOP_K),
]

Importance = Annotated[
    int,
    Strict(),
    Field(ge=1, le=5),
]

GroupID = Annotated[
    int,
    Strict(),
    Field(ge=1, le=9223372036854775807),
]

QueryInput = Annotated[
    str,
    Strict(),
    Field(min_length=1, max_length=MCP_QUERY_MAX_LENGTH),
    AfterValidator(check_query),
]
