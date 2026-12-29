"""사건별 그룹 배정 결과를 원자적으로 저장한다."""

from core import analysis_state as refresh
from grouping.event_membership import add_membership
from grouping.deferred_events import clear_deferred


def save_assignments(conn, assignments, events, target_date):
    if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise RuntimeError("Foreign key enforcement is required")

    by_id = {event["event_id"]: event for event in events}
    created_groups = {}
    saved = 0

    # 그룹 생성과 소속 연결이 함께 성공해야 한다. 실패하면 바깥 작업을 유지한 채 이 구간만 되돌린다.
    conn.execute("SAVEPOINT event_assignment_save")

    try:
        refresh.migrate(conn)

        for assignment in assignments:
            event_id = assignment["event_id"]
            event = by_id[event_id]

            eligible = conn.execute("""
                SELECT 1
                FROM extracted_news_events AS e
                WHERE e.id = ?
                  AND NOT EXISTS (
                    SELECT 1
                    FROM event_extraction_reviews AS r
                    WHERE r.language = e.language
                      AND r.article_url = e.article_url
                      AND r.source_hash = e.source_hash
                      AND r.review_status = 'review_required'
                  )
            """, (event_id,)).fetchone()

            if eligible is None:
                raise ValueError("Event is missing or requires review")

            if assignment["new_group"]:
                index = assignment["group_index"]

                if index not in created_groups:
                    cursor = conn.execute("""
                        INSERT INTO news_event_groups (
                            target_date, representative_title
                        )
                        VALUES (?, ?)
                    """, (target_date, event["title"]))

                    created_groups[index] = cursor.lastrowid

                group_id = created_groups[index]

            else:
                group_id = assignment["group_id"]

                existing = conn.execute("""
                    SELECT 1
                    FROM news_event_groups
                    WHERE id = ? AND target_date = ?
                """, (group_id, target_date)).fetchone()

                if existing is None:
                    raise ValueError("Invalid group or target date")

            add_membership(conn, group_id, event_id)
            clear_deferred(conn, event_id)
            saved += 1

        conn.execute("RELEASE SAVEPOINT event_assignment_save")

    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT event_assignment_save")
        conn.execute("RELEASE SAVEPOINT event_assignment_save")
        raise

    return {
        "saved_events": saved,
        "created_groups": len(created_groups),
    }
