"""AI 클라이언트에 뉴스 시스템의 참고 정보를 제공한다."""

from core.config import (
    MIN_IMPORTANCE,
    MCP_ARTICLE_DEFAULT_LIMIT,
)
from processing import rank_events
from processing import summarize_events
from processing import validate_events


def register_resources(mcp):
    """뉴스 시스템의 읽기 전용 Resource를 등록한다."""

    # 1. 데이터 구조
    @mcp.resource("news://schema")
    def news_schema() -> str:
        """뉴스 조회 결과의 데이터 구조와 항목별 의미."""
        return f"""
# 뉴스 데이터 구조

## MCP 반환 구조
- 정상적인 Tool 반환 데이터는 result 항목에 담긴다.
- 기사 조회, 브리핑 조회, 과거 뉴스 검색은 목록을 반환한다.
- 사건 상세 조회는 객체를 반환한다.
- 빈 목록은 요청 조건에 해당하는 자료가 없다는 뜻이다.
- 조회 결과 없음과 Tool 실행 오류는 구분한다.

## 기사 조회 기준
- MCP 기본 기사 조회량: {MCP_ARTICLE_DEFAULT_LIMIT}건
- Agent는 조회량을 생략한 기사 검색 요청에 별도의 기본값을 적용한다.
- 사용자가 명시적으로 요청한 조회량은 허용 범위 내에서 적용한다.

## 사건 정보
- group_id: 동일 사건을 식별하는 ID
- date: 사건 분류 날짜
- title: 대표 기사 제목
- importance: 사건 중요도(1~5)
- importance_reason: AI의 중요도 판단 이유
- summary: AI가 생성한 한국어 요약
- is_valid: 내부 요약 검증 통과 여부
- score: 질문과 사건의 코사인 유사도
- found: 조회 가능한 사건 존재 여부
- article_count: 사건에 소속된 기사 수

## 출처 정보
- sources: 기사 언어와 출처 URL 목록
- articles: 사건에 소속된 RSS 기사 목록
- language: 기사 언어(ar 또는 en)
- url: 원본 기사 출처 URL
- title: 원본 기사 제목
- description: 원본 RSS 설명
- published_at: 원본 기사 발행 시각
- published_date: 한국 시간 기준 발행 날짜
- published_at_kst: 한국 시간으로 변환한 발행 시각
- collected_at: 수집 시각(DB 저장 항목)
- evidence_type: 제공되는 근거의 유형

## 참고 사항
- 반환 항목은 호출한 Tool에 따라 다르다.
- 사건 ID와 개별 기사 ID는 서로 다른 개념이다.
- RSS 기사 정보와 AI 생성 분석 정보는 구분해야 한다.
- found=false는 조회 가능한 검증 완료 사건이 없다는 뜻이다.

## Agent 출처 처리
- MCP Tool은 실제 기사 URL을 반환한다.
- Agent는 조회된 URL에 출처 식별번호(source_id)를 부여한다.
- 출처 식별번호는 S1, S2 등의 형태이며 현재 요청에서 관리된다.
- LLM에는 기사 URL 대신 출처 식별번호를 전달한다.
- LLM 답변의 출처 식별번호는 Python에서 실제 URL로 변환한다.
- 출처 식별번호는 기사 ID나 사건 ID와 다른 개념이다.
""".strip()

    # 2. 중요도 평가 기준
    @mcp.resource("news://importance")
    def news_importance() -> str:
        """현재 시스템의 중요도 평가 기준."""
        return f"""
# 중요도 평가 기준

평가 모델: {rank_events.MODEL}
기본 주요 뉴스 선정 기준: {MIN_IMPORTANCE}점 이상

다음은 현재 중요도 평가 모델에 적용되는 기준이다.
아래 내용은 기존 평가 절차를 설명하는 참고 자료이며,
새로운 평가를 실행하라는 요청이 아니다.

{rank_events.SYSTEM_PROMPT.strip()}

중요도 점수와 판단 이유는 AI의 평가 결과이며,
객관적으로 확정된 사실이나 사건의 정확도를 의미하지 않는다.
""".strip()

    # 3. 데이터 및 분석의 한계
    @mcp.resource("news://limitations")
    def news_limitations() -> str:
        """뉴스 수집, 요약, 검증 및 검색의 한계."""
        return f"""
# 데이터 및 분석의 한계

## 수집 범위
- 영어와 아랍어 RSS 데이터를 사용한다.
- 원본 기사 제목, RSS 설명, 발행 시각, 출처 URL을 제공한다.
- 기사 전문은 수집하지 않는다.
- 모든 중동 뉴스를 빠짐없이 수집한다고 보장하지 않는다.

## 중요도 평가
- 사용 모델: {rank_events.MODEL}
- 중요도 및 판단 이유는 AI가 생성한다.

## 한국어 요약
- 사용 모델: {summarize_events.MODEL}
- 다음은 현재 요약 모델에 적용되는 규칙이다.

{summarize_events.SYSTEM_PROMPT.strip()}

## 요약 검증
- 사용 모델: {validate_events.MODEL}
- 다음은 현재 검증 모델에 적용되는 규칙이다.

{validate_events.SYSTEM_PROMPT.strip()}

## Agent 답변 검증
- 뉴스 조회 답변에 출처 식별번호가 있는지 검사한다.
- 확인되지 않은 출처 식별번호 및 직접 생성된 URL을 차단한다.
- 검증된 출처 식별번호는 실제 조회된 URL로 변환한다.
- 출처 검증은 출처의 유효성을 확인하는 절차이다.
- 기사별 답변 내용과 해당 출처의 의미상 일치까지 검증하지는 않는다.
- 출처 검증을 통과한 답변에도 번역 오류, 사실관계 오류 및 정보 누락이 발생할 수 있다.
- 중요도 평가를 거치지 않은 기사를 주요 뉴스로 단정해서는 안 된다.

## 결과 해석
- 위 모델 규칙은 기존 처리 절차에 대한 참고 정보이다.
- 모델이 모든 규칙을 정확히 지킨다고 보장하지 않는다.
- 검증 통과는 내부 RSS 근거 비교를 통과했다는 뜻이다.
- 외부 자료를 이용한 독립적인 사실 검증은 수행하지 않는다.
- 중요도 판단 이유는 요약 검증의 직접적인 대상이 아니다.
- 검증을 통과한 요약에도 오류가 남아 있을 수 있다.
- 벡터 유사도는 의미적 관련성이며 사실 정확도가 아니다.
- 검색 결과가 없다고 실제 사건이 없었다는 뜻은 아니다.
""".strip()
