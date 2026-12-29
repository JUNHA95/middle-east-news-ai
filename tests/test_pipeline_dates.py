"""다중 날짜 파이프라인의 실행 순서와 오류 처리를 검증한다."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import run_pipeline as pipeline
from core.pipeline_result import RunStatus, StepResult, WorkCounts



class PipelineDateContractTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)

        root = Path(
            self.stack.enter_context(tempfile.TemporaryDirectory())
        )

        (root / "test.db").touch()
        self.stack.enter_context(
            patch.object(pipeline, "DB_PATH", root / "test.db")
        )

        self.stack.enter_context(
            patch.object(pipeline, "LOG_DIR", root / "logs")
        )

        self.stack.enter_context(
            contextlib.redirect_stdout(io.StringIO())
        )
        self.stack.enter_context(
            contextlib.redirect_stderr(io.StringIO())
        )

        # 실제 DB 접근, 외부 통신 및 하위 프로세스 실행 차단
        self.stack.enter_context(
            patch("sqlite3.connect", side_effect=AssertionError)
        )
        self.stack.enter_context(
            patch("socket.socket.connect", side_effect=AssertionError)
        )
        self.stack.enter_context(
            patch("subprocess.run", side_effect=AssertionError)
        )

        self.today = "2025-01-05"
        self.past = "2025-01-02"
        self.other = "2025-01-03"
        self.calls = []
        self.failure = None

        self.selection = {
            "dates": [self.past, self.other, self.today],
            "article_dates": [self.past],
            "analysis_dates": [self.other],
            "invalid_publication_dates": 0,
        }

        self.discover = self.stack.enter_context(
            patch.object(
                pipeline, "discover_dates",
                side_effect=self.select_dates
            )
        )


        self.stack.enter_context(
            patch.object(pipeline, "run_step", side_effect=self.fake_step)
        )

    def select_dates(self, target_date, minimum):
        self.calls.append(("discover_dates", target_date))
        return self.selection

    def fake_step(self, step, command, units, run_id, folder):
        day = (
            command[command.index("--date") + 1]
            if "--date" in command else None
        )

        self.calls.append((step, day))

        if self.failure and self.failure[:2] == (step, day):
            return StepResult(
                run_id, step, RunStatus.FAILED,
                errors=[{"scope": self.failure[2]}],
                committed=False,
            )

        return StepResult(
            run_id, step, RunStatus.SUCCESS,
            counts={
                unit: WorkCounts(1, 1, 0, 0, 0)
                for unit in units
            },
            committed=True,
        )

    def run_pipeline(self, automatic=True):
        return pipeline.execute_plan(
            self.today, 4, automatic=automatic
        )

    def test_missing_database_guidance(self):
        """DB 미초기화 상태에서 안내 메시지를 반환하고 실행을 중단한다."""
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "missing" / "test.db"

            with (
                patch.object(pipeline, "DB_PATH", target),
                patch.object(pipeline, "writer") as writer,
            ):
                result = self.run_pipeline()

            self.assertEqual(result.status, RunStatus.FAILED)
            self.assertFalse(result.committed)
            self.assertTrue(any(
                error["scope"] == "database"
                and "python -m core.init_db" in error["message"]
                for error in result.errors
            ))

            writer.assert_not_called()
            self.discover.assert_not_called()
            self.assertEqual(self.calls, [])

    def test_missing_database_is_not_created(self):
        """존재하지 않는 DB나 상위 폴더를 자동 생성하지 않는다."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)

            for parent in (root, root / "missing"):
                with self.subTest(parent=parent):
                    target = parent / "test.db"
                    existed = parent.exists()

                    with patch.object(pipeline, "DB_PATH", target):
                        result = self.run_pipeline()

                    self.assertEqual(result.status, RunStatus.FAILED)
                    self.assertFalse(target.exists())
                    self.assertEqual(parent.exists(), existed)
                    self.assertFalse(result.committed)
                    self.assertTrue(any(
                        error["scope"] == "database"
                        and "python -m core.init_db" in error["message"]
                        for error in result.errors
                    ))

                    lock = target.with_name(
                        target.name + ".run.lock"
                    )

                    if existed:
                        info = result.business_results["execution_lock"]
                        self.assertTrue(info["acquired"])
                        self.assertTrue(info["handle_closed"])
                        self.assertTrue(lock.is_file())
                    else:
                        self.assertNotIn(
                            "execution_lock",
                            result.business_results
                        )
                        self.assertFalse(lock.exists())

                    self.discover.assert_not_called()
                    self.assertEqual(self.calls, [])

    def test_discovery_order(self):
        result = self.run_pipeline()

        self.assertEqual(result.status, RunStatus.SUCCESS)
        self.assertEqual(
            [step for step, _ in self.calls[:5]],
            [
                "collect_arabic",
                "collect_english",
                "classify_arabic",
                "classify_english",
                "discover_dates",
            ],
        )

    def test_distinct_results(self):
        result = self.run_pipeline()
        steps = result.business_results["steps"]

        self.assertEqual(len(steps), 5 + 6 * len(self.selection["dates"]))
        self.assertIn(f"rank_events:{self.past}", steps)
        self.assertIn(f"rank_events:{self.other}", steps)
        self.assertIn("rank_events", steps)
        self.assertEqual(result.counts["step"].total, 5 + 6 * len(self.selection["dates"]))

    def test_collection_failure(self):
        self.failure = ("collect_arabic", None, "database")

        result = self.run_pipeline()

        self.discover.assert_not_called()
        self.assertEqual(result.status, RunStatus.FAILED)
        self.assertEqual(
            result.business_results["steps"]["index_events"]["status"],
            "BLOCKED",
        )

    def test_daily_failure(self):
        self.failure = ("rank_events", self.past, "database")

        result = self.run_pipeline()
        steps = result.business_results["steps"]

        self.assertEqual(result.status, RunStatus.FAILED)
        self.assertEqual(
            steps[f"summarize_events:{self.past}"]["status"],
            "BLOCKED",
        )
        self.assertEqual(
            steps[f"process_event_units:{self.other}"]["status"],
            "BLOCKED",
        )
        self.assertEqual(steps["index_events"]["status"], "BLOCKED")
        self.assertEqual(
            result.errors[0]["step"],
            f"rank_events:{self.past}",
        )

    def test_recoverable_model_failure(self):
        self.failure = ("rank_events", self.past, "model")

        result = self.run_pipeline()

        self.assertEqual(result.status, RunStatus.PARTIAL)
        self.assertIn(("rank_events", self.other), self.calls)
        self.assertIn(("index_events", None), self.calls)

    def test_discovery_failure(self):
        self.discover.side_effect = RuntimeError("test")

        result = self.run_pipeline()

        self.assertEqual(result.status, RunStatus.FAILED)
        self.assertNotIn(("index_events", None), self.calls)
        self.assertFalse(
            any(step == "process_event_units" for step, _ in self.calls)
        )

    def test_today_only(self):
        self.selection["dates"] = [self.today]

        result = self.run_pipeline()

        self.assertEqual(result.status, RunStatus.SUCCESS)
        self.assertEqual(len(result.business_results["steps"]), 11)


    def test_search_is_not_an_automatic_stage(self):
        result = self.run_pipeline()

        self.assertEqual(result.status, RunStatus.SUCCESS)
        names = [name for name, _ in self.calls]

        self.assertNotIn("search_history", names)

        self.assertEqual(
            names.count("discover_dates"), 1
        )
        self.assertEqual(
            names.count("index_events"), 1
        )
        self.assertEqual(names[-1], "index_events")
