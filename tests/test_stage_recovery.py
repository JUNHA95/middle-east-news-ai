"""분류부터 벡터 저장까지 단계별 실패 후 재실행으로 누락된 작업을 복구할 수 있는지 검증한다."""
import io
import sys
import contextlib
from unittest.mock import patch

from fixtures import IsolatedDBTest
from core import database
from core import pipeline_result as pr
from processing import classify_arabic, classify_english
from processing import rank_events, summarize_events
from processing import validate_events, retry_events
from processing.extract_events import source_hash
from search import index_events
from search import search_history


class StageRecoveryTests(IsolatedDBTest):

    DATE = "2026-06-01"

    def setUp(self):
        super().setUp()

        self.bind(
            classify_arabic, classify_english,
            rank_events, summarize_events,
            validate_events, retry_events,
            index_events, search_history,
        )

        self.conn.execute(
            "CREATE TABLE lock_probe(id INTEGER PRIMARY KEY)"
        )

        self.stack.enter_context(
            contextlib.redirect_stdout(io.StringIO())
        )

    def call(self, module, status, *args):
        self.file.unlink(missing_ok=True)

        with patch.object(
            sys, "argv", [module.__name__, *args]
        ):
            code = module.main()

        result = pr.read_result(
            self.file, "test", expected_exit_code=code
        )

        self.assertEqual(result.status.value, status)
        return result

    def daily(self, module, status, *args):
        return self.call(
            module, status, "--date", self.DATE, *args
        )

    def probe(self):
        # 다른 연결에서 즉시 쓰기 잠금을 획득할 수 있어야 한다.
        with database.session(self.db) as db:
            db.execute("PRAGMA busy_timeout=0")

            with database.atomic(db):
                db.execute(
                    "INSERT INTO lock_probe DEFAULT VALUES"
                )

    def checked(self, value):
        def invoke(*args, **kwargs):
            self.probe()
            return value
        return invoke

    def make_group(self):
        article = self.add_article()

        event_id = self.add_extracted_event(
            article, source_hash(article)
        )

        return self.add_group(
            self.DATE, article["title"], [event_id]
        )

    def count(self, table):
        return self.conn.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()[0]

    def rank(self):
        with patch.object(
            rank_events, "evaluate_event",
            side_effect=self.checked((4, "Test reason")),
        ):
            self.daily(rank_events, "SUCCESS")

    def summarize(self):
        with patch.object(
            summarize_events, "summarize_event",
            side_effect=self.checked("Test summary"),
        ):
            self.daily(summarize_events, "SUCCESS")

    def validate(self, valid=True):
        with patch.object(
            validate_events, "validate_event",
            side_effect=self.checked(
                (valid, [] if valid else ["Test error"])
            ),
        ):
            self.daily(validate_events, "SUCCESS")

    def test_classifier_failure_recovery(self):
        for language, module, table in (
            ("ar", classify_arabic, "arabic_relevance"),
            ("en", classify_english, "english_relevance"),
        ):
            article = self.add_article(language=language)

            with database.atomic(self.conn):
                self.conn.execute(
                    f"DELETE FROM {table} WHERE article_id=?",
                    (article["id"],),
                )

            with patch.object(
                module, "classify_article",
                side_effect=TimeoutError,
            ):
                self.call(module, "FAILED")

            self.assertEqual(self.count(table), 0)

            with patch.object(
                module, "classify_article",
                side_effect=self.checked(True),
            ) as model:
                self.call(module, "SUCCESS")
                self.call(module, "NO_WORK")
                self.assertEqual(model.call_count, 1)

            self.assertEqual(self.count(table), 1)


    def test_langchain_transport_failure_recovery(self):
        import httpx
        from types import SimpleNamespace
        from core import llm_client

        article = self.add_article(language="en")

        with database.atomic(self.conn):
            self.conn.execute(
                "DELETE FROM english_relevance WHERE article_id=?",
                (article["id"],),
            )

        for error in (
            httpx.ConnectError("test connection failure"),
            httpx.ReadTimeout("test read timeout"),
        ):
            with self.subTest(error=type(error).__name__):
                with patch.object(
                    httpx.Client, "send", side_effect=error
                ) as transport:
                    self.call(classify_english, "FAILED")
                    self.assertGreater(transport.call_count, 0)

                self.assertEqual(
                    self.count("english_relevance"), 0
                )

        with patch.object(llm_client, "ChatOllama") as model:
            model.return_value.invoke.return_value = SimpleNamespace(
                content='{"is_related": true}'
            )

            self.call(classify_english, "SUCCESS")
            self.call(classify_english, "NO_WORK")

            self.assertEqual(
                model.return_value.invoke.call_count, 1
            )

        self.assertEqual(self.count("english_relevance"), 1)

    def test_rank_failure_recovery(self):
        self.make_group()

        with patch.object(
            rank_events, "evaluate_event",
            side_effect=TimeoutError,
        ):
            self.daily(rank_events, "FAILED")

        self.assertEqual(
            self.count("news_event_importance"), 0
        )

        self.rank()
        self.daily(rank_events, "NO_WORK")

    def test_summary_failure_recovery(self):
        self.make_group()
        self.rank()

        with patch.object(
            summarize_events, "summarize_event",
            side_effect=TimeoutError,
        ):
            self.daily(summarize_events, "FAILED")

        self.assertEqual(
            self.count("news_event_summaries"), 0
        )

        self.summarize()
        self.daily(summarize_events, "NO_WORK")

    def test_validation_failure_recovery(self):
        self.make_group()
        self.rank()
        self.summarize()

        with patch.object(
            validate_events, "validate_event",
            side_effect=TimeoutError,
        ):
            self.daily(validate_events, "FAILED")

        self.assertEqual(
            self.count("news_event_validation"), 0
        )

        self.validate()

        self.assertEqual(
            self.count("news_event_validation"), 1
        )

        self.daily(validate_events, "NO_WORK")

    def test_retry_failure_recovery(self):
        self.make_group()
        self.rank()
        self.summarize()
        self.validate(False)

        with patch.object(
            retry_events, "regenerate_summary",
            side_effect=TimeoutError,
        ):
            self.daily(retry_events, "FAILED")

        with patch.object(
            retry_events, "regenerate_summary",
            side_effect=self.checked("Corrected summary"),
        ), patch.object(
            retry_events, "validate_event",
            side_effect=self.checked((True, [])),
        ):
            self.daily(retry_events, "SUCCESS")

        self.assertEqual(
            self.conn.execute(
                "SELECT is_valid FROM news_event_validation"
            ).fetchone(),
            (1,),
        )

    def test_index_failure_recovery(self):
        self.make_group()
        self.rank()
        self.summarize()
        self.validate()

        with patch.object(
            index_events, "embed_text",
            side_effect=TimeoutError,
        ):
            result = self.call(index_events, "FAILED")

        self.assertEqual(
            result.errors[0]["scope"], "embedding"
        )

        self.assertEqual(
            self.count("news_event_embeddings"), 0
        )

        with patch.object(
            index_events, "embed_text",
            side_effect=self.checked([1.0, 0.0]),
        ) as model:
            self.call(index_events, "SUCCESS")
            self.call(index_events, "NO_WORK")
            self.assertEqual(model.call_count, 1)

        self.assertEqual(
            self.count("news_event_embeddings"), 1
        )

    def test_index_partial_recovery(self):
        self.make_group()
        self.make_group()
        self.rank()
        self.summarize()
        self.validate()

        with patch.object(
            index_events, "embed_text",
            side_effect=[[1.0, 0.0], TimeoutError()],
        ):
            result = self.call(index_events, "PARTIAL")

        self.assertTrue(result.committed)

        self.assertEqual(
            self.count("news_event_embeddings"), 1
        )

        with patch.object(
            index_events, "embed_text",
            side_effect=self.checked([1.0, 0.0]),
        ) as model:
            self.call(index_events, "SUCCESS")
            self.call(index_events, "NO_WORK")
            self.assertEqual(model.call_count, 1)

        self.assertEqual(
            self.count("news_event_embeddings"), 2
        )

    def test_search_no_writer_lock(self):
        self.make_group()
        self.rank()
        self.summarize()
        self.validate()

        with patch.object(
            index_events, "embed_text",
            return_value=[1.0, 0.0],
        ):
            self.call(index_events, "SUCCESS")

        before = self.conn.execute(
            "SELECT * FROM news_event_embeddings"
        ).fetchall()

        with patch.object(
            search_history, "embed_text",
            side_effect=self.checked([1.0, 0.0]),
        ):
            result = self.call(
                search_history, "SUCCESS",
                "--query", "Test query",
            )

        self.assertFalse(result.committed)

        self.assertEqual(
            self.conn.execute(
                "SELECT * FROM news_event_embeddings"
            ).fetchall(),
            before,
        )
