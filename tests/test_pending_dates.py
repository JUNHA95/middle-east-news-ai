"""미처리 날짜 선정 기능을 격리 DB에서 검증한다."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from search import pending_dates as pd


class PendingDateTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.db = Path(self.temp.name) / "test.db"
        self.conn = sqlite3.connect(self.db)
        self.addCleanup(self.conn.close)

        self.binding = patch.object(pd, "DB_PATH", self.db)
        self.binding.start()
        self.addCleanup(self.binding.stop)

        self.conn.executescript("""
            CREATE TABLE articles (
                id INTEGER PRIMARY KEY,
                url TEXT,
                published_at TEXT
            );

            CREATE TABLE english_articles (
                id INTEGER PRIMARY KEY,
                url TEXT,
                published_at TEXT
            );

            CREATE TABLE arabic_relevance (
                article_id INTEGER PRIMARY KEY,
                is_related INTEGER
            );

            CREATE TABLE english_relevance (
                article_id INTEGER PRIMARY KEY,
                is_related INTEGER
            );

            CREATE TABLE news_event_groups (
                id INTEGER PRIMARY KEY,
                target_date TEXT
            );

            CREATE TABLE news_event_members (
                group_id INTEGER,
                article_url TEXT
            );

            CREATE TABLE news_event_importance (
                group_id INTEGER PRIMARY KEY,
                importance INTEGER,
                reason TEXT
            );

            CREATE TABLE news_event_summaries (
                group_id INTEGER PRIMARY KEY,
                summary_ko TEXT
            );

            CREATE TABLE news_event_validation (
                group_id INTEGER PRIMARY KEY,
                is_valid INTEGER,
                errors TEXT
            );
        """)

        self.today = "2025-01-05"
        self.minimum = 4

    def article(self, url, published, related=1, language="ar"):
        table, relevance = (
            ("articles", "arabic_relevance")
            if language == "ar"
            else ("english_articles", "english_relevance")
        )

        cursor = self.conn.execute(
            f"INSERT INTO {table}(url, published_at) VALUES (?, ?)",
            (url, published),
        )

        self.conn.execute(
            f"INSERT INTO {relevance} VALUES (?, ?)",
            (cursor.lastrowid, related),
        )

        self.conn.commit()

    def event(self, day, importance=None, summary=None, valid=None):
        cursor = self.conn.execute(
            "INSERT INTO news_event_groups(target_date) VALUES (?)",
            (day,),
        )
        gid = cursor.lastrowid

        if importance is not None:
            self.conn.execute(
                "INSERT INTO news_event_importance VALUES (?, ?, ?)",
                (gid, importance, "test"),
            )

        if summary is not None:
            self.conn.execute(
                "INSERT INTO news_event_summaries VALUES (?, ?)",
                (gid, summary),
            )

        if valid is not None:
            self.conn.execute(
                "INSERT INTO news_event_validation VALUES (?, ?, ?)",
                (gid, valid, "[]"),
            )

        self.conn.commit()
        return gid

    def discover(self):
        return pd.discover_dates(self.today, self.minimum)

    # 1. 추가 작업이 없으면 오늘만 선정
    def test_today_only(self):
        self.assertEqual(self.discover()["dates"], [self.today])

    # 2. 늦게 수집된 과거 기사
    def test_late_article(self):
        self.article("a", "Thu, 02 Jan 2025 01:00:00 GMT")
        self.assertEqual(
            self.discover()["dates"],
            ["2025-01-02", self.today],
        )

    # 3. 기존 그룹에 연결되지 않은 신규 기사
    def test_existing_group_new_article(self):
        self.event("2025-01-02", 4, "summary", 1)
        self.article("new", "Thu, 02 Jan 2025 01:00:00 GMT")
        self.assertEqual(
            self.discover()["article_dates"],
            ["2025-01-02"],
        )

    # 4. 이미 연결된 기사는 제외
    def test_linked_article(self):
        self.article("a", "Thu, 02 Jan 2025 01:00:00 GMT")
        gid = self.event("2025-01-02", 4, "summary", 1)

        self.conn.execute(
            "INSERT INTO news_event_members VALUES (?, ?)",
            (gid, "a"),
        )
        self.conn.commit()

        self.assertEqual(self.discover()["dates"], [self.today])

    # 5. 여러 날짜와 언어, 날짜 중복 제거
    def test_multiple_dates(self):
        self.article("a", "Thu, 02 Jan 2025 01:00:00 GMT")
        self.article("b", "Fri, 03 Jan 2025 01:00:00 GMT",
                     language="en")
        self.article("c", "Thu, 02 Jan 2025 02:00:00 GMT",
                     language="en")

        self.assertEqual(
            self.discover()["dates"],
            ["2025-01-02", "2025-01-03", self.today],
        )

    # 6. 한국 시간 기준 날짜 경계
    def test_kst_boundary(self):
        self.article("a", "Thu, 02 Jan 2025 16:00:00 GMT")
        self.assertEqual(
            self.discover()["article_dates"],
            ["2025-01-03"],
        )

    # 7. 중동 관련성이 없는 기사는 제외
    def test_unrelated(self):
        self.article("a", "Thu, 02 Jan 2025 01:00:00 GMT", 0)
        self.assertEqual(self.discover()["dates"], [self.today])

    # 8. 미래 발행일은 제외
    def test_future(self):
        self.article("a", "Mon, 06 Jan 2025 01:00:00 GMT")
        self.assertEqual(self.discover()["dates"], [self.today])

    # 9. 잘못된 발행일은 별도 집계
    def test_invalid_date(self):
        self.article("a", "invalid")
        result = self.discover()

        self.assertEqual(result["dates"], [self.today])
        self.assertEqual(result["invalid_publication_dates"], 1)

    # 10. 중요도 평가 미완료
    def test_pending_rank(self):
        self.event("2025-01-02")
        self.assertEqual(
            self.discover()["analysis_dates"],
            ["2025-01-02"],
        )

    # 11. 요약 미완료
    def test_pending_summary(self):
        self.event("2025-01-02", 4)
        self.assertEqual(
            self.discover()["analysis_dates"],
            ["2025-01-02"],
        )

    # 12. 검증 미완료
    def test_pending_validation(self):
        self.event("2025-01-02", 4, "summary")
        self.assertEqual(
            self.discover()["analysis_dates"],
            ["2025-01-02"],
        )

    # 13. 검증 불통과
    def test_failed_validation(self):
        self.event("2025-01-02", 4, "summary", 0)
        self.assertEqual(
            self.discover()["analysis_dates"],
            ["2025-01-02"],
        )

    # 14. 중요도 기준 미달은 제외
    def test_below_threshold(self):
        self.event("2025-01-02", 3)
        self.assertEqual(self.discover()["dates"], [self.today])

    # 15. 분석 완료 사건은 제외
    def test_completed_event(self):
        self.event("2025-01-02", 4, "summary", 1)
        self.assertEqual(self.discover()["dates"], [self.today])

    # 16. 조회 전후 DB 내용 보존
    def test_read_only(self):
        self.event("2025-01-02", 4, "summary", 1)
        before = self.db.read_bytes()

        self.discover()

        self.assertEqual(before, self.db.read_bytes())


    # 17. 최초 실행: 사건 및 분석 테이블이 없는 경우
    def test_initial_database(self):
        self.conn.executescript("""
            DROP TABLE news_event_members;
            DROP TABLE news_event_groups;
            DROP TABLE news_event_importance;
            DROP TABLE news_event_summaries;
            DROP TABLE news_event_validation;
        """)

        self.article("late", "Thu, 02 Jan 2025 01:00:00 GMT")

        self.assertEqual(
            self.discover()["dates"],
            ["2025-01-02", self.today],
        )

    # 18. 사건 그룹은 있지만 분석 테이블이 없는 경우
    def test_missing_analysis_tables(self):
        self.event("2025-01-02")

        self.conn.executescript("""
            DROP TABLE news_event_importance;
            DROP TABLE news_event_summaries;
            DROP TABLE news_event_validation;
        """)

        self.assertEqual(
            self.discover()["analysis_dates"],
            ["2025-01-02"],
        )

    # 재분석 테스트용 상태 구성
    def refresh_event(self, state, importance=None,
                      summary=None, errors=None):
        gid = self.event("2025-01-02", 4, "old summary", 1)

        self.conn.execute("BEGIN IMMEDIATE")
        pd.refresh.migrate(self.conn)

        self.conn.execute("""
            UPDATE news_event_refresh
            SET state = ?,
                importance = ?,
                reason = ?,
                summary_ko = ?,
                errors = ?
            WHERE group_id = ?
        """, (
            state, importance,
            "test" if importance is not None else None,
            summary, errors, gid,
        ))

        self.conn.commit()
        return gid

    # 19. 기존 분석이 남아 있어도 신규 기사 반영 후 재분석
    def test_refresh_pending(self):
        self.refresh_event("pending")
        self.assertEqual(
            self.discover()["analysis_dates"],
            ["2025-01-02"],
        )

    # 20. 중요도 평가 도중 중단
    def test_refresh_running(self):
        self.refresh_event("running")
        self.assertEqual(
            self.discover()["analysis_dates"],
            ["2025-01-02"],
        )

    # 21. 재분석 실패 후 요약 재시도
    def test_refresh_failed(self):
        self.refresh_event("failed", importance=4)
        self.assertEqual(
            self.discover()["analysis_dates"],
            ["2025-01-02"],
        )

    # 22. 신규 요약 검증 미완료
    def test_refresh_validation_pending(self):
        self.refresh_event(
            "running", importance=4, summary="new summary"
        )
        self.assertEqual(
            self.discover()["analysis_dates"],
            ["2025-01-02"],
        )

    # 23. 신규 요약 검증 불통과
    def test_refresh_rejected(self):
        self.refresh_event(
            "rejected", importance=4,
            summary="new summary", errors='["test"]'
        )
        self.assertEqual(
            self.discover()["analysis_dates"],
            ["2025-01-02"],
        )

    # 24. 재분석 결과 중요도 기준 미달
    def test_refresh_below_threshold(self):
        self.refresh_event("below_threshold", importance=3)
        self.assertEqual(self.discover()["dates"], [self.today])

    # 25. 재분석 및 검증 완료
    def test_refresh_verified(self):
        self.refresh_event("verified")
        self.assertEqual(self.discover()["dates"], [self.today])

    # 26. 날짜 조회 중 기존 분석 결과 보존
    def test_refresh_preserves_previous(self):
        self.refresh_event("pending")
        before = self.db.read_bytes()

        self.discover()

        self.assertEqual(before, self.db.read_bytes())
        self.assertEqual(
            self.conn.execute(
                "SELECT summary_ko FROM news_event_summaries"
            ).fetchone()[0],
            "old summary",
        )


if __name__ == "__main__":
    unittest.main()
