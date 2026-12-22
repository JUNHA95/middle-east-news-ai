"""BGE-M3로 과거 뉴스 사건을 의미 기반 검색한다."""

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import database
from core.config import DB_PATH
from core import analysis_state as refresh
from core.pipeline_result import reported, complete

from search.embedding import embed_text
from search.similarity import cosine_similarity
from datetime import date


# 1. 검색 대상 사건과 벡터 조회

def load_indexed_events(
    connection,
    *,
    start_date=None,
    end_date=None,
    min_importance=None,
    include_details=False,
):
    conditions = []
    params = []

    if start_date is not None:
        conditions.append("g.target_date >= ?")
        params.append(start_date)

    if end_date is not None:
        conditions.append("g.target_date <= ?")
        params.append(end_date)

    if min_importance is not None:
        conditions.append("i.importance >= ?")
        params.append(min_importance)

    filters = "".join(
        " AND " + condition for condition in conditions
    )

    importance_column = (
        ", i.importance" if include_details else ""
    )

    importance_join = (
        " LEFT JOIN news_event_importance AS i"
        " ON g.id = i.group_id "
        if include_details or min_importance is not None
        else ""
    )

    with refresh.read_snapshot(connection):
        exists = connection.execute("""
            SELECT 1
            FROM sqlite_master
            WHERE type = 'table'
              AND name = 'news_event_embeddings'
        """).fetchone()

        if not exists:
            return []

        rows = connection.execute("""
            SELECT
                g.id,
                g.target_date,
                g.representative_title,
                s.summary_ko,
                e.embedding
            """ + importance_column + """
            FROM news_event_groups AS g
            JOIN news_event_summaries AS s
                ON g.id = s.group_id
            JOIN news_event_validation AS v
                ON g.id = v.group_id
            JOIN news_event_embeddings AS e
                ON g.id = e.group_id
        """ + importance_join + """
            WHERE v.is_valid = 1
        """ + refresh.visible(connection) + filters, params).fetchall()

    return rows


# 2. 질문과 사건 벡터의 코사인 유사도 비교

def search_history(
    connection,
    query,
    top_k,
    *,
    start_date=None,
    end_date=None,
    min_importance=None,
    include_details=False,
):
    if not query.strip():
        raise ValueError("검색어를 입력해야 합니다.")

    if top_k < 1:
        raise ValueError("top_k는 1 이상이어야 합니다.")

    for value in (start_date, end_date):
        if value is not None:
            if date.fromisoformat(value).isoformat() != value:
                raise ValueError("날짜는 YYYY-MM-DD 형식이어야 합니다.")

    if start_date and end_date and start_date > end_date:
        raise ValueError("시작 날짜가 종료 날짜보다 늦을 수 없습니다.")

    if min_importance is not None:
        if not 1 <= min_importance <= 5:
            raise ValueError("중요도는 1~5 사이여야 합니다.")

    # 사건과 출처를 동일한 DB 읽기 시점에서 확보한다.
    sources = {}

    with refresh.read_snapshot(connection):
        events = load_indexed_events(
            connection,
            start_date=start_date,
            end_date=end_date,
            min_importance=min_importance,
            include_details=include_details,
        )

        if include_details and events:
            group_ids = {row[0] for row in events}

            rows = connection.execute("""
                SELECT group_id, language, article_url
                FROM news_event_members
                ORDER BY group_id, article_url
            """).fetchall()

            for group_id, language, url in rows:
                if group_id in group_ids:
                    sources.setdefault(group_id, []).append({
                        "language": language,
                        "url": url,
                    })

    if not events:
        return []

    query_vector = embed_text(query)

    results = []

    for row in events:
        group_id, event_date, title, summary, embedding = row[:5]
        event_vector = json.loads(embedding)
        score = cosine_similarity(query_vector, event_vector)

        result = {
            "group_id": group_id,
            "date": event_date,
            "title": title,
            "summary": summary,
            "score": score,
        }

        if include_details:
            result["importance"] = row[5]
            result["sources"] = sources.get(group_id, [])

        results.append(result)

    results.sort(key=lambda item: item["score"], reverse=True)

    return results[:top_k]


# 3. 실행

@reported("search_history", read_only=True)
def main(progress):
    parser = argparse.ArgumentParser()
    parser.add_argument("--query", required=True)
    parser.add_argument("--top-k", type=int, default=5)
    args = parser.parse_args()

    if args.top_k < 1:
        parser.error("--top-k는 1 이상이어야 합니다.")

    if not args.query.strip():
        parser.error("검색어를 입력해야 합니다.")

    with database.session(DB_PATH, read_only=True) as connection:
        query = progress.start("query", 1)

        progress.scope = "search"
        try:
            results = search_history(
                connection,
                args.query,
                args.top_k,
            )

        except Exception:
            complete(query, failed=True)
            raise
        complete(query)
        progress.count("matches", len(results))

    progress.scope = "output"
    print(f"\n검색어: {args.query}")
    print(f"검색 결과: {len(results)}건\n")

    for index, result in enumerate(results, start=1):
        print(
            f"{index}. [{result['date']}] "
            f"유사도 {result['score']:.4f}"
        )
        print(f"제목: {result['title']}")
        print(f"요약: {result['summary']}\n")


if __name__ == "__main__":
    raise SystemExit(main())
