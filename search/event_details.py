"""검증된 사건의 상세 정보와 원본 RSS 근거를 조회한다."""

import sqlite3

from core import analysis_state as refresh


def load_event_details(connection, group_id):
    if type(group_id) is not int or group_id < 1:
        raise ValueError("group_id는 양의 정수여야 합니다.")

    # 사건 정보와 소속 기사를 동일한 DB 읽기 시점에서 조회한다.
    with refresh.read_snapshot(connection):

        # 1. 검증을 통과한 유효 사건 조회
        event = connection.execute("""
            SELECT
                g.id,
                g.target_date,
                g.representative_title,
                i.importance,
                i.reason,
                s.summary_ko,
                v.is_valid
            FROM news_event_groups AS g
            JOIN news_event_importance AS i
                ON g.id = i.group_id
            JOIN news_event_summaries AS s
                ON g.id = s.group_id
            JOIN news_event_validation AS v
                ON g.id = v.group_id
            WHERE g.id = ?
              AND v.is_valid = 1
        """ + refresh.visible(connection), (group_id,)).fetchone()

        if event is None:
            return None

        # 2. 언어와 URL을 기준으로 원본 기사 연결
        rows = connection.execute("""
            SELECT
                m.language,
                m.article_url,
                COALESCE(a.title, e.title),
                COALESCE(a.description, e.description),
                COALESCE(a.published_at, e.published_at)
            FROM news_event_members AS m
            LEFT JOIN articles AS a
                ON m.language = 'ar'
                AND a.url = m.article_url
            LEFT JOIN english_articles AS e
                ON m.language = 'en'
                AND e.url = m.article_url
            WHERE m.group_id = ?
            ORDER BY m.article_url
        """, (group_id,)).fetchall()

        if not rows:
            raise sqlite3.IntegrityError(
                "사건에 연결된 기사가 없습니다."
            )

        articles = []

        for language, url, title, description, published_at in rows:

            if title is None:
                raise sqlite3.IntegrityError(
                    "사건에 연결된 원본 기사가 누락되었습니다."
                )

            articles.append({
                "language": language,
                "url": url,
                "title": title,
                "description": description,
                "published_at": published_at,
            })

        # 3. 사건 분석 결과와 원본 기사 근거 통합
        return {
            "group_id": event[0],
            "date": event[1],
            "title": event[2],
            "importance": event[3],
            "importance_reason": event[4],
            "summary": event[5],
            "is_valid": bool(event[6]),
            "article_count": len(articles),
            "articles": articles,
            "evidence_type": "rss_title_and_description",
        }
