"""다중 날짜 파이프라인의 실행 순서와 오류 처리를 검증한다."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import run_pipeline as pipeline
from core.pipeline_result import RunStatus, StepResult, WorkCounts


class MultiDatePipelineTests(unittest.TestCase):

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

        self.groups = self.stack.enter_context(
            patch.object(pipeline, "has_groups", return_value=False)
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

    # 1. 수집·분류 완료 후 날짜 선정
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

    # 2. 수집·분류·벡터 저장은 각각 한 번만 실행
    def test_global_steps_once(self):
        self.run_pipeline()
        names = [step for step, _ in self.calls]

        for step in (
            "collect_arabic", "collect_english",
            "classify_arabic", "classify_english",
            "index_events",
        ):
            self.assertEqual(names.count(step), 1)

        self.assertEqual(names[-1], "index_events")
        self.assertNotIn("search_history", names)

    # 3. 선정된 모든 날짜를 순서대로 처리
    def test_daily_steps(self):
        self.run_pipeline()

        for day in self.selection["dates"]:
            self.assertEqual(
                [step for step, date in self.calls
                 if date == day and step != "discover_dates"],
                [
                    "group_articles",
                    "update_event_groups",
                    "rank_events",
                    "summarize_events",
                    "validate_events",
                    "retry_events",
                    "news_briefing",
                ],
            )

    # 4. 날짜별 결과가 서로 덮어써지지 않음
    def test_distinct_results(self):
        result = self.run_pipeline()
        steps = result.business_results["steps"]

        self.assertEqual(len(steps), 26)
        self.assertIn(f"rank_events:{self.past}", steps)
        self.assertIn(f"rank_events:{self.other}", steps)
        self.assertIn("rank_events", steps)
        self.assertEqual(result.counts["step"].total, 26)

    # 5. 기존 그룹이 있는 날짜는 최초 그룹화 생략
    def test_existing_groups(self):
        self.groups.side_effect = lambda day: day == self.past

        result = self.run_pipeline()
        steps = result.business_results["steps"]

        self.assertEqual(
            steps[f"group_articles:{self.past}"]["status"],
            "SKIPPED",
        )

        self.assertIn(
            ("update_event_groups", self.past),
            self.calls,
        )

        self.assertIn(
            ("group_articles", self.other),
            self.calls,
        )

    # 6. 날짜를 직접 지정하면 기존 실행 방식 유지
    def test_explicit_date(self):
        result = self.run_pipeline(automatic=False)

        self.discover.assert_not_called()
        self.assertEqual(len(result.business_results["steps"]), 12)

        self.assertFalse(
            any(day in (self.past, self.other)
                for _, day in self.calls)
        )

    # 7. 수집 단계의 심각한 오류 발생 시 날짜 조회 차단
    def test_collection_failure(self):
        self.failure = ("collect_arabic", None, "database")

        result = self.run_pipeline()

        self.discover.assert_not_called()
        self.assertEqual(result.status, RunStatus.FAILED)
        self.assertEqual(
            result.business_results["steps"]["index_events"]["status"],
            "BLOCKED",
        )

    # 8. 특정 날짜의 심각한 오류 발생 시 후속 단계 차단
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
            steps[f"group_articles:{self.other}"]["status"],
            "BLOCKED",
        )
        self.assertEqual(steps["index_events"]["status"], "BLOCKED")
        self.assertEqual(
            result.errors[0]["step"],
            f"rank_events:{self.past}",
        )

    # 9. 분리 가능한 모델 오류는 기존 정책에 따라 계속 처리
    def test_recoverable_model_failure(self):
        self.failure = ("rank_events", self.past, "model")

        result = self.run_pipeline()

        self.assertEqual(result.status, RunStatus.PARTIAL)
        self.assertIn(("rank_events", self.other), self.calls)
        self.assertIn(("index_events", None), self.calls)

    # 10. 날짜 선정 자체가 실패하면 후속 작업 중단
    def test_discovery_failure(self):
        self.discover.side_effect = RuntimeError("test")

        result = self.run_pipeline()

        self.assertEqual(result.status, RunStatus.FAILED)
        self.assertNotIn(("index_events", None), self.calls)
        self.assertFalse(
            any(step == "group_articles" for step, _ in self.calls)
        )

    # 11. 오늘만 선정된 경우 기존 단계 수 유지
    def test_today_only(self):
        self.selection["dates"] = [self.today]

        result = self.run_pipeline()

        self.assertEqual(result.status, RunStatus.SUCCESS)
        self.assertEqual(len(result.business_results["steps"]), 12)


if __name__ == "__main__":
    unittest.main()
