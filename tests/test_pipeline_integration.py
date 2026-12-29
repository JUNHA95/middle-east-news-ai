"""임시 프로젝트에서 실제 Python 자식 프로세스 연결을 검증한다."""

import contextlib
import io
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from fixtures import IsolatedDBTest

import run_pipeline as pipeline
from search import pending_dates
from core.pipeline_result import RunStatus


# 자식 프로세스의 실제 네트워크 및 테스트 DB 이외의 접근을 차단한다.
CHILD = r"""
import importlib
import io
import json
import os
import sys
import urllib.request
from pathlib import Path

root = Path.cwd().resolve()
sys.path.insert(0, str(root))

db = Path(os.environ["NEWS_DB_PATH"]).resolve()

allowed = {
    str(db),
    db.as_uri() + "?mode=rw",
    db.as_uri() + "?mode=ro",
}


def guard(event, args):
    if event in ("socket.connect", "socket.getaddrinfo"):
        raise AssertionError("외부 네트워크 차단")

    if event == "sqlite3.connect":
        if str(args[0]) not in allowed:
            raise AssertionError("테스트 DB 이외 접근 차단")


sys.addaudithook(guard)

name = sys.argv[1]
sys.argv = sys.argv[1:]

scenario = os.environ["NEWS_TEST_SCENARIO"]


def feed(*args, **kwargs):
    rows = []

    if scenario in ("initial", "rank_fail", "repeat"):
        if name == "collectors.rss_collect":
            rows.append(("first", "Mon, 01 Jun 2026 03:00:00 GMT"))

    if scenario in ("late", "late_rank_fail", "group_fail"):
        if name == "collectors.english_rss_collect":
            rows.append(("second", "Mon, 01 Jun 2026 04:00:00 GMT"))
            rows.append(("third", "Tue, 02 Jun 2026 04:00:00 GMT"))

    items = "".join(
        f"<item><title>{title}</title>"
        f"<description>Evidence {title}</description>"
        f"<link>https://example.invalid/{title}</link>"
        f"<pubDate>{published}</pubDate></item>"
        for title, published in rows
    )

    return io.BytesIO(
        f"<rss><channel>{items}</channel></rss>".encode()
    )


urllib.request.urlopen = feed

from core import config

if config.DB_PATH.resolve() != db:
    raise AssertionError("테스트 DB 경로 불일치")


def fail(*args, **kwargs):
    raise TimeoutError("모의 모델 실패")


module = importlib.import_module(name)

if name in (
    "processing.classify_arabic",
    "processing.classify_english",
):
    module.classify_article = lambda *args, **kwargs: True

elif name == "processing.process_event_units":
    from processing import run_event_boundary_pipeline as boundary

    boundary.extract = lambda article: [
        (
            article["title"],
            [],
            [article["title"]],
        )
    ]

    module.embed_text = lambda text: [1.0, 0.0]

    module.embed_texts = lambda texts: [
        [1.0, 0.0] for text in texts
    ]

    def judge(reference, candidates):
        if candidates and scenario == "group_fail":
            raise TimeoutError("모의 그룹 판단 실패")

        return [True for item in candidates]

    module.judge_batch = judge

elif name == "processing.rank_events":
    if scenario in ("rank_fail", "late_rank_fail"):
        module.evaluate_event = fail
    else:
        module.evaluate_event = lambda *args, **kwargs: (
            5, "test"
        )

elif name == "processing.summarize_events":
    module.summarize_event = lambda *args, **kwargs: (
        "original"
        if scenario in ("initial", "repeat")
        else "updated"
    )

elif name == "processing.validate_events":
    module.validate_event = lambda *args, **kwargs: (
        True, []
    )

elif name == "processing.retry_events":
    module.regenerate_summary = lambda *args, **kwargs: "updated"
    module.validate_event = lambda *args, **kwargs: (True, [])

elif name == "search.index_events":
    module.embed_text = lambda text: [1.0, 0.0]

raise SystemExit(module.main())
"""


class PipelineIntegrationTests(IsolatedDBTest):

    PAST = "2026-06-01"
    OTHER = "2026-06-02"
    TODAY = "2026-06-03"

    def setUp(self):
        super().setUp()

        base = Path(__file__).resolve().parents[1]

        for folder in (
            "", "core", "collectors",
            "processing", "grouping", "search",
        ):
            destination = self.root / folder
            destination.mkdir(exist_ok=True)

            for original in (base / folder).glob("*.py"):
                shutil.copyfile(
                    original, destination / original.name
                )

        self.bind(pipeline, pending_dates)

        self.stack.enter_context(
            patch.object(pipeline, "PROJECT_ROOT", self.root)
        )

        self.stack.enter_context(
            patch.object(
                pipeline, "LOG_DIR", self.root / "logs"
            )
        )

        self.stack.enter_context(
            contextlib.redirect_stdout(io.StringIO())
        )

        self.stack.enter_context(
            contextlib.redirect_stderr(io.StringIO())
        )

        self.real_run = subprocess.run

    def execute(self, scenario, *, automatic=False):
        executed = []

        def child(command, *, cwd, env, **kwargs):
            self.assertEqual(Path(cwd), self.root)
            self.assertEqual(command[0], sys.executable)
            self.assertEqual(command[1], "-m")

            self.assertEqual(
                Path(env["NEWS_DB_PATH"]).resolve(),
                self.db.resolve(),
            )

            self.assertIn("PIPELINE_RUN_ID", env)
            self.assertIn("PIPELINE_RESULT_PATH", env)

            executed.append(command[2])

            child_env = dict(
                env,
                NEWS_TEST_SCENARIO=scenario,
                PYTHONPATH="",
                PYTHONDONTWRITEBYTECODE="1",
            )

            return self.real_run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-X",
                    "utf8",
                    "-c",
                    CHILD,
                    *command[2:],
                ],
                cwd=cwd,
                env=child_env,
                **kwargs,
            )

        with patch.object(
            subprocess, "run", side_effect=child
        ):
            result = pipeline.execute_plan(
                self.TODAY if automatic else self.PAST,
                pipeline.MIN_IMPORTANCE,
                automatic=automatic,
            )

        return result, executed

    def rows(self, sql, parameters=()):
        return self.conn.execute(sql, parameters).fetchall()

    def count(self, table):
        return self.rows(
            f"SELECT COUNT(*) FROM {table}"
        )[0][0]

    def test_actual_children_and_recovery(self):
        empty, _ = self.execute("empty")
        self.assertEqual(
            empty.status, RunStatus.NO_WORK, empty.errors
        )

        failed, _ = self.execute("rank_fail")
        self.assertEqual(
            failed.status, RunStatus.PARTIAL, failed.errors
        )

        self.assertEqual(
            failed.business_results["steps"]
            ["rank_events"]["status"],
            "FAILED",
        )

        recovered, executed = self.execute("initial")

        self.assertEqual(
            recovered.status, RunStatus.SUCCESS,
            recovered.errors,
        )

        self.assertEqual(
            executed,
            [
                command[1]
                for _, command, _ in pipeline.plan(
                    self.PAST, pipeline.MIN_IMPORTANCE
                )
            ],
        )

        self.assertEqual(
            self.count("news_event_embeddings"), 1
        )

        repeated, _ = self.execute("repeat")
        steps = repeated.business_results["steps"]

        for name in (
            "classify_arabic",
            "classify_english",
            "process_event_units",
            "rank_events",
            "summarize_events",
            "validate_events",
            "retry_events",
        ):
            self.assertEqual(
                steps[name]["status"], "NO_WORK", name
            )

        self.assertEqual(
            steps["index_events"]["counts"]["vector"]["total"],
            0,
        )

        empty_again, _ = self.execute("empty")
        steps = empty_again.business_results["steps"]

        self.assertEqual(
            {
                key for key, value in steps.items()
                if value["status"] == "SUCCESS"
            },
            {"news_briefing"},
        )

        self.assertFalse(steps["news_briefing"]["committed"])

        self.assertEqual(
            steps["news_briefing"]["counts"]
            ["briefing"]["succeeded"],
            1,
        )

        self.assertNotIn("search_history", steps)

    def test_group_failure_blocks_analysis(self):
        initial, _ = self.execute("initial")

        self.assertEqual(
            initial.status, RunStatus.SUCCESS, initial.errors
        )

        before = self.rows("""
            SELECT group_id, extracted_event_id
            FROM news_extracted_event_members
            ORDER BY extracted_event_id
        """)

        original = self.rows("""
            SELECT group_id, summary_ko
            FROM news_event_summaries
            ORDER BY group_id
        """)

        failed, executed = self.execute(
            "group_fail", automatic=True
        )

        self.assertEqual(
            failed.status, RunStatus.FAILED, failed.errors
        )

        self.assertEqual(
            failed.business_results["blocked_by"],
            f"process_event_units:{self.PAST}",
        )

        self.assertNotIn("processing.rank_events", executed)
        self.assertNotIn("search.index_events", executed)

        self.assertEqual(
            self.rows("""
                SELECT group_id, extracted_event_id
                FROM news_extracted_event_members
                ORDER BY extracted_event_id
            """),
            before,
        )

        self.assertEqual(
            self.rows("""
                SELECT group_id, summary_ko
                FROM news_event_summaries
                ORDER BY group_id
            """),
            original,
        )

        recovered, _ = self.execute(
            "late", automatic=True
        )

        self.assertEqual(
            recovered.status, RunStatus.SUCCESS,
            recovered.errors,
        )

        self.assertEqual(
            self.count("news_extracted_event_members"), 3
        )

    def test_actual_multi_date_reanalysis(self):
        initial, _ = self.execute("initial")

        self.assertEqual(
            initial.status, RunStatus.SUCCESS, initial.errors
        )

        self.assertEqual(
            self.rows(
                "SELECT summary_ko FROM news_event_summaries"
            ),
            [("original",)],
        )

        failed, _ = self.execute(
            "late_rank_fail", automatic=True
        )

        self.assertEqual(
            failed.status, RunStatus.PARTIAL, failed.errors
        )

        selected = failed.business_results["date_selection"]

        self.assertIn(self.PAST, selected["dates"])
        self.assertIn(self.OTHER, selected["dates"])

        self.assertEqual(
            self.rows(
                "SELECT summary_ko FROM news_event_summaries"
            ),
            [("original",)],
        )

        self.assertEqual(
            self.count("news_extracted_event_members"), 3
        )

        recovered, _ = self.execute(
            "late", automatic=True
        )

        self.assertEqual(
            recovered.status, RunStatus.SUCCESS,
            recovered.errors,
        )

        selected = recovered.business_results["date_selection"]

        self.assertIn(self.PAST, selected["analysis_dates"])
        self.assertIn(self.OTHER, selected["analysis_dates"])

        self.assertEqual(self.count("news_event_groups"), 2)

        self.assertEqual(
            self.rows("""
                SELECT COUNT(*)
                FROM news_event_summaries
                WHERE summary_ko = ?
            """, ("updated",)),
            [(2,)],
        )

        self.assertEqual(
            self.rows("""
                SELECT COUNT(*)
                FROM news_event_validation
                WHERE is_valid = 1
            """),
            [(2,)],
        )

        self.assertEqual(
            self.count("news_event_embeddings"), 2
        )

        repeated, _ = self.execute(
            "empty", automatic=True
        )

        self.assertEqual(
            repeated.status, RunStatus.NO_WORK,
            repeated.errors,
        )

        selected = repeated.business_results["date_selection"]

        self.assertNotIn(self.PAST, selected["dates"])
        self.assertNotIn(self.OTHER, selected["dates"])

        self.assertEqual(
            self.rows("PRAGMA integrity_check"), [("ok",)]
        )

        self.assertEqual(
            self.rows("PRAGMA foreign_key_check"), []
        )

        self.assertEqual(
            self.rows("""
                SELECT extracted_event_id
                FROM news_extracted_event_members
                GROUP BY extracted_event_id
                HAVING COUNT(*) > 1
            """),
            [],
        )
