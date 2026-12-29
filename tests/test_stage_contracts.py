"""분석 단계의 부분 성공과 조회·색인·부모 오류 전달을 검증한다."""

import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys

from pathlib import Path
from unittest.mock import patch

from core import database
from core import pipeline_result as pr
from fixtures import IsolatedDBTest

import test_stage_recovery as recovery


class StageContractTests(IsolatedDBTest):

    DATE = recovery.StageRecoveryTests.DATE
    date = ("--date", DATE)

    call = recovery.StageRecoveryTests.call
    make_group = recovery.StageRecoveryTests.make_group

    def setUp(self):
        super().setUp()

        self.stack.enter_context(
            contextlib.redirect_stdout(io.StringIO())
        )
        self.stack.enter_context(
            contextlib.redirect_stderr(io.StringIO())
        )

    def events(self):
        self.make_group()
        self.make_group()
        self.models()

    def existing_analysis_events(self):
        self.events()

        # 기존 확정 결과 호환 분기를 검증하기 위한 임시 DB 준비
        with database.atomic(self.conn):
            self.conn.execute("""
                UPDATE news_event_refresh
                SET state = 'base'
            """)

    def models(self):
        from processing import rank_events, summarize_events, validate_events, retry_events
        self.bind(rank_events,summarize_events,validate_events,retry_events)
        self.rank,self.summary,self.validate,self.retry = rank_events,summarize_events,validate_events,retry_events
        for module, name, value in [
            (self.rank,'evaluate_event',(4,'reason')),
            (self.summary,'summarize_event','original'),
            (self.validate,'validate_event',(True,[])),
            (self.retry,'regenerate_summary','new'),
            (self.retry,'validate_event',(True,[])),
        ]:
            self.stack.enter_context(patch.object(module,name,return_value=value))


    def outputs(self):
        from search import news_briefing, search_history, index_events

        self.brief = news_briefing
        self.history = search_history
        self.index = index_events

        self.bind(self.brief, self.history, self.index)

        self.embed = self.stack.enter_context(
            patch("search.index_events.embed_text", return_value=[1.0])
        )
        self.query_embed = self.stack.enter_context(
            patch("search.search_history.embed_text", return_value=[1.0])
        )


    def verified_events(self):
        self.events()
        self.outputs()

        for mod in (self.rank, self.summary, self.validate):
            self.call(mod, "SUCCESS", *self.date)


    def parent(self):
        import run_pipeline as pipeline
        self.bind(pipeline)
        self.stack.enter_context(
            patch.object(pipeline, "LOG_DIR", self.root / "logs")
        )
        return pipeline


    def test_recover_events(self):
        self.events()
        for mod, model in [(self.rank,self.rank.evaluate_event),
                           (self.summary,self.summary.summarize_event),
                           (self.validate,self.validate.validate_event)]:
            model.side_effect = [TimeoutError(), model.return_value]
            r = self.call(mod,'PARTIAL',*self.date)
            self.assertEqual(r.counts['event'],pr.WorkCounts(2,1,1,0,0))
            model.side_effect = None
            self.call(mod,'SUCCESS',*self.date)
            self.call(mod,'NO_WORK',*self.date)
            self.assertEqual(model.call_count,3)


    def test_business_and_retry(self):
        self.existing_analysis_events()
        for mod in (self.rank,self.summary):
            self.call(mod,'SUCCESS',*self.date)
        self.validate.validate_event.return_value = (False,['quality'])
        self.assertEqual(self.call(self.validate,'SUCCESS',*self.date).business_results['rejected'],2)
        self.retry.validate_event.side_effect = TimeoutError
        self.call(self.retry,'FAILED',*self.date)
        self.retry.validate_event.side_effect = None
        self.retry.validate_event.return_value = (False,['quality'])
        r = self.call(self.retry,'SUCCESS',*self.date)
        self.assertEqual(r.business_results['unresolved'],2)
        self.conn.execute("""CREATE TRIGGER fail BEFORE UPDATE ON news_event_validation
                             BEGIN SELECT RAISE(ABORT,'test'); END""")
        self.retry.validate_event.return_value = (True,[])
        r = self.call(self.retry,'FAILED',*self.date)
        self.assertEqual(r.errors[0]['scope'],'database')
        self.assertEqual(self.conn.execute('SELECT summary_ko FROM news_event_summaries').fetchall(),[('original',)]*2)
        self.conn.execute('DROP TRIGGER fail')
        self.call(self.retry,'SUCCESS',*self.date)
        self.call(self.retry,'NO_WORK',*self.date)


    def test_briefing(self):
        self.events()
        self.outputs()

        with patch.object(
            self.brief,
            "load_briefing",
            side_effect=sqlite3.OperationalError("test"),
        ):
            self.call(self.brief, "FAILED", *self.date)

        for mod in (self.rank, self.summary, self.validate):
            self.call(mod, "SUCCESS", *self.date)

        self.call(self.brief, "NO_WORK", "--date", "2025-01-01")
        self.call(self.brief, "SUCCESS", *self.date)

        with patch.object(self.brief, "print_briefing", side_effect=OSError):
            self.call(self.brief, "FAILED", *self.date)


    def test_index_recovery(self):
        self.verified_events()

        self.embed.side_effect = [[1.0], TimeoutError()]

        result = self.call(self.index, "PARTIAL")
        self.assertEqual(
            result.counts["vector"], pr.WorkCounts(2, 1, 1, 0, 0)
        )
        self.assertTrue(result.committed)
        self.assertNotIn("query", result.counts)

        self.embed.side_effect = None

        result = self.call(self.index, "SUCCESS")
        self.assertEqual(
            result.counts["vector"], pr.WorkCounts(1, 1, 0, 0, 0)
        )

        result = self.call(self.index, "NO_WORK")
        self.assertEqual(result.counts["vector"].total, 0)

        self.assertEqual(self.embed.call_count, 3)
        self.query_embed.assert_not_called()

        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM news_event_embeddings"
            ).fetchone()[0], 2
        )


    def test_index_failure(self):
        self.verified_events()

        self.embed.side_effect = TimeoutError

        result = self.call(self.index, "FAILED")

        self.assertFalse(result.committed)
        self.assertEqual(result.counts["vector"].failed, 1)
        self.assertEqual(result.counts["vector"].unprocessed, 1)
        self.assertEqual(result.errors[0]["scope"], "embedding")


    def test_search_without_index(self):
        self.verified_events()
        before = self.db.read_bytes()

        result = self.call(
            self.history, "SUCCESS", "--query", "sample"
        )

        self.assertEqual(result.counts["query"].succeeded, 1)
        self.assertEqual(result.business_results["matches"], 0)
        self.assertFalse(result.committed)
        self.assertNotIn("vector", result.counts)

        self.embed.assert_not_called()
        self.query_embed.assert_not_called()
        self.assertEqual(before, self.db.read_bytes())


    def test_search_recovery(self):
        self.verified_events()
        self.call(self.index, "SUCCESS")

        before = self.db.read_bytes()
        self.embed.reset_mock()

        self.query_embed.side_effect = TimeoutError

        result = self.call(
            self.history, "FAILED", "--query", "sample"
        )

        self.assertEqual(result.counts["query"].failed, 1)
        self.assertFalse(result.committed)
        self.assertEqual(result.errors[0]["scope"], "search")

        self.query_embed.side_effect = None

        result = self.call(
            self.history, "SUCCESS", "--query", "sample",
            "--top-k", "1"
        )

        self.assertEqual(result.counts["query"].succeeded, 1)
        self.assertEqual(result.business_results["matches"], 1)
        self.assertFalse(result.committed)
        self.assertNotIn("vector", result.counts)
        self.assertNotIn("execution_lock", result.business_results)

        self.embed.assert_not_called()
        self.assertEqual(before, self.db.read_bytes())


    def test_search_does_not_index(self):
        self.verified_events()

        self.embed.side_effect = [[1.0], TimeoutError()]
        self.call(self.index, "PARTIAL")

        self.embed.reset_mock()
        before = self.db.read_bytes()

        result = self.call(
            self.history, "SUCCESS", "--query", "sample"
        )

        self.assertEqual(result.business_results["matches"], 1)
        self.assertFalse(result.committed)
        self.embed.assert_not_called()
        self.assertEqual(before, self.db.read_bytes())

        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM news_event_embeddings"
            ).fetchone()[0], 1
        )


    def test_parent_protocol(self):
        parent = self.parent()
        for case in ['absent','invalid','old','exit','timeout','wrong_step','bad_unit','missing_commit']:
            def child(args, *, env, cwd, **kwargs):
                self.assertEqual(cwd, parent.PROJECT_ROOT)
                self.assertEqual(args[0],sys.executable)
                path = Path(env['PIPELINE_RESULT_PATH'])
                run_id = env['PIPELINE_RUN_ID']
                if case == 'timeout':
                    raise subprocess.TimeoutExpired(args,1)
                if case == 'invalid':
                    path.write_text('{')
                elif case != 'absent':
                    r = pr.StepResult('old' if case=='old' else run_id,
                        'other' if case=='wrong_step' else 'collect_arabic',
                        pr.RunStatus.SUCCESS, committed=case!='missing_commit')
                    r.counts['bad' if case=='bad_unit' else 'article'] = pr.WorkCounts(1,1,0,0,0)
                    pr.write_result(path,r)
                return subprocess.CompletedProcess(args,1 if case=='exit' else 0)
            with patch.object(subprocess,'run',side_effect=child) as run:
                r = self.call(parent,'FAILED',*self.date)
                self.assertEqual(run.call_count,1)
                self.assertEqual(
                    r.counts['step'].unprocessed,
                    len(list(parent.plan(
                        self.DATE, parent.MIN_IMPORTANCE
                    ))) - 1,
                )


    def test_after_first_event_commit(self):
        self.existing_analysis_events()
        self.rank.prepare_db(self.conn)
        self.conn.execute("""CREATE TRIGGER stop_rank BEFORE INSERT ON news_event_importance
            WHEN EXISTS (SELECT 1 FROM news_event_importance)
            BEGIN SELECT RAISE(ABORT,'test'); END""")
        result = self.call(self.rank,'PARTIAL',*self.date)
        self.assertTrue(result.committed)
        self.assertEqual(result.counts['event'].succeeded,1)
        self.assertTrue(self.parent().must_stop(result))
        self.conn.execute("DROP TRIGGER stop_rank")
        r = self.call(self.rank,'SUCCESS',*self.date)
        self.assertEqual(r.counts['event'].total,1)


    def test_commit_unknown(self):
        self.events()
        with patch.object(pr.Progress,'commit',autospec=True) as commit:
            def uncertain(progress, db):
                progress.result.committed = None
                progress.scope = "database_commit"
                raise sqlite3.OperationalError("commit")
            commit.side_effect = uncertain
            result = self.call(self.rank,'FAILED',*self.date)
            self.assertIsNone(result.committed)
            self.assertIsNone(result.counts['event'].unprocessed)
            self.assertTrue(self.parent().must_stop(result))



    def test_error_control_matrix(self):
        parent = self.parent()

        cases = [
            ("collect_english", "rss_fetch_parse", "PARTIAL"),
            ("classify_arabic", "model", "PARTIAL"),
            ("news_briefing", "output", "PARTIAL"),
            ("rank_events", "database", "FAILED"),
            ("process_event_units", "grouping", "FAILED"),
            ("process_event_units", "model", "FAILED"),
        ]

        for broken, scope, expected in cases:
            with self.subTest(step=broken, scope=scope):

                def fake(step, command, units, run_id, folder):
                    if step == broken:
                        return pr.StepResult(
                            run_id,
                            step,
                            pr.RunStatus.FAILED,
                            errors=[{"scope": scope}],
                            committed=False,
                        )

                    return pr.StepResult(
                        run_id,
                        step,
                        pr.RunStatus.SUCCESS,
                        counts={
                            unit: pr.WorkCounts(1, 1, 0, 0, 0)
                            for unit in units
                        },
                        committed=True,
                    )

                with patch.object(
                    parent, "run_step", side_effect=fake
                ):
                    result = self.call(
                        parent, expected, *self.date
                    )

                steps = result.business_results["steps"]

                self.assertEqual(
                    len(steps),
                    len(list(parent.plan(
                        self.DATE, parent.MIN_IMPORTANCE
                    ))),
                )

                self.assertEqual(
                    steps["index_events"]["status"],
                    "BLOCKED" if expected == "FAILED"
                    else "SUCCESS",
                )

                self.assertEqual(
                    result.errors[0]["step"], broken
                )
