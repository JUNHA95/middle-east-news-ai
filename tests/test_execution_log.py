"""실행 로그의 기록 정확성과 파이프라인 연결을 검증한다."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from contextlib import contextmanager
from unittest.mock import patch

from core import execution_log
import run_pipeline as pipeline
from core.execution_log import ExecutionLog, write_log
from core.pipeline_result import RunStatus, StepResult, WorkCounts


class LogTests(unittest.TestCase):

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def create(self):
        return ExecutionLog(
            "test", "2025-01-02", 4, True,
            log_dir=self.root
        )

    def read(self, log):
        return json.loads(log.path.read_text(encoding="utf-8"))

    # 1. 실행 시작 기록

    def test_initial_record(self):
        log = self.create()
        data = self.read(log)

        self.assertEqual(data["state"], "RUNNING")
        self.assertEqual(data["run_id"], "test")
        self.assertEqual(data["target_date"], "2025-01-02")
        self.assertEqual(data["min_importance"], 4)
        self.assertTrue(data["automatic"])
        self.assertEqual(data["steps"], {})
        self.assertIsNone(data["result"])
        self.assertIsNone(data["active_step"])
        self.assertIsNone(data["finished_at"])

    # 2. 개별 단계 기록

    def test_step_record(self):
        log = self.create()
        started = log.start_step("collect_arabic")

        self.assertEqual(
            self.read(log)["active_step"]["step"],
            "collect_arabic"
        )

        result = StepResult(
            "test", "collect_arabic", RunStatus.SUCCESS,
            counts={"article": WorkCounts(3, 3, 0, 0, 0)},
            committed=True
        )

        log.finish_step("collect_arabic", result, started)

        data = self.read(log)
        step = data["steps"]["collect_arabic"]

        self.assertEqual(step["result"], result.to_dict())
        self.assertIsNone(data["active_step"])
        self.assertGreaterEqual(step["elapsed_seconds"], 0)

    # 3. 전체 실행 상태 기록

    def test_final_statuses(self):
        for status in (
            RunStatus.SUCCESS,
            RunStatus.NO_WORK,
            RunStatus.PARTIAL,
            RunStatus.FAILED,
            RunStatus.SKIPPED,
        ):
            with self.subTest(status=status):
                log = self.create()

                errors = (
                    [{"scope": "test", "message": "mock error"}]
                    if status in (RunStatus.PARTIAL, RunStatus.FAILED)
                    else []
                )

                counts = (
                    {"step": WorkCounts(1, 1, 0, 0, 0)}
                    if status in (RunStatus.SUCCESS, RunStatus.PARTIAL)
                    else {"step": WorkCounts(0, 0, 0, 0, 0)}
                )

                result = StepResult(
                    "test", "pipeline", status,
                    counts=counts,
                    errors=errors,
                    committed=status in (
                        RunStatus.SUCCESS, RunStatus.PARTIAL
                    )
                )

                log.finish(result)
                data = self.read(log)

                self.assertEqual(data["state"], "FINISHED")
                self.assertEqual(data["result"], result.to_dict())
                self.assertIsNotNone(data["finished_at"])

    # 4. 차단된 단계 기록

    def test_blocked_step(self):
        log = self.create()
        started = log.start_step("rank_events")

        result = StepResult(
            "test", "rank_events", RunStatus.BLOCKED,
            business_results={"blocked_by": "process_event_units"}
        )

        log.finish_step("rank_events", result, started)

        self.assertEqual(
            self.read(log)["steps"]["rank_events"]["result"],
            result.to_dict()
        )

    # 5. 다중 날짜 단계 구분

    def test_multiple_dates(self):
        log = self.create()

        for key in ("rank_events", "rank_events:2025-01-01"):
            started = log.start_step(key)

            result = StepResult(
                "test", "rank_events", RunStatus.NO_WORK,
                counts={"event": WorkCounts(0, 0, 0, 0, 0)},
                committed=False
            )

            log.finish_step(key, result, started)

        self.assertEqual(
            set(self.read(log)["steps"]),
            {"rank_events", "rank_events:2025-01-01"}
        )

    # 6. 반복 실행 시 기존 로그 보존

    def test_unique_logs(self):
        first = self.create()
        before = first.path.read_bytes()

        second = self.create()

        self.assertNotEqual(first.path, second.path)
        self.assertEqual(first.path.read_bytes(), before)
        self.assertEqual(
            len(list(self.root.rglob("*.json"))), 2
        )

    # 7. 시간 정보 및 한국 시간 확인

    def test_timestamps(self):
        log = self.create()

        log.finish(StepResult(
            "test", "pipeline", RunStatus.NO_WORK,
            counts={"step": WorkCounts(0, 0, 0, 0, 0)},
            committed=False
        ))

        data = self.read(log)

        started = datetime.fromisoformat(data["started_at"])
        finished = datetime.fromisoformat(data["finished_at"])

        self.assertEqual(started.utcoffset(), timedelta(hours=9))
        self.assertEqual(finished.utcoffset(), timedelta(hours=9))
        self.assertGreaterEqual(finished, started)
        self.assertGreaterEqual(data["elapsed_seconds"], 0)
        self.assertEqual(
            log.path.parent.name, started.date().isoformat()
        )

    # 8. 잘못된 단계 기록 방지

    def test_invalid_step(self):
        log = self.create()
        started = log.start_step("rank_events")

        with self.assertRaises(RuntimeError):
            log.start_step("summarize_events")

        for run_id, step in (
            ("wrong", "rank_events"),
            ("test", "summarize_events"),
        ):
            result = StepResult(run_id, step, RunStatus.FAILED)

            with self.assertRaises(ValueError):
                log.finish_step("rank_events", result, started)

        result = StepResult(
            "test", "rank_events", RunStatus.NO_WORK,
            counts={"event": WorkCounts(0, 0, 0, 0, 0)},
            committed=False
        )

        log.finish_step("rank_events", result, started)

        with self.assertRaises(ValueError):
            log.start_step("rank_events")

    # 9. JSON 저장 및 임시 파일 정리

    def test_json_write(self):
        path = self.root / "sample.json"

        write_log(path, {"message": "한국어 기록"})
        self.assertEqual(
            json.loads(path.read_text(encoding="utf-8")),
            {"message": "한국어 기록"}
        )

        write_log(path, {"message": "갱신 완료"})
        self.assertEqual(
            json.loads(path.read_text(encoding="utf-8")),
            {"message": "갱신 완료"}
        )

        self.assertEqual(list(self.root.rglob("*.tmp")), [])

    # 10. 파이프라인 연결 및 잠금 해제 결과 기록

    def test_pipeline_connection(self):
        @contextmanager
        def fake_writer(db_path, result, **kwargs):
            info = result.business_results["execution_lock"] = {
                "acquired": True,
                "handle_closed": None
            }

            try:
                yield True
            finally:
                info["handle_closed"] = True

        def fake_step(step, command, units, run_id, folder):
            return StepResult(
                run_id, step, RunStatus.SUCCESS,
                counts={"article": WorkCounts(1, 1, 0, 0, 0)},
                committed=True
            )

        with (
            patch.object(pipeline, "LOG_DIR", self.root),
            patch.object(pipeline, "DB_PATH", self.root / "test.db"),
            patch.object(pipeline.database, "require_file", return_value=self.root / "test.db"),
            patch.object(pipeline, "writer", fake_writer),
            patch.object(pipeline, "plan", return_value=[
                ("collect_arabic", [], {"article"})
            ]),
            patch.object(pipeline, "run_step", side_effect=fake_step)
        ):
            result = pipeline.execute_plan("2025-01-02", 4)

        files = list(self.root.rglob("*.json"))
        self.assertEqual(len(files), 1)

        data = json.loads(files[0].read_text(encoding="utf-8"))

        self.assertEqual(result.status, RunStatus.SUCCESS)
        self.assertEqual(data["state"], "FINISHED")
        self.assertEqual(data["result"], result.to_dict())

        self.assertEqual(
            data["steps"]["collect_arabic"]["result"],
            result.business_results["steps"]["collect_arabic"]
        )

        self.assertTrue(
            data["result"]["business_results"]
            ["execution_lock"]["handle_closed"]
        )

        self.assertFalse((self.root / "test.db").exists())



class LogFailureTests(unittest.TestCase):

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "test.db").touch()
        self.calls = []

    def read(self):
        files = list(self.root.rglob("*.json"))
        self.assertEqual(len(files), 1)
        return json.loads(files[0].read_text(encoding="utf-8"))

    @contextmanager
    def fake_writer(self, db_path, result, **kwargs):
        result.business_results["execution_lock"] = {
            "acquired": True,
            "handle_closed": None
        }
        try:
            yield True
        finally:
            result.business_results["execution_lock"]["handle_closed"] = True

    def fake_step(self, step, command, units, run_id, folder):
        self.calls.append(step)
        return StepResult(
            run_id, step, RunStatus.SUCCESS,
            counts={"article": WorkCounts(1, 1, 0, 0, 0)},
            committed=True
        )

    def execute(self, writer=None):
        with (
            patch.object(pipeline, "LOG_DIR", self.root),
            patch.object(pipeline, "DB_PATH", self.root / "test.db"),
            patch.object(pipeline, "writer", writer or self.fake_writer),
            patch.object(pipeline, "plan", return_value=[
                ("collect_arabic", [], {"article"}),
                ("collect_english", [], {"article"})
            ]),
            patch.object(pipeline, "run_step", side_effect=self.fake_step)
        ):
            return pipeline.execute_plan("2025-01-02", 4)

    def assert_log_failure(self, result):
        self.assertEqual(result.status, RunStatus.FAILED)
        self.assertEqual(result.exit_code, 1)
        self.assertTrue(any(
            error["scope"] == "execution_log"
            for error in result.errors
        ))

    # 1. 최초 로그 생성 실패

    def test_initial_write_failure(self):
        with patch.object(
            execution_log, "write_log",
            side_effect=OSError("mock initial failure")
        ):
            result = self.execute()

        self.assert_log_failure(result)
        self.assertEqual(self.calls, [])
        self.assertEqual(list(self.root.rglob("*.json")), [])
        self.assertNotIn("execution_lock", result.business_results)

    # 2. 단계 시작 기록 실패

    def test_step_start_failure(self):
        original = execution_log.write_log

        def fail(path, data):
            if data["state"] == "RUNNING" and data["active_step"]:
                raise OSError("mock step start failure")
            original(path, data)

        with patch.object(execution_log, "write_log", side_effect=fail):
            result = self.execute()

        self.assert_log_failure(result)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.read()["result"]["status"], "FAILED")

    # 3. 단계 종료 기록 실패

    def test_step_finish_failure(self):
        original = execution_log.write_log

        def fail(path, data):
            if data["state"] == "RUNNING" and data["steps"]:
                raise OSError("mock step finish failure")
            original(path, data)

        with patch.object(execution_log, "write_log", side_effect=fail):
            result = self.execute()

        self.assert_log_failure(result)
        self.assertEqual(self.calls, ["collect_arabic"])

        data = self.read()

        self.assertEqual(data["result"]["status"], "FAILED")
        self.assertTrue(
            data["result"]["business_results"]["steps"]
            ["collect_arabic"]["committed"]
        )

        self.assertNotIn("collect_english", data["steps"])

    # 4. 최종 로그 저장 실패

    def test_final_write_failure(self):
        original = execution_log.write_log

        def fail(path, data):
            if data["state"] == "FINISHED":
                raise OSError("mock final failure")
            original(path, data)

        with patch.object(execution_log, "write_log", side_effect=fail):
            result = self.execute()

        self.assert_log_failure(result)

        self.assertEqual(
            self.calls, ["collect_arabic", "collect_english"]
        )

        data = self.read()

        self.assertEqual(data["state"], "RUNNING")
        self.assertIsNone(data["result"])
        self.assertEqual(len(data["steps"]), 2)

    # 5. JSON 교체 실패 시 기존 파일 보존

    def test_atomic_replace_failure(self):
        path = self.root / "sample.json"

        write_log(path, {"state": "before"})
        before = path.read_bytes()

        with patch.object(
            execution_log.os, "replace",
            side_effect=OSError("mock replace failure")
        ):
            with self.assertRaises(OSError):
                write_log(path, {"state": "after"})

        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(self.root.rglob("*.tmp")), [])

    # 6. 중복 실행

    def test_duplicate_execution(self):
        @contextmanager
        def duplicate(db_path, result, **kwargs):
            result.status = RunStatus.SKIPPED
            result.committed = False
            result.business_results["execution_lock"] = {
                "acquired": False,
                "duplicate": True
            }
            yield False

        result = self.execute(writer=duplicate)

        self.assertEqual(result.status, RunStatus.SKIPPED)
        self.assertEqual(self.calls, [])

        data = self.read()

        self.assertEqual(data["state"], "FINISHED")
        self.assertEqual(data["result"], result.to_dict())

    # 7. 잠금 획득 실패

    def test_lock_acquire_failure(self):
        @contextmanager
        def failed_lock(db_path, result, **kwargs):
            result.status = RunStatus.FAILED
            result.committed = False
            result.errors.append({
                "scope": "lock_acquire",
                "type": "OSError",
                "message": "mock lock failure"
            })
            yield False

        result = self.execute(writer=failed_lock)

        self.assertEqual(result.status, RunStatus.FAILED)
        self.assertEqual(self.calls, [])

        data = self.read()

        self.assertEqual(data["state"], "FINISHED")
        self.assertEqual(data["result"], result.to_dict())
        self.assertEqual(
            data["result"]["errors"][0]["scope"], "lock_acquire"
        )

    # 8. 잠금 해제 실패

    def test_lock_release_failure(self):
        @contextmanager
        def failed_release(db_path, result, **kwargs):
            result.business_results["execution_lock"] = {
                "acquired": True,
                "handle_closed": None
            }

            try:
                yield True
            finally:
                result.status = RunStatus.FAILED
                result.errors.append({
                    "scope": "lock_release",
                    "type": "OSError",
                    "message": "mock release failure"
                })
                result.business_results[
                    "execution_lock"
                ]["handle_closed"] = False

        result = self.execute(writer=failed_release)

        self.assertEqual(result.status, RunStatus.FAILED)
        self.assertEqual(len(self.calls), 2)

        data = self.read()

        self.assertEqual(data["state"], "FINISHED")
        self.assertEqual(data["result"], result.to_dict())
        self.assertEqual(
            data["result"]["errors"][0]["scope"], "lock_release"
        )
        self.assertFalse(
            data["result"]["business_results"]
            ["execution_lock"]["handle_closed"]
        )


if __name__ == "__main__":
    unittest.main()
