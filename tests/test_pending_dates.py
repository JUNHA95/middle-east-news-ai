"""지연 수집 기사와 미완료 분석에 따라 자동 실행 대상 날짜가 어떻게 달라지는지 확인한다."""
from fixtures import IsolatedDBTest
from core import database
from processing.extract_events import source_hash
from search import pending_dates as pd


class PendingDatesTests(IsolatedDBTest):

    TODAY = "2026-06-03"
    PAST = "2026-06-01"
    MINIMUM = 4

    def setUp(self):
        super().setUp()
        self.bind(pd)

    def discover(self):
        return pd.discover_dates(
            self.TODAY, self.MINIMUM
        )

    def make_group(self, state, importance=None,
                   summary=None, errors=None):

        group_id = self.add_group(
            self.PAST, "Test event"
        )

        with database.atomic(self.conn):
            self.conn.execute("""
                INSERT INTO news_event_refresh
                    (group_id, state, importance,
                     reason, summary_ko, errors)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(group_id) DO UPDATE SET
                    state=excluded.state,
                    importance=excluded.importance,
                    reason=excluded.reason,
                    summary_ko=excluded.summary_ko,
                    errors=excluded.errors
            """, (
                group_id, state, importance,
                "Test reason", summary, errors,
            ))

        return group_id

    def test_today_only(self):
        result = self.discover()

        self.assertEqual(result["dates"], [self.TODAY])
        self.assertFalse(result["article_dates"])
        self.assertFalse(result["analysis_dates"])

    def test_late_article(self):
        self.add_article()

        self.assertEqual(
            self.discover()["article_dates"],
            [self.PAST],
        )

    def test_both_languages(self):
        self.add_article(language="ar")
        self.add_article(language="en")

        self.assertEqual(
            self.discover()["article_dates"],
            [self.PAST],
        )

    def test_unrelated_article(self):
        self.add_article(related=False)
        self.assertFalse(self.discover()["article_dates"])

    def test_future_article(self):
        self.add_article(
            published_at="Thu, 04 Jun 2026 03:00:00 +0000"
        )
        self.assertFalse(self.discover()["article_dates"])

    def test_invalid_publication_date(self):
        self.add_article(published_at="invalid")

        result = self.discover()

        self.assertEqual(
            result["invalid_publication_dates"], 1
        )
        self.assertFalse(result["article_dates"])

    def test_kst_boundary(self):
        self.add_article(
            published_at="Sun, 31 May 2026 16:00:00 +0000"
        )

        self.assertEqual(
            self.discover()["article_dates"],
            [self.PAST],
        )

    def test_multiple_dates(self):
        self.add_article()
        self.add_article(
            published_at="Tue, 02 Jun 2026 03:00:00 +0000"
        )

        self.assertEqual(
            self.discover()["dates"],
            [self.PAST, "2026-06-02", self.TODAY],
        )

    def test_extracted_but_unassigned(self):
        article = self.add_article()

        self.add_extracted_event(
            article, source_hash(article)
        )

        self.assertEqual(
            self.discover()["article_dates"],
            [self.PAST],
        )

    def test_assigned_article(self):
        article = self.add_article()

        event_id = self.add_extracted_event(
            article, source_hash(article)
        )

        self.add_group(
            self.PAST,
            article["title"],
            [event_id],
        )

        result = self.discover()

        self.assertFalse(result["article_dates"])
        self.assertEqual(
            result["analysis_dates"], [self.PAST]
        )

    def test_pending_rank(self):
        self.make_group("pending")

        self.assertEqual(
            self.discover()["analysis_dates"],
            [self.PAST],
        )

    def test_pending_summary(self):
        self.make_group("pending", importance=4)

        self.assertEqual(
            self.discover()["analysis_dates"],
            [self.PAST],
        )

    def test_pending_validation(self):
        self.make_group(
            "pending",
            importance=4,
            summary="Test summary",
        )

        self.assertEqual(
            self.discover()["analysis_dates"],
            [self.PAST],
        )

    def test_running_analysis(self):
        self.make_group("running")

        self.assertEqual(
            self.discover()["analysis_dates"],
            [self.PAST],
        )

    def test_failed_analysis(self):
        self.make_group("failed")

        self.assertEqual(
            self.discover()["analysis_dates"],
            [self.PAST],
        )

    def test_below_threshold(self):
        self.make_group(
            "below_threshold", importance=3
        )

        self.assertFalse(
            self.discover()["analysis_dates"]
        )

    def test_rejected_event(self):
        self.make_group(
            "rejected",
            importance=4,
            summary="Test rejected summary",
            errors='["Test validation error"]',
        )

        self.assertFalse(
            self.discover()["analysis_dates"]
        )

    def test_rejected_event_reactivated(self):
        group_id = self.make_group(
            "rejected",
            importance=4,
            summary="Test rejected summary",
            errors='["Test validation error"]',
        )

        self.assertFalse(
            self.discover()["analysis_dates"]
        )

        with database.atomic(self.conn):
            self.conn.execute("""
                UPDATE news_event_refresh
                SET state='pending',
                    importance=NULL,
                    reason=NULL,
                    summary_ko=NULL,
                    errors=NULL
                WHERE group_id=?
            """, (group_id,))

        self.assertEqual(
            self.discover()["analysis_dates"],
            [self.PAST],
        )

    def test_read_only(self):
        self.add_article()

        before = self.db.read_bytes()

        self.discover()

        self.assertEqual(
            before, self.db.read_bytes()
        )
