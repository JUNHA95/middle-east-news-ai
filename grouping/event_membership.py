"""추출된 사건과 기존 사건 그룹을 연결하는 별도 저장 계층."""



def prepare_db(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS news_extracted_event_members (
            group_id INTEGER NOT NULL,
            extracted_event_id INTEGER NOT NULL UNIQUE,
            PRIMARY KEY (group_id, extracted_event_id),
            FOREIGN KEY (group_id)
                REFERENCES news_event_groups(id),
            FOREIGN KEY (extracted_event_id)
                REFERENCES extracted_news_events(id)
        )
    """)


def add_membership(connection, group_id, extracted_event_id):
    """사건 하나를 그룹 하나에 연결한다. 중복·충돌은 오류로 처리한다."""
    connection.execute("""
        INSERT INTO news_extracted_event_members (
            group_id, extracted_event_id
        )
        VALUES (?, ?)
    """, (group_id, extracted_event_id))


def get_group_events(connection, group_id):
    """그룹에 연결된 사건과 원문 근거를 조회한다."""
    return connection.execute("""
        SELECT
            e.id,
            e.language,
            e.article_url,
            e.event_title,
            e.related_facts_json,
            e.evidence_json
        FROM news_extracted_event_members AS m
        JOIN extracted_news_events AS e
            ON e.id = m.extracted_event_id
        WHERE m.group_id = ?
        ORDER BY e.id
    """, (group_id,)).fetchall()
