"""단계별 실행 순서와 실패가 후속 처리 및 전체 실행 결과에 미치는 영향을 검증한다."""
import io
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch

from fixtures import IsolatedDBTest
from core import database
from core import analysis_state as refresh
from core.pipeline_result import (
    create_result,
    StepResult,
    RunStatus,
    WorkCounts,
    Progress,
)
from processing.extract_events import source_hash
import run_pipeline as rp


class PipelineTests(IsolatedDBTest):

    TODAY = "2026-06-03"
    DATES = ["2026-06-01", "2026-06-02", TODAY]
    MINIMUM = 4

    def setUp(self):
        super().setUp()
        self.bind(rp)

    def execute(self, failure=None, scope=None,
                automatic=True, committed=False):

        summary = create_result("pipeline")
        calls = []

        def mock_run(step, command, units, run_id, folder):
            day = (
                command[command.index("--date") + 1]
                if "--date" in command else None
            )

            calls.append((step, day))

            if step == failure:
                return StepResult(
                    run_id, step, RunStatus.FAILED,
                    committed=committed,
                    errors=[{
                        "scope": scope,
                        "type": "RuntimeError",
                        "message": "Test failure",
                    }],
                )

            return StepResult(
                run_id, step, RunStatus.NO_WORK,
                committed=False,
                counts={
                    unit: WorkCounts(0, 0, 0, 0, 0)
                    for unit in units
                },
            )

        with (
            patch.object(
                rp, "discover_dates",
                return_value={
                    "dates": self.DATES,
                    "invalid_publication_dates": 0,
                },
            ) as discovery,
            patch.object(
                rp, "run_step", side_effect=mock_run
            ),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            rp._execute_plan(
                summary,
                self.TODAY,
                self.MINIMUM,
                automatic=automatic,
            )

        return summary, calls, discovery.call_count

    def test_global_steps_once(self):
        summary, calls, discovered = self.execute()
        names = [step for step, day in calls]

        for step in (
            "collect_arabic",
            "collect_english",
            "classify_arabic",
            "classify_english",
            "index_events",
        ):
            self.assertEqual(names.count(step), 1)

        self.assertEqual(discovered, 1)
        self.assertEqual(names[-1], "index_events")
        self.assertEqual(summary.status, RunStatus.NO_WORK)

    def test_daily_steps_in_order(self):
        summary, calls, _ = self.execute()

        expected = [
            "process_event_units",
            "rank_events",
            "summarize_events",
            "validate_events",
            "retry_events",
            "news_briefing",
        ]

        self.assertEqual(
            [(step, day) for step, day in calls if day],
            [
                (step, day)
                for day in self.DATES
                for step in expected
            ],
        )

    def test_distinct_date_results(self):
        summary, _, _ = self.execute()

        steps = summary.business_results["steps"]

        for day in self.DATES[:-1]:
            self.assertIn(
                f"process_event_units:{day}", steps
            )

        self.assertIn("process_event_units", steps)
        self.assertEqual(len(steps), 23)

    def test_explicit_date(self):
        summary, calls, discovered = self.execute(
            automatic=False
        )

        self.assertEqual(discovered, 0)
        self.assertEqual(len(calls), 11)

        self.assertEqual(
            {day for _, day in calls if day},
            {self.TODAY},
        )

    def test_classification_database_failure(self):
        summary, calls, discovered = self.execute(
            "classify_arabic", "database"
        )

        self.assertEqual(discovered, 0)
        self.assertEqual(summary.status, RunStatus.FAILED)

        self.assertEqual(
            summary.business_results["blocked_by"],
            "classify_arabic",
        )

        self.assertNotIn(
            "process_event_units",
            [step for step, _ in calls],
        )

        self.assertEqual(
            summary.business_results["steps"]
            ["process_event_units"]["status"],
            RunStatus.BLOCKED.value,
        )

    def test_event_processing_failure(self):
        for scope in ("database", "model"):
            with self.subTest(scope=scope):
                summary, calls, _ = self.execute(
                    "process_event_units", scope
                )

                self.assertEqual(
                    summary.status, RunStatus.FAILED
                )

                self.assertEqual(
                    summary.business_results["blocked_by"],
                    "process_event_units:" + self.DATES[0],
                )

                self.assertNotIn(
                    "index_events",
                    [step for step, _ in calls],
                )

                self.assertNotIn(
                    ("process_event_units", self.DATES[1]),
                    calls,
                )

    def test_recoverable_collection_failure(self):
        summary, calls, discovered = self.execute(
            "collect_arabic", "rss_fetch_parse"
        )

        self.assertEqual(discovered, 1)
        self.assertNotIn(
            "blocked_by", summary.business_results
        )
        self.assertEqual(calls[-1][0], "index_events")

    def test_recoverable_analysis_failure(self):
        summary, calls, _ = self.execute(
            "rank_events", "model"
        )

        self.assertNotIn(
            "blocked_by", summary.business_results
        )
        self.assertEqual(calls[-1][0], "index_events")

    def test_unknown_commit_blocks_pipeline(self):
        summary, calls, _ = self.execute(
            "rank_events", "model", committed=None
        )

        self.assertEqual(summary.status, RunStatus.FAILED)
        self.assertIn(
            "blocked_by", summary.business_results
        )
        self.assertNotIn(
            "index_events",
            [step for step, _ in calls],
        )

    def test_missing_error_information_stops(self):
        result = StepResult(
            "test", "rank_events",
            RunStatus.FAILED,
            committed=False,
        )

        self.assertTrue(rp.must_stop(result))


class AnalysisFailureTests(IsolatedDBTest):

    def make_event(self):
        article = self.add_article()

        return self.add_extracted_event(
            article, source_hash(article)
        )

    def make_group(self):
        return self.add_group(
            "2026-06-01",
            "Test event",
            [self.make_event()],
        )

    def append(self, gid):
        event_id = self.make_event()

        with database.atomic(self.conn):
            self.conn.execute("""
                INSERT INTO news_extracted_event_members
                    (group_id, extracted_event_id)
                VALUES (?, ?)
            """, (gid, event_id))

    def state(self, gid):
        return refresh._token(self.conn, gid)

    def claim(self, gid):
        progress = Progress("rank_events")
        counts = progress.start("event", 1)
        tokens = {gid: self.state(gid)}

        self.assertTrue(
            refresh.claim(
                self.conn, gid, tokens, progress, counts
            )
        )

        return progress, counts, tokens[gid]

    def test_claim_changes_attempt(self):
        gid = self.make_group()
        before = self.state(gid)

        progress, counts, token = self.claim(gid)

        self.assertEqual(token[1], before[1] + 1)
        self.assertEqual(token[2], "running")

    def test_stale_claim_rejected(self):
        gid = self.make_group()

        tokens = {gid: self.state(gid)}
        self.append(gid)

        progress = Progress("rank_events")
        counts = progress.start("event", 1)

        self.assertFalse(
            refresh.claim(
                self.conn, gid, tokens, progress, counts
            )
        )

        self.assertEqual(counts.failed, 1)
        self.assertEqual(counts.unprocessed, 0)
        self.assertEqual(self.state(gid)[2], "pending")

    def test_stale_result_rejected(self):
        gid = self.make_group()
        progress, counts, token = self.claim(gid)

        self.append(gid)

        with refresh.save(
            self.conn, gid, token, progress, counts
        ) as draft:
            self.assertIsNone(draft)

        self.assertEqual(counts.failed, 1)
        self.assertEqual(counts.unprocessed, 0)
        self.assertEqual(self.state(gid)[2], "pending")
        self.assertFalse(progress.result.committed)

    def test_save_failure_rolls_back(self):
        gid = self.make_group()
        progress, counts, token = self.claim(gid)

        with self.assertRaises(RuntimeError):
            with refresh.save(
                self.conn, gid, token, progress, counts
            ) as draft:
                self.assertTrue(draft)

                self.conn.execute("""
                    UPDATE news_event_refresh
                    SET importance=4
                    WHERE group_id=?
                """, (gid,))

                raise RuntimeError("Test failure")

        state = self.state(gid)

        self.assertEqual(state[2], "failed")
        self.assertIsNone(state[3])
        self.assertEqual(counts.failed, 1)
        self.assertFalse(progress.result.committed)

    def test_failed_analysis_can_retry(self):
        gid = self.make_group()
        progress, counts, token = self.claim(gid)

        with self.assertRaises(RuntimeError):
            with refresh.save(
                self.conn, gid, token, progress, counts
            ):
                raise RuntimeError("Test failure")

        self.assertEqual(self.state(gid)[2], "failed")

        progress, counts, token = self.claim(gid)

        with refresh.save(
            self.conn, gid, token, progress, counts
        ) as draft:
            self.assertTrue(draft)

            self.conn.execute("""
                UPDATE news_event_refresh
                SET importance=4, reason='Test reason'
                WHERE group_id=?
            """, (gid,))

        self.assertEqual(self.state(gid)[3], 4)
        self.assertEqual(counts.succeeded, 1)
        self.assertTrue(progress.result.committed)

    def test_old_failure_preserves_new_revision(self):
        gid = self.make_group()
        progress, counts, token = self.claim(gid)

        self.append(gid)
        before = self.state(gid)

        refresh._failure(self.conn, gid, token)

        self.assertEqual(self.state(gid), before)
        self.assertEqual(self.state(gid)[2], "pending")
