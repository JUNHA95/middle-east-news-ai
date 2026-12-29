"""임시 환경에서 DB 초기화와 누락 처리, 실험 코드의 운영 DB 접근 차단을 검증한다."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from archive import experiment_db
from collectors import english_rss_collect, rss_collect
from core import config, database, init_db, pipeline_result
import run_pipeline


class AccessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.path = self.root / "sample #1.db"

    def test_existing(self):
        init_db.initialize(self.path)
        with database.session(self.path) as db:
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone(), (1,))
        with database.session(self.path, read_only=True) as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("CREATE TABLE probe(n)")

    def test_missing(self):
        for ro in (True, False):
            with self.assertRaisesRegex(sqlite3.OperationalError, "sample"):
                database.open_db(self.path, read_only=ro)
            self.assertFalse(self.path.exists())

    def test_wrong_path(self):
        for target in (self.root, self.path / "missing.db"):
            with self.assertRaises(sqlite3.OperationalError):
                database.open_db(target)
        self.assertFalse(self.path.exists())

    def test_disappeared_after_check(self):
        with patch.object(database, "require_file", return_value=self.path):
            for ro in (True, False):
                with self.assertRaises(sqlite3.OperationalError):
                    database.open_db(self.path, read_only=ro)
                self.assertFalse(self.path.exists())

    def test_initial_schema(self):
        init_db.initialize(self.path)
        with database.session(self.path, read_only=True) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
            names = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
            self.assertTrue({"articles", "english_articles", "arabic_relevance",
                "english_relevance", "news_event_groups", "news_extracted_event_members",
                "extracted_news_events", "event_boundary_decisions",
                "news_event_importance", "news_event_summaries", "news_event_validation",
                "news_event_embeddings", "news_event_refresh",
                "news_event_refresh_on_extracted_member"} <= names, names)

    def test_init_failure(self):
        with patch.object(init_db, "prepare_event_units", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                init_db.initialize(self.path)
        self.assertFalse(self.path.exists())

    def test_protect_existing(self):
        self.path.write_bytes(b"preserve")
        with self.assertRaises(FileExistsError):
            init_db.initialize(self.path)
        self.assertEqual(self.path.read_bytes(), b"preserve")

    def test_experiment(self):
        target = self.root / experiment_db.ANALYSIS
        init_db.initialize(target)
        with patch.object(experiment_db, "DATA", self.root), patch.object(config, "DB_PATH", target):
            with self.assertRaises(PermissionError):
                experiment_db.connect()
            with self.assertRaises(PermissionError):
                experiment_db.experiment_path("../" + target.name)
            (self.root / "news.db").touch()
            with patch.object(Path, "samefile", return_value=True), self.assertRaises(PermissionError):
                experiment_db.connect("news.db", read_only=False)

    def test_experiment_read_only(self):
        with patch.object(experiment_db, "DATA", self.root), patch.object(config, "DB_PATH", self.path):
            with self.assertRaises(sqlite3.OperationalError):
                experiment_db.connect()
            init_db.initialize(self.root / experiment_db.ANALYSIS)
            with closing(experiment_db.connect()) as db:
                self.assertEqual(db.execute("pragma query_only").fetchone(), (1,))

    def test_pipeline_missing(self):
        logs = self.root / "logs"
        with patch.object(run_pipeline, "DB_PATH", self.path), patch.object(
                run_pipeline, "LOG_DIR", logs), patch.object(run_pipeline, "run_step") as step:
            result = run_pipeline.execute_plan("2025-01-01", 4, automatic=True)
            step.assert_not_called()
        pipeline_result.validate_result(result)
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.status.value, "FAILED")
        data = json.loads(next(logs.rglob("*.json")).read_text(encoding="utf8"))
        self.assertIn(str(self.path), data["result"]["errors"][0]["message"])
        self.assertFalse(self.path.exists())

    def test_collectors_missing(self):
        for mod, fetch in ((rss_collect, "download_rss"), (english_rss_collect, "fetch_articles")):
            with patch.object(mod, "DB_PATH", self.path), patch.object(mod, fetch) as remote:
                result = pipeline_result.create_result("collect")
                mod._collect(result)
                remote.assert_not_called()
                self.assertEqual(result.status.value, "FAILED")
                self.assertEqual(result.errors[0]["scope"], "database_preflight")
                self.assertFalse(self.path.exists())

    def test_init_command(self):
        import runpy
        from warnings import catch_warnings, simplefilter
        with patch.object(config, "DB_PATH", self.path), catch_warnings():
            simplefilter("ignore", RuntimeWarning)
            runpy.run_module("core.init_db", run_name="__main__")
            before = self.path.read_bytes()
            self.assertTrue(before)
            with self.assertRaises(SystemExit) as failure:
                runpy.run_module("core.init_db", run_name="__main__")
            self.assertIn("already exists", str(failure.exception))
            self.assertEqual(before, self.path.read_bytes())

    def test_concurrent_creation(self):
        migrate = init_db.prepare_event_units

        def other_creator(db):
            migrate(db)
            self.path.write_bytes(b"other installation")

        with patch.object(init_db, "prepare_event_units", side_effect=other_creator):
            with self.assertRaises(FileExistsError):
                init_db.initialize(self.path)
        self.assertEqual(self.path.read_bytes(), b"other installation")
