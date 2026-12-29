"""검증된 사건의 상세 정보와 원본 RSS 근거를 조회한다."""

from core import event_repository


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

        articles = event_repository.load_article_details(
            connection, group_id
        )

        evidence_type = "rss_event_evidence_excerpts"

        # 2. 사건 분석 결과와 해당 사건의 RSS 근거를 함께 반환한다.
        return {
            "group_id": event[0],
            "date": event[1],
            "title": event[2],
            "importance": event[3],
            "importance_reason": event[4],
            "summary": event[5],
            "is_valid": bool(event[6]),
            "article_count": len({
                (article["language"], article["url"])
                for article in articles
            }),
            "articles": articles,
            "evidence_type": evidence_type,
        }
