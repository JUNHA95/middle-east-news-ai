"""중동 뉴스 시스템의 기능을 MCP 도구로 제공한다."""

import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import database
from core.config import (
    DB_PATH,
    MIN_IMPORTANCE,
    MCP_ARTICLE_DEFAULT_LIMIT,
    MCP_BRIEFING_DEFAULT_LIMIT,
    MCP_HISTORY_DEFAULT_TOP_K,
)

from mcp_server.input_validation import (
    DateInput,
    ArticleLimit,
    BriefingLimit,
    HistoryTopK,
    Importance,
    GroupID,
    QueryInput,
    check_date_range,
)

from mcp.server.fastmcp import FastMCP

from search.news_by_date import search_news
from search.news_briefing import load_briefing
from search.search_history import search_history
from search.event_details import load_event_details
from mcp_server.resources import register_resources
from mcp_server.error_handling import (
    handle_tool_errors,
    validate_input,
)

from mcp_server.output_models import (
    NewsArticle,
    BriefingEvent,
    HistoryEvent,
    EventFound,
    EventNotFound,
)


# 1. MCP 서버 생성

mcp = FastMCP("Middle East News")
register_resources(mcp)


# 2. 입력값 검증

# 3. 날짜별 뉴스 조회

@mcp.tool()
@handle_tool_errors
def search_news_by_date(
    target_date: DateInput,
    end_date: DateInput | None = None,
    limit: ArticleLimit = MCP_ARTICLE_DEFAULT_LIMIT,
) -> list[NewsArticle]:
    """특정 날짜 또는 기간의 영어·아랍어 RSS 기사 제목과 원문 정보를 조회한다. 오늘 기사 제목 조회에도 사용한다. 사건 의미 검색이나 한국어 브리핑 조회에는 사용하지 않는다.

    target_date: 조회 시작 날짜(YYYY-MM-DD).
    end_date: 조회 종료 날짜. 생략하면 하루만 조회한다.
    limit: 최대 반환 기사 수. 생략하면 기본 제한값을 적용한다.

    결과는 최신 발행순이며 원문 제목, RSS 설명,
    발행일, 출처 URL 등을 포함한다.
    """

    if end_date is None:
        end_date = target_date

    validate_input(check_date_range, target_date, end_date)

    articles = search_news(target_date, end_date)

    return [
        NewsArticle.model_validate(article)
        for article in articles[:limit]
    ]


# 4. 한국어 일일 브리핑 조회

@mcp.tool()
@handle_tool_errors
def get_daily_briefing(
    target_date: DateInput,
    min_importance: Importance = MIN_IMPORTANCE,
    end_date: DateInput | None = None,
    limit: BriefingLimit = MCP_BRIEFING_DEFAULT_LIMIT,
) -> list[BriefingEvent]:
    """특정 날짜 또는 기간의 저장된 한국어 주요 사건 요약을 조회한다. 오늘의 뉴스 요약에도 사용한다. 개별 RSS 기사 목록이나 자유로운 사건 의미 검색에는 사용하지 않는다.

    target_date: 조회 시작 날짜(YYYY-MM-DD).
    min_importance: 최소 중요도(1~5).
    end_date: 조회 종료 날짜. 생략하면 하루만 조회한다.
    limit: 최대 반환 사건 수. 생략하면 기본 제한값을 적용한다.

    중요도순으로 사건 ID, 날짜, 대표 제목,
    한국어 요약, 출처 URL 및 언어를 반환한다.
    """

    if end_date is None:
        end_date = target_date

    validate_input(check_date_range, target_date, end_date)

    events = load_briefing(
        target_date,
        min_importance,
        end_date=end_date,
        limit=limit,
    )

    return [
        BriefingEvent.model_validate(event)
        for event in events
    ]


# 5. 과거 뉴스 의미 기반 검색

@mcp.tool()
@handle_tool_errors
def search_news_history(
    query: QueryInput,
    top_k: HistoryTopK = MCP_HISTORY_DEFAULT_TOP_K,
    start_date: DateInput | None = None,
    end_date: DateInput | None = None,
    min_importance: Importance | None = None,
) -> list[HistoryEvent]:
    """자연어 질문과 의미가 관련된 과거 사건을 검색한다. 사건의 내용, 원인, 경과, 관계, 비교 또는 여러 자료의 종합에 필요한 근거를 찾을 때 사용한다. 날짜 조건도 함께 적용할 수 있다. 단순한 날짜별 기사 목록이나 저장된 브리핑 조회에는 사용하지 않는다.

    query: 검색할 자연어 질문.
    top_k: 최대 반환 사건 수. 허용 범위는 입력 스키마를 따른다.
    start_date: 검색 시작 날짜(YYYY-MM-DD).
    end_date: 검색 종료 날짜(YYYY-MM-DD).
    min_importance: 최소 중요도(1~5).

    날짜와 중요도 조건은 선택 사항이다.
    사건 ID, 날짜, 제목, 한국어 요약, 중요도,
    코사인 유사도, 출처 URL 및 언어를 반환한다.

    유사도는 관련성의 정도이며 사실 정확도를 의미하지 않는다.
    """

    validate_input(check_date_range, start_date, end_date)

    with database.session(DB_PATH, read_only=True) as connection:
        events = search_history(
            connection,
            query,
            top_k,
            start_date=start_date,
            end_date=end_date,
            min_importance=min_importance,
            include_details=True,
        )

    return [
        HistoryEvent.model_validate(event)
        for event in events
    ]


# 6. 사건 상세 조회

@mcp.tool(structured_output=True)
@handle_tool_errors
def get_event_details(group_id: GroupID) -> EventFound | EventNotFound:
    """사용자가 지정했거나 이전 검색·브리핑 결과에서 확인한 사건 ID로 상세 정보와 원본 RSS 근거를 조회한다. 사건 ID를 추측해서 호출하지 않는다.

    group_id: 브리핑 또는 과거 뉴스 검색에서 반환된 사건 ID.

    사건 날짜, 제목, 중요도, 중요도 판단 이유,
    한국어 요약, 검증 상태 및 소속 기사 정보를 반환한다.

    기존 기사 그룹에는 원문 제목, RSS 설명, 언어,
    발행 시각, 출처 URL이 포함된다.

    추출 사건 그룹에는 개별 사건 ID와 AI 추출 사건 제목,
    해당 사건의 실제 RSS 원문 근거(evidence)가 추가된다.

    event_title은 AI가 생성한 참고 정보이며 원문 근거가 아니다.
    추출 사건의 description은 사건별 원문 근거를 연결한 값이다.
    원본 기사 제목 전체를 해당 사건의 근거로 간주하지 않는다.
    article_count는 중복을 제외한 원본 기사 수이다.
    하나의 기사에서 여러 사건 근거가 반환될 수 있다.

    기사 전문을 제공하는 도구는 아니다.
    검증 상태는 시스템 내부의 검증 결과이며,
    사실의 절대적인 정확성을 보장하지 않는다.
    """

    with database.session(DB_PATH, read_only=True) as connection:
        result = load_event_details(connection, group_id)

    if result is None:
        return EventNotFound(
            group_id=group_id,
            found=False,
            message="조회 가능한 검증 완료 사건이 없습니다.",
        )

    return EventFound.model_validate({"found": True, **result})


# 7. MCP 서버 실행

if __name__ == "__main__":
    mcp.run(transport="stdio")
