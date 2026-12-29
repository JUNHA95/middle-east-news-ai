"""MCP Tool이 반환하는 데이터 구조를 정의한다."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mcp_server.input_validation import (
    DateInput,
    GroupID,
    Importance,
)


# 1. 공통 출력 검증 규칙
class OutputModel(BaseModel):
    model_config = ConfigDict(
        strict=True,
        extra="forbid",
        allow_inf_nan=False,
    )


# 2. 원본 기사 및 출처
class NewsSource(OutputModel):
    language: Literal["ar", "en"]
    url: str


class ArticleEvidence(NewsSource):
    title: str
    description: str | None
    published_at: str | None


class ExtractedEventEvidence(ArticleEvidence):
    source_type: Literal["extracted_event"]
    event_id: Annotated[int, Field(ge=1)]
    event_title: str
    evidence: Annotated[list[str], Field(min_length=1)]

    @model_validator(mode="after")
    def check_evidence(self):
        if any(not item.strip() for item in self.evidence):
            raise ValueError("비어 있는 원문 근거가 있습니다.")

        if self.description != "\\n".join(self.evidence):
            raise ValueError("사건 설명과 원문 근거가 일치하지 않습니다.")

        return self


class NewsArticle(ArticleEvidence):
    countries: None
    published_date: DateInput
    published_at_kst: str


# 3. 사건 공통 정보
class EventBase(OutputModel):
    group_id: GroupID
    date: DateInput
    title: str
    summary: str


# 4. 주요 뉴스 브리핑
class BriefingEvent(EventBase):
    importance: Importance
    sources: list[NewsSource]


# 5. 과거 뉴스 검색
class HistoryEvent(EventBase):
    importance: Importance | None
    score: Annotated[
        float,
        Field(ge=-1.0, le=1.0),
    ]
    sources: list[NewsSource]


# 6. 사건 상세 조회 성공
class EventFound(EventBase):
    found: Literal[True]
    importance: Importance
    importance_reason: str
    is_valid: Literal[True]
    article_count: Annotated[int, Field(ge=1)]
    articles: Annotated[
        list[ExtractedEventEvidence],
        Field(min_length=1),
    ]
    evidence_type: Literal["rss_event_evidence_excerpts"]

    @model_validator(mode="after")
    def check_article_count(self):
        unique_articles = {
            (article.language, article.url)
            for article in self.articles
        }

        if self.article_count != len(unique_articles):
            raise ValueError(
                "기사 수와 실제 고유 기사 수가 일치하지 않습니다."
            )

        return self


# 7. 조회 가능한 사건 없음
class EventNotFound(OutputModel):
    found: Literal[False]
    group_id: GroupID
    message: str
