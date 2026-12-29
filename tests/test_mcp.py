"""뉴스 조회 도구의 입력 제한, 조회 결과와 반환 형식을 검증한다."""
import sqlite3
from unittest.mock import patch

from fixtures import IsolatedDBTest
from core import database
from core import analysis_state as refresh
from processing.extract_events import source_hash

from mcp_server import server
from mcp.server.fastmcp.exceptions import ToolError

from search import news_by_date
from search import news_briefing
from search import search_history as history
from search.embedding import MODEL


class MCPTests(IsolatedDBTest):

    DATE = "2026-06-01"

    def setUp(self):
        super().setUp()
        self.bind(server, news_by_date, news_briefing)

    def make_group(self, state="verified", importance=4):
        article = self.add_article()

        event_id = self.add_extracted_event(
            article, source_hash(article)
        )

        gid = self.add_group(
            self.DATE, article["title"], [event_id]
        )

        with database.atomic(self.conn):
            self.conn.execute("""
                UPDATE news_event_refresh
                SET state='running',
                    importance=?,
                    reason='Test reason',
                    summary_ko='Test summary'
                WHERE group_id=?
            """, (importance, gid))

            refresh.publish(
                self.conn, gid, "Test summary", []
            )

            self.conn.execute("""
                INSERT INTO news_event_embeddings
                    (group_id, embedding, model)
                VALUES (?, ?, ?)
            """, (gid, "[1.0, 0.0]", MODEL))

            self.conn.execute("""
                UPDATE news_event_refresh
                SET state=?
                WHERE group_id=?
            """, (state, gid))

        return gid, event_id, article

    def test_raw_news(self):
        self.add_article(language="ar")
        self.add_article(language="en")

        result = server.search_news_by_date(
            self.DATE, limit=2
        )

        self.assertEqual(len(result), 2)

        self.assertEqual(
            {item.language for item in result},
            {"ar", "en"},
        )

    def test_article_limit(self):
        self.add_article()
        self.add_article()

        result = server.search_news_by_date(
            self.DATE, limit=1
        )

        self.assertEqual(len(result), 1)

    def test_briefing_verified_only(self):
        gid, _, _ = self.make_group()
        self.make_group(state="pending")
        self.make_group(state="rejected")

        result = server.get_daily_briefing(
            self.DATE, min_importance=4
        )

        self.assertEqual(
            [item.group_id for item in result],
            [gid],
        )

    def test_briefing_importance(self):
        gid, _, _ = self.make_group(importance=5)
        self.make_group(importance=3)

        result = server.get_daily_briefing(
            self.DATE, min_importance=4
        )

        self.assertEqual(
            [item.group_id for item in result],
            [gid],
        )

    def test_history_verified_only(self):
        gid, _, _ = self.make_group()
        self.make_group(state="pending")
        self.make_group(state="rejected")

        with patch.object(
            history, "embed_text",
            return_value=[1.0, 0.0],
        ):
            result = server.search_news_history(
                "Test query", top_k=5
            )

        self.assertEqual(
            [item.group_id for item in result],
            [gid],
        )

    def test_event_details_evidence(self):
        gid, event_id, article = self.make_group()

        result = server.get_event_details(gid)

        self.assertTrue(result.found)
        self.assertEqual(result.group_id, gid)
        self.assertEqual(result.article_count, 1)

        self.assertEqual(
            result.evidence_type,
            "rss_event_evidence_excerpts",
        )

        self.assertEqual(
            result.articles[0].event_id,
            event_id,
        )

        self.assertEqual(
            result.articles[0].evidence,
            [article["title"]],
        )

    def test_unverified_details_hidden(self):
        for state in (
            "pending", "running", "failed",
            "rejected", "below_threshold",
        ):
            with self.subTest(state=state):
                gid, _, _ = self.make_group(
                    state=state
                )

                result = server.get_event_details(gid)

                self.assertFalse(result.found)

    def test_missing_event(self):
        result = server.get_event_details(999)

        self.assertFalse(result.found)

    def test_invalid_date_range(self):
        with self.assertRaisesRegex(
            ToolError, "INVALID_INPUT"
        ):
            server.search_news_by_date(
                "2026-06-03",
                end_date="2026-06-01",
            )

    def test_database_error_sanitized(self):
        with patch.object(
            server, "search_news",
            side_effect=sqlite3.OperationalError(
                "private database path"
            ),
        ), patch(
            "mcp_server.error_handling.logger.exception"
        ):
            with self.assertRaises(ToolError) as caught:
                server.search_news_by_date(self.DATE)

        message = str(caught.exception)

        self.assertIn("DATABASE_ERROR", message)
        self.assertNotIn("private database path", message)

    def test_read_only_tools(self):
        gid, _, _ = self.make_group()

        before = self.db.read_bytes()

        server.search_news_by_date(self.DATE)
        server.get_daily_briefing(self.DATE)
        server.get_event_details(gid)

        with patch.object(
            history, "embed_text",
            return_value=[1.0, 0.0],
        ):
            server.search_news_history("Test query")

        self.assertEqual(
            before, self.db.read_bytes()
        )
