"""Windows 전용. 임시 프로젝트의 프로세스만 시작/종료한다."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from uuid import uuid4

from core.config import execution_lock_path


WORKER = r"""
import json, os, sys, time
from pathlib import Path

root = Path(__file__).resolve().parent
mode = os.environ['TEST_MODE']
def guard(event, args):
    if event in ('socket.connect','socket.getaddrinfo'):
        raise RuntimeError('network blocked')
    if event == 'sqlite3.connect' and str(args[0]) not in (
        str(config.DB_PATH), config.DB_PATH.as_uri() + '?mode=rw',
        config.DB_PATH.as_uri() + '?mode=ro'):
        raise RuntimeError('outside temporary database')
sys.addaudithook(guard)
import tempfile
tempfile.tempdir = str(root)

from core import config
config.DB_PATH = root / os.environ['TEST_DB']
import run_pipeline as pipeline
from core.pipeline_result import RunStatus

def wait(name):
    deadline = time.monotonic() + 25
    while not (root/name).exists():
        if time.monotonic() > deadline:
            raise TimeoutError(name)
        time.sleep(.02)

def hold():
    (root/('entered-' + str(os.getpid()))).touch()
    wait('release')

if len(sys.argv) > 1 and sys.argv[1] == 'child':
    from collectors import rss_collect
    def feed():
        hold()
        return b'<rss><channel></channel></rss>'
    rss_collect.download_rss = feed
    if mode == 'tamper':
        os.environ['PIPELINE_RUN_ID'] += '-changed'
    sys.argv = sys.argv[:1]
    raise SystemExit(rss_collect.main())

if mode in ('child','timeout','tamper','kill_error'):
    pipeline.plan = lambda *args: [('collect_arabic',['worker.py','child'],{'article'})]
    if mode in ('timeout','kill_error'):
        pipeline.STEP_TIMEOUTS['collect_arabic'] = 2
    if mode == 'kill_error':
        def fail(self):
            raise PermissionError('mock termination failure')
        pipeline.subprocess.Popen.kill = fail
elif mode == 'read':
    import mcp_server.server as server
    import search.search_history as history
    history.embed_text = lambda text: [1.]
    assert server.get_daily_briefing('2024-01-01') == []
    assert server.search_news_history('sample') == []
    from search.news_briefing import main
    sys.argv = ['briefing','--date','2024-01-01']
    raise SystemExit(main())
elif mode == 'history':
    from search.search_history import main
    sys.argv = ['history', '--query', 'sample']
    raise SystemExit(main())
elif mode == 'direct':
    import runpy
    sys.argv = [sys.argv[1]]
    runpy.run_module(sys.argv[0], run_name='__main__')
    raise SystemExit()
else:
    def stage(summary, *args):
        if mode == 'error':
            raise RuntimeError('stage error')
        if mode == 'hold':
            hold()
        summary.status = RunStatus.NO_WORK
        summary.counts['step'] = pipeline.WorkCounts(0,0,0,0,0)
    pipeline._execute_plan = stage
    if mode == 'hold':
        (root/('ready-' + str(os.getpid()))).touch()
        wait('start')
sys.argv.extend(["--date", "2025-01-02"])
raise SystemExit(pipeline.main())
"""


@unittest.skipUnless(os.name == "nt", "Windows 핸들 상속 검사")
class LockTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.other = self.root / "other"
        self.other.mkdir()
        base = Path(__file__).resolve().parents[1]
        for folder in ('', 'core', 'collectors', 'grouping', 'search', 'processing', 'mcp_server',
                       'legacy', 'legacy/processing', 'legacy/search', 'legacy/articles'):
            for src in (base / folder).glob('*.py'):
                (self.root / folder).mkdir(exist_ok=True)
                shutil.copyfile(src, self.root / folder / src.name)
        (self.root / "worker.py").write_text(WORKER, encoding="utf8")
        self.db = self.root / "test.db"
        self.lock = execution_lock_path(self.db)
        self.children = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        (self.root/"release").touch()
        (self.root/"start").touch()
        for p in self.children:
            if p.poll() is None:
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(timeout=10)

    def spawn(self, mode="quick", *args, db="test.db", cwd=None, **extra):
        if mode in ("child", "timeout", "tamper", "kill_error"):
            self.db.touch(exist_ok=False)
            self.initial_db = self.db.read_bytes()
        path = self.root / (uuid4().hex + ".json")
        env = dict(os.environ, PIPELINE_RESULT_PATH=str(path), PIPELINE_RUN_ID=uuid4().hex,
                   TEST_MODE=mode, TEST_DB=db, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
                   TMP=str(self.root), TEMP=str(self.root),
                   PYTHONPATH=os.pathsep.join(p for p in sys.path if "site-packages" in p))
        env.pop("NEWS_COLLECT_LOCK", None)
        env.update(extra)
        # 직접 시작한 인터프리터 PID를 종료 대상으로 사용한다 (venv 런처 제외).
        with path.with_suffix(".log").open("wb") as log:
            p = subprocess.Popen([sys._base_executable, "-B", str(self.root/"worker.py"), *args],
                                 cwd=cwd or self.root, env=env, stdout=log, stderr=log)
        self.children.append(p)
        p.result_path = path
        p.run_id = env["PIPELINE_RUN_ID"]
        return p

    def check(self, p, status):
        code = p.wait(timeout=35)
        log = p.result_path.with_suffix(".log").read_text(encoding="utf8", errors="replace")
        self.assertTrue(p.result_path.exists(), log)
        result = json.loads(p.result_path.read_text(encoding="utf8"))
        self.assertEqual(result["status"], status, log)
        self.assertEqual(code, 1 if status == "FAILED" else 0, log)
        if status == "SKIPPED":
            self.assertEqual(result["counts"], {})
            self.assertFalse(result["committed"])
            self.assertTrue(result["business_results"]["execution_lock"]["duplicate"])
        return result

    def read_execution_log(self, process):
        matches = []

        for path in (self.root / "logs").rglob("*.json"):
            data = json.loads(path.read_text(encoding="utf-8"))

            if data["run_id"] == process.run_id:
                matches.append((path, data))

        self.assertEqual(len(matches), 1)
        return matches[0]

    def until(self, condition):
        deadline = time.monotonic() + 15
        while not condition():
            if time.monotonic() > deadline:
                self.fail([p.read_text(errors="replace")[-600:] for p in self.root.glob("*.log")])
            time.sleep(.025)

    def entered(self):
        return list(self.root.glob("entered-*"))

    def hold(self):
        (self.root/"start").touch()
        p = self.spawn("hold")
        self.until(self.entered)
        return p

    def test_same_run_different_thread(self):
        from concurrent.futures import ThreadPoolExecutor
        from core.execution_lock import writer
        from core.pipeline_result import create_result, RunStatus
        first = create_result("first")
        def attempt():
            second = create_result("second")
            second.run_id = first.run_id
            with writer(self.db, second) as acquired:
                return acquired, second.status
        with writer(self.db, first) as acquired:
            self.assertTrue(acquired)
            with ThreadPoolExecutor(max_workers=1) as pool:
                self.assertEqual(pool.submit(attempt).result(), (False, RunStatus.SKIPPED))

    def test_race(self):
        processes = [self.spawn("hold") for _ in range(5)]
        self.until(lambda: len(list(self.root.glob("ready-*"))) == len(processes))
        (self.root/"start").touch()
        self.until(lambda: sum(p.poll() is not None for p in processes) == len(processes)-1)
        self.assertEqual(len(self.entered()), 1)
        winner, = [p for p in processes if p.poll() is None]
        for p in processes:
            if p is not winner:
                self.check(p, "SKIPPED")
        self.check(self.spawn(cwd=self.other), "SKIPPED")
        self.check(self.spawn(db="independent.db"), "NO_WORK")
        (self.root/"release").touch()
        info = self.check(winner, "NO_WORK")["business_results"]["execution_lock"]
        self.assertTrue(info["acquired"] and info["handle_closed"])
        self.check(self.spawn(), "NO_WORK")

    def test_recovery(self):
        self.lock.write_text("stale", encoding="utf8")
        self.check(self.spawn("error"), "FAILED")
        holder = self.hold()
        with self.assertRaises(OSError):
            self.lock.unlink()
        self.check(self.spawn(), "SKIPPED")
        holder.kill()
        holder.wait(timeout=10)
        self.check(self.spawn(), "NO_WORK")

    def test_lock_error(self):
        self.lock.mkdir()
        data = self.check(self.spawn(), "FAILED")
        self.assertEqual(data["errors"][0]["scope"], "lock_acquire")
        self.assertEqual(data["counts"], {})

    def test_standalone(self):
        self.hold()
        for module in ("collectors.rss_collect", "collectors.english_rss_collect", "processing.classify_arabic",
                       "processing.classify_english", "processing.rank_events",
                       "processing.summarize_events", "processing.validate_events",
                       "processing.retry_events", "grouping.group_articles", "grouping.update_event_groups",
                       "search.index_events", "legacy.processing.normalize_analysis", "legacy.processing.process_articles",
                       "legacy.processing.retry_english", "legacy.processing.summarize_english",
                       "legacy.processing.validate_english", "legacy.search.embed_articles", "legacy.search.embed_articles_v2"):
            with self.subTest(module=module):
                self.check(self.spawn("direct", module, cwd=self.other), "SKIPPED")
        self.assertFalse(self.db.exists())
        bad = self.spawn("direct", "collectors.rss_collect", NEWS_COLLECT_LOCK="[99999999, 1]")
        self.assertEqual(self.check(bad, "FAILED")["errors"][0]["scope"], "lock_acquire")
        self.check(self.spawn(), "SKIPPED")

    def test_read(self):
        db = sqlite3.connect(self.db)
        try:
            db.executescript("""
                CREATE TABLE news_event_groups(id, target_date, representative_title);
                CREATE TABLE news_event_members(group_id, language, article_url);
                CREATE TABLE news_event_importance(group_id, importance);
                CREATE TABLE news_event_summaries(group_id, summary_ko);
                CREATE TABLE news_event_validation(group_id, is_valid);
                CREATE TABLE news_event_embeddings(group_id, embedding);
            """)
        finally:
            db.close()
        self.hold()
        self.check(self.spawn("read"), "NO_WORK")
        before = self.db.read_bytes()
        result = self.check(self.spawn("history"), "SUCCESS")
        self.assertEqual(result["counts"]["query"]["succeeded"], 1)
        self.assertFalse(result["committed"])
        self.assertNotIn("execution_lock", result["business_results"])
        self.assertEqual(before, self.db.read_bytes())
        self.check(self.spawn(), "SKIPPED")

    def test_inheritance(self):
        p = self.spawn("child")
        self.until(self.entered)
        self.check(self.spawn(), "SKIPPED")
        (self.root/"release").touch()
        step = self.check(p, "NO_WORK")["business_results"]["steps"]["collect_arabic"]
        self.assertTrue(step["business_results"]["execution_lock"]["inherited"])
        self.assertGreater(self.db.stat().st_size, 0)
        self.check(self.spawn(), "NO_WORK")

    def test_wrong_run(self):
        result = self.check(self.spawn("tamper"), "FAILED")
        self.assertFalse(self.entered())
        self.assertEqual(self.db.read_bytes(), self.initial_db)
        self.assertTrue(result["errors"])

    def test_orphan(self):
        p = self.spawn("child")
        self.until(self.entered)
        p.kill()
        p.wait(timeout=10)
        self.check(self.spawn(), "SKIPPED")
        self.check(self.spawn("direct", "search.index_events"), "SKIPPED")
        (self.root/"release").touch()
        self.until(lambda: self.db.stat().st_size > 0)
        self.until(lambda: list(self.root.glob("tmp*/*.json")))
        self.check(self.spawn(), "NO_WORK")

    def test_timeout(self):
        parent = self.spawn("timeout")
        self.until(self.entered)
        result = self.check(parent, "FAILED")
        self.assertEqual(result["errors"][0]["type"], "TimeoutExpired")
        self.assertEqual(self.db.read_bytes(), self.initial_db)
        self.check(self.spawn(), "NO_WORK")

    def test_termination_error(self):
        p = self.spawn("kill_error")
        self.until(self.entered)
        time.sleep(2.3)
        self.check(self.spawn(), "SKIPPED")
        (self.root/"release").touch()
        result = self.check(p, "FAILED")
        self.assertEqual(result["errors"][0]["type"], "PermissionError")
        self.check(self.spawn(), "NO_WORK")


    def test_execution_log_after_kill(self):
        parent = self.spawn("child")
        self.until(self.entered)

        path, data = self.read_execution_log(parent)

        self.assertEqual(data["state"], "RUNNING")
        self.assertEqual(
            data["active_step"]["step"], "collect_arabic"
        )
        self.assertIsNone(data["result"])

        before = path.read_bytes()

        # 실제 부모 프로세스를 강제로 종료한다.
        parent.kill()
        parent.wait(timeout=10)

        self.assertEqual(path.read_bytes(), before)

        # 자식 프로세스가 잠금을 유지하는 동안 중복 실행한다.
        duplicate = self.spawn()
        self.check(duplicate, "SKIPPED")

        duplicate_path, duplicate_data = (
            self.read_execution_log(duplicate)
        )

        self.assertNotEqual(path, duplicate_path)
        self.assertEqual(duplicate_data["state"], "FINISHED")
        self.assertEqual(
            duplicate_data["result"]["status"], "SKIPPED"
        )

        # 기존 자식 프로세스의 작업을 정상 종료시킨다.
        (self.root / "release").touch()
        self.until(lambda: self.db.stat().st_size > 0)
        self.until(lambda: list(self.root.glob("tmp*/*.json")))

        # 잠금이 해제된 뒤 새로운 실행을 확인한다.
        recovered = self.spawn()
        self.check(recovered, "NO_WORK")

        recovered_path, recovered_data = (
            self.read_execution_log(recovered)
        )

        self.assertNotEqual(path, recovered_path)
        self.assertEqual(recovered_data["state"], "FINISHED")
        self.assertEqual(
            recovered_data["result"]["status"], "NO_WORK"
        )

        # 새 실행 이후에도 강제 종료된 실행의 로그는 유지된다.
        self.assertEqual(path.read_bytes(), before)

    def test_execution_log_after_timeout(self):
        parent = self.spawn("timeout")
        self.until(self.entered)

        result = self.check(parent, "FAILED")
        _, data = self.read_execution_log(parent)

        self.assertEqual(data["state"], "FINISHED")
        self.assertIsNone(data["active_step"])
        self.assertEqual(data["result"], result)

        step = data["steps"]["collect_arabic"]["result"]

        self.assertEqual(step["status"], "FAILED")
        self.assertEqual(
            step["errors"][0]["type"], "TimeoutExpired"
        )

        self.assertEqual(self.db.read_bytes(), self.initial_db)

