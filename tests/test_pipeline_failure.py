"""격리 DB와 모의 외부 호출만 사용한다. 프로젝트 루트에서 unittest discover -s tests."""
import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import pipeline_result as pr
from collectors import rss_collect as ar
from collectors import english_rss_collect as en
from processing import classify_arabic as ca, classify_english as ce

LANGS = [(ar, ca, 'articles', 'arabic_relevance'),
         (en, ce, 'english_articles', 'english_relevance')]


class Checks(unittest.TestCase):
    def setUp(self):
        self.stack = stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.db = self.root / 'test.db'
        self.file = self.root / 'step.json'
        stack.enter_context(patch.dict(os.environ, PIPELINE_RUN_ID='test',
                                     PIPELINE_RESULT_PATH=str(self.file)))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.net = stack.enter_context(patch('urllib.request.urlopen', side_effect=AssertionError))
        stack.enter_context(patch('socket.socket.connect', side_effect=AssertionError))
        connect = sqlite3.connect

        def isolated(path, *args, **kwargs):
            allowed = (
                str(self.db),
                self.db.as_uri() + "?mode=ro",
                self.db.as_uri() + "?mode=rw",
            )
            if str(path) not in allowed:
                raise AssertionError('unexpected database')
            db = connect(path, *args, **kwargs)
            stack.callback(db.close)
            return db
        stack.enter_context(patch('sqlite3.connect', isolated))
        self.conn = connect(self.db)
        stack.callback(self.conn.close)
        self.bind(ar, en, ca, ce)

    def bind(self, *modules):
        for module in modules:
            self.stack.enter_context(patch.object(module, 'DB_PATH', self.db))

    def call(self, module, status, *args):
        self.file.unlink(missing_ok=True)
        with patch.object(sys, 'argv', [module.__name__, *args]):
            code = module.main()
        result = pr.read_result(self.file, 'test', expected_exit_code=code)
        self.assertEqual(result.status.value, status, result)
        return result

    def test_classifiers(self):
        for _, mod, table, rel in LANGS:
            self.conn.execute(f'CREATE TABLE {table}(id INTEGER PRIMARY KEY, title, description)')
            self.conn.executemany(f'INSERT INTO {table} VALUES(?,?,?)',
                                  [(1,'a',''), (2,'b','')])
            self.conn.commit()
            with patch.object(mod, 'classify_article', side_effect=[False, TimeoutError()]):
                r = self.call(mod, 'PARTIAL')
                self.assertEqual(r.counts['article'], pr.WorkCounts(2,1,1,0,0))
            with patch.object(mod, 'classify_article', side_effect=ValueError):
                self.call(mod, 'FAILED')
            with patch.object(mod, 'classify_article', return_value=True) as mock:
                self.call(mod, 'SUCCESS')
                self.call(mod, 'NO_WORK')
                self.assertEqual(mock.call_count, 1)
            self.assertEqual(self.conn.execute(f'SELECT is_related FROM {rel} ORDER BY article_id').fetchall(), [(0,), (1,)])

    def test_classification_db_error(self):
        for mod in (ca, ce):
            r = self.call(mod, 'FAILED')
            self.assertEqual(r.errors[0]['scope'], 'database')
            self.assertFalse(r.counts)


    def feed(self, module, items, status):
        body = '<rss><channel>' + items + '</channel></rss>'
        self.net.side_effect = lambda *a, **kw: io.BytesIO(body.encode())
        return self.call(module, status)

    item = '<item><title>T</title><link>https://example.org/a</link></item>'

    def test_feed_classify(self):
        for mod, classify, table, rel in LANGS:
            self.feed(mod, '', 'NO_WORK')
            self.feed(mod, '<item/>', 'FAILED')
            for data in (b'<html/>', b'<rss>', b'<rss/>'):
                self.net.side_effect = lambda *a, **kw: io.BytesIO(data)
                self.call(mod, 'FAILED')
            self.net.side_effect = TimeoutError
            self.call(mod, 'FAILED')
            r = self.feed(mod, self.item + '<item/>', 'PARTIAL')
            self.assertEqual(r.business_results['invalid'], 1)
            self.assertEqual(self.feed(mod, self.item, 'SUCCESS').counts['article'].skipped, 1)
            with patch.object(classify, 'classify_article', return_value=False) as model:
                self.call(classify,'SUCCESS')
                self.call(classify,'NO_WORK')
                model.assert_called_once()

    def test_rss_rollback(self):
        for mod, _, table, _ in LANGS:
            self.feed(mod, self.item, 'SUCCESS')
            self.conn.execute(f"""CREATE TRIGGER stop_{table} BEFORE INSERT ON {table}
                WHEN new.title='stop' BEGIN SELECT RAISE(ABORT,'test'); END""")
            self.conn.commit()
            items = self.item.replace('/a<','/b<') + self.item.replace('>T<','>stop<')
            r = self.feed(mod, items, 'FAILED')
            self.assertIsNone(r.committed)
            self.assertEqual(self.conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0],1)

    def test_after_commit(self):
        for mod, _, table, _ in LANGS:
            connect = sqlite3.connect
            def deny_stats(*args, **kwargs):
                c = connect(*args, **kwargs)
                c.set_authorizer(lambda action, a,b,*rest: sqlite3.SQLITE_DENY
                                 if action == sqlite3.SQLITE_FUNCTION and b=='count'
                                 else sqlite3.SQLITE_OK)
                return c
            with patch('sqlite3.connect', side_effect=deny_stats):
                r = self.feed(mod,self.item,'PARTIAL')
                self.assertEqual(r.errors[0]['scope'],'database_statistics')
                self.assertTrue(r.committed)
            with patch('builtins.print',side_effect=OSError):
                r = self.feed(mod,self.item.replace('/a<','/b<'),'PARTIAL')
                self.assertTrue(r.committed)
            self.assertEqual(self.conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0],2)

    def test_protocol(self):
        result = pr.create_result('check')
        result.status = pr.RunStatus.SUCCESS
        result.counts['x'] = pr.WorkCounts(1,1,0,0,0)
        self.assertEqual(pr.publish_result(result),0)
        self.assertEqual(pr.read_result(self.file,'test','check',0),result)
        for kwargs in [dict(expected_step='other'), dict(expected_exit_code=False),
                       dict(expected_run_id='old'), dict(expected_exit_code=3)]:
            with self.assertRaises(ValueError):
                pr.read_result(self.file, **kwargs)
        for data in [dict(status='NO_WORK'),dict(counts={}),dict(exit_code=False),
                     dict(errors=[{}]), dict(status='SKIPPED'),dict(committed=1),
                     dict(counts={'x':{}}),dict(business_results={'n':float('nan')})]:
            self.file.write_text(json.dumps({**result.to_dict(), **data}))
            with self.assertRaises(ValueError):
                pr.read_result(self.file)
        self.file.write_text('{"status":"FAILED","status":"SUCCESS"}')
        with self.assertRaises(ValueError):
            pr.read_result(self.file)
        with patch.dict(os.environ,clear=True):
            self.assertTrue(pr.create_result('standalone').run_id)
            self.assertEqual(pr.publish_result(result),0)


    date = ('--date','2025-01-02')
    def sources(self, related=True):
        from search import news_by_date as dates
        from grouping import group_articles as group, update_event_groups as update
        self.bind(dates,group,update)
        self.group, self.update = group,update
        for mod, cls, *_ in LANGS:
            self.feed(mod,self.item.replace('</item>', '<pubDate>Thu, 02 Jan 2025 01:00:00 GMT</pubDate></item>').replace('/a<','/'+cls.__name__+'<'), 'SUCCESS')
            with patch.object(cls,'classify_article',return_value=related):
                self.call(cls,'SUCCESS')
        for mod in (group,update):
            self.stack.enter_context(patch.object(mod,'embed_text',return_value=[1.0]))
            self.stack.enter_context(patch.object(mod,'is_same_event',return_value=False))

    def test_initial_groups(self):
        self.sources()
        self.group.is_same_event.side_effect = TimeoutError
        r = self.call(self.group,'FAILED',*self.date)
        self.assertEqual(r.counts['pair'].failed,1)
        self.assertFalse(self.conn.execute("SELECT name FROM sqlite_master WHERE name='news_event_groups'").fetchall())
        self.group.is_same_event.side_effect = None
        self.call(self.group,'SUCCESS',*self.date)
        self.call(self.group,'SKIPPED',*self.date)
        self.call(self.update,'NO_WORK',*self.date)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM news_event_groups").fetchone()[0],2)

    def test_update_atomic(self):
        self.sources()
        self.conn.execute("UPDATE english_relevance SET is_related=0")
        self.conn.commit()
        self.call(self.group,'SUCCESS',*self.date)
        self.conn.executescript("""UPDATE english_relevance SET is_related=1;
          CREATE TABLE news_event_importance(group_id INTEGER);
          INSERT INTO news_event_importance SELECT id FROM news_event_groups;
          CREATE TRIGGER stop BEFORE INSERT ON news_event_members BEGIN SELECT RAISE(ABORT,'test'); END;""")
        self.update.is_same_event.side_effect = ValueError
        self.call(self.update,'FAILED',*self.date)
        self.update.is_same_event.side_effect = None
        self.update.is_same_event.return_value = True
        r = self.call(self.update,'FAILED',*self.date)
        self.assertEqual(r.errors[0]['scope'],'database')
        self.assertEqual(self.conn.execute('SELECT count(*) FROM news_event_importance').fetchone()[0],1)
        self.conn.execute('DROP TRIGGER stop')
        self.call(self.update,'SUCCESS',*self.date)
        self.call(self.update,'NO_WORK',*self.date)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM news_event_members').fetchone()[0],2)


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

    def events(self):
        self.sources()
        self.call(self.group,'SUCCESS',*self.date)
        self.models()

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
        self.events()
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

    # 1. 브리핑 성공 및 실패
    def test_briefing(self):
        self.events()
        self.outputs()

        self.call(self.brief, "FAILED", *self.date)

        for mod in (self.rank, self.summary, self.validate):
            self.call(mod, "SUCCESS", *self.date)

        self.call(self.brief, "NO_WORK", "--date", "2025-01-01")
        self.call(self.brief, "SUCCESS", *self.date)

        with patch.object(self.brief, "print_briefing", side_effect=OSError):
            self.call(self.brief, "FAILED", *self.date)

    # 2. 벡터 저장 부분 실패 및 재실행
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

    # 3. 벡터 저장 전체 실패
    def test_index_failure(self):
        self.verified_events()

        self.embed.side_effect = TimeoutError

        result = self.call(self.index, "FAILED")

        self.assertFalse(result.committed)
        self.assertEqual(result.counts["vector"].failed, 1)
        self.assertEqual(result.counts["vector"].unprocessed, 1)
        self.assertEqual(result.errors[0]["scope"], "embedding")

    # 4. 벡터 저장 전 검색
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

    # 5. 검색 실패 후 정상 검색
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

    # 6. 저장되지 않은 사건은 검색 중 자동 저장하지 않음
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


    def parent(self):
        import run_pipeline as pipeline
        self.bind(pipeline)
        self.stack.enter_context(
            patch.object(pipeline, "LOG_DIR", self.root / "logs")
        )
        return pipeline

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
                self.assertEqual(r.counts['step'].unprocessed,11)

    def test_control(self):
        parent = self.parent()
        def fake(step, cmd, units, run_id, folder):
            if step == broken:
                return pr.StepResult(run_id,step,pr.RunStatus.FAILED,
                    errors=[{'scope':scope}], committed=False)
            return pr.StepResult(run_id,step,pr.RunStatus.SUCCESS,
                                 {'unit':pr.WorkCounts(1,1,0,0,0)})
        for broken,scope,status in [
            ('collect_english','rss_fetch_parse','PARTIAL'),
            ('classify_arabic','model','PARTIAL'),
            ('news_briefing','output','PARTIAL'),
            ('rank_events','database','FAILED'),
            ('group_articles','pair_model','FAILED'),
            ('update_event_groups','grouping','FAILED')]:
            with patch.object(parent,'run_step',side_effect=fake):
                r = self.call(parent,status,*self.date)
                steps = r.business_results['steps']
                self.assertEqual(len(steps),12)
                self.assertEqual(steps['index_events']['status'],
                                 'BLOCKED' if status=='FAILED' else 'SUCCESS')
                self.assertEqual(r.errors[0]['step'],broken)


    def test_after_first_event_commit(self):
        self.events()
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

    def test_failed_comparison_blocks_update(self):
        self.sources()
        # 후보 쌍 하나는 성공해도 미판정 쌍이 남으면 그룹을 확정하지 않는다.
        self.conn.execute("""INSERT INTO articles(title, description, url, published_at, collected_at)
            SELECT title,description,url||'/extra',published_at,collected_at FROM articles""")
        self.conn.execute("INSERT INTO arabic_relevance SELECT max(id),1 FROM articles")
        self.conn.commit()
        self.group.is_same_event.side_effect = [True, TimeoutError(),False]
        result = self.call(self.group,'FAILED',*self.date)
        self.assertEqual(result.counts['pair'].succeeded,2)
        self.assertTrue(self.parent().must_stop(result))
        self.assertFalse(self.parent().has_groups(self.date[1]))
        self.group.is_same_event.side_effect = None
        self.call(self.group,'SUCCESS',*self.date)

    def test_atomic_result_write(self):
        result = pr.create_result('sample')
        result.status = pr.RunStatus.NO_WORK
        result.counts['event'] = pr.WorkCounts(0,0,0,0,0)
        pr.publish_result(result)
        before = self.file.read_bytes()
        with patch('os.replace',side_effect=OSError):
            with self.assertRaises(OSError):
                pr.publish_result(result)
        self.assertEqual(before,self.file.read_bytes())
        self.assertFalse(list(self.root.glob('*.tmp')))
        for state in (pr.RunStatus.SKIPPED,pr.RunStatus.SUCCESS,pr.RunStatus.NO_WORK):
            result.status = state
            result.counts['event'] = pr.WorkCounts()
            with self.assertRaises(ValueError):
                result.to_dict()

class ProcessTests(unittest.TestCase):
    def test_real_children_isolated(self):
        import shutil
        base = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            (root / "data" / "aljazeera_news.db").touch(exist_ok=False)
            for d in ('','core','collectors','processing','grouping','search'):
                for src in (base/d).glob('*.py'):
                    (root/d).mkdir(exist_ok=True)
                    shutil.copyfile(src,root/d/src.name)
            # 격리된 복사본에만 외부 I/O 차단기를 장착한다.
            with (root/'core'/'config.py').open('a',encoding='utf8') as f:
                f.write("\nimport isolated_io\n")
            (root/'isolated_io.py').write_text("""
import io, os, sys, json, urllib.request
from pathlib import Path
from unittest.mock import Mock
import requests
def guard(event, args):
    if event in ('socket.connect','socket.getaddrinfo'):
        raise RuntimeError('network blocked')
    if event == 'sqlite3.connect' and str(args[0]) not in {(Path(__file__).resolve().parent / "data" / "aljazeera_news.db").as_uri() + mode for mode in ("?mode=rw", "?mode=ro")}:
        raise RuntimeError('database outside sandbox')
sys.addaudithook(guard)
def urlopen(req, **kwargs):
    if req.data is None:
        item = f'<item><title>T</title><link>{req.full_url}</link><pubDate>Thu, 02 Jan 2025 01:00:00 GMT</pubDate></item>'
        if os.environ['SCENARIO']=='empty':
            item = ''
        return io.BytesIO(f'<rss><channel>{item}</channel></rss>'.encode())
    if os.environ['SCENARIO'] == 'fail' and 'rank_events' in sys.argv[0]:
        raise TimeoutError()
    payload = dict(is_related=True,is_same_event=True,importance=4,reason='ok',
                   valid=True,errors=[],summary_ko='ok')
    return io.BytesIO(json.dumps(dict(message=dict(content=json.dumps(payload)))).encode())
urllib.request.urlopen = urlopen
requests.post = Mock()
requests.post.return_value.json.return_value = {'embeddings':[[1.0]]}
""",encoding='utf8')
            def run(case, status):
                path = root/'report.json'
                path.unlink(missing_ok=True)
                result = subprocess.run([sys.executable,'-B',str(root/'run_pipeline.py'),
                                         '--date','2025-01-02'], cwd=tmp, capture_output=True,
                    env=dict(os.environ,SCENARIO=case,PIPELINE_RUN_ID='suite',
                             PIPELINE_RESULT_PATH=str(path),PYTHONUTF8='1',
                             PYTHONDONTWRITEBYTECODE='1',PYTHONPATH=''),
                    timeout=120)
                self.assertTrue(path.exists(),result.stderr)
                report = pr.read_result(path,'suite','pipeline',result.returncode)
                self.assertEqual(report.status.value,status,report.errors)
                return report.business_results['steps']
            first = run('empty','NO_WORK')
            self.assertEqual(first['group_articles']['status'],'NO_WORK')
            fail = run('fail','PARTIAL')
            self.assertEqual(fail['rank_events']['status'],'FAILED')
            good = run('ok','SUCCESS')
            self.assertEqual(good['group_articles']['status'],'SKIPPED')
            self.assertEqual(good['index_events']['counts']['vector']['succeeded'],1)
            repeat = run('ok','SUCCESS')
            for step in ['classify_english','classify_arabic','update_event_groups',
                         'rank_events','summarize_events','validate_events','retry_events']:
                self.assertEqual(repeat[step]['status'],'NO_WORK')
            self.assertEqual(repeat['index_events']['counts']['vector']['total'],0)
            empty = run('empty','SUCCESS')

            # 신규 기사 수집 없음
            for step in ('collect_arabic', 'collect_english'):
                self.assertEqual(empty[step]['status'], 'NO_WORK')

            # 신규 벡터 저장 없음
            self.assertEqual(empty['index_events']['status'], 'NO_WORK')
            self.assertEqual(
                empty['index_events']['counts']['vector']['total'], 0
            )

            # 기존 사건의 브리핑은 정상적으로 수행
            self.assertEqual(empty['news_briefing']['status'], 'SUCCESS')
            self.assertEqual(
                empty['news_briefing']['counts']['briefing']['succeeded'], 1
            )
            self.assertFalse(empty['news_briefing']['committed'])

            # 자동 파이프라인에서는 검색하지 않음
            self.assertNotIn('search_history', empty)

            # 브리핑 외에 SUCCESS를 반환한 단계가 없는지 확인
            self.assertEqual(
                {name for name, result in empty.items()
                 if result['status'] == 'SUCCESS'},
                {'news_briefing'}
            )


    def test_real_multi_date_isolated(self):
        import shutil
        base = Path(__file__).resolve().parents[1]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            (root / "data" / "aljazeera_news.db").touch(exist_ok=False)

            for folder in ("", "core", "collectors", "processing", "grouping", "search"):
                for src in (base / folder).glob("*.py"):
                    (root / folder).mkdir(exist_ok=True)
                    shutil.copyfile(src, root / folder / src.name)

            with (root / "core" / "config.py").open("a", encoding="utf8") as f:
                f.write("\\nimport isolated_io\\n".replace("\\n", "\n"))

            (root / "isolated_io.py").write_text(r"""
import io
import os
import sys
import json
import urllib.request
from pathlib import Path
from unittest.mock import Mock
import requests

root = Path(__file__).resolve().parent

def guard(event, args):
    if event in ("socket.connect", "socket.getaddrinfo"):
        raise RuntimeError("network blocked")
    if event == "sqlite3.connect":
        if str(args[0]) not in {(root / "data" / "aljazeera_news.db").as_uri() + mode for mode in ("?mode=rw", "?mode=ro")}:
            raise RuntimeError("database outside sandbox")

sys.addaudithook(guard)

def item(url, title, date):
    return (
        f"<item><title>{title}</title>"
        f"<link>https://example.org/{url}</link>"
        f"<description>{title}</description>"
        f"<pubDate>{date}</pubDate></item>"
    )

def urlopen(req, **kwargs):
    case = os.environ["SCENARIO"]

    if req.data is None:
        items = ""

        if req.full_url.endswith("all.xml"):
            if case == "initial":
                items = item(
                    "original", "Event A",
                    "Thu, 02 Jan 2025 01:00:00 GMT"
                )

            elif case in ("late_fail", "late_ok"):
                items = item(
                    "late", "Event A",
                    "Thu, 02 Jan 2025 02:00:00 GMT"
                )
                items += item(
                    "new", "Event B",
                    "Fri, 03 Jan 2025 01:00:00 GMT"
                )

        return io.BytesIO(
            f"<rss><channel>{items}</channel></rss>".encode()
        )

    if case == "late_fail" and "rank_events" in sys.argv[0]:
        raise TimeoutError("mock rank failure")

    payload = dict(
        is_related=True,
        is_same_event=True,
        importance=4,
        reason="ok",
        valid=True,
        errors=[],
        summary_ko="updated" if case != "initial" else "original",
    )

    return io.BytesIO(json.dumps(
        dict(message=dict(content=json.dumps(payload)))
    ).encode())

urllib.request.urlopen = urlopen

requests.post = Mock()
requests.post.return_value.json.return_value = {
    "embeddings": [[1.0]]
}
""", encoding="utf8")

            # 자동 날짜 선정 방식으로 실제 파이프라인 실행
            def run(case, expected_status, explicit=None):
                path = root / "report.json"
                path.unlink(missing_ok=True)

                command = [
                    sys.executable, "-B",
                    str(root / "run_pipeline.py")
                ]

                if explicit:
                    command.extend(["--date", explicit])

                env = dict(
                    os.environ,
                    SCENARIO=case,
                    PIPELINE_RUN_ID="multi-date-suite",
                    PIPELINE_RESULT_PATH=str(path),
                    PYTHONUTF8="1",
                    PYTHONDONTWRITEBYTECODE="1",
                    PYTHONPATH="",
                )
                env.pop("NEWS_COLLECT_LOCK", None)

                result = subprocess.run(
                    command,
                    cwd=root,
                    capture_output=True,
                    env=env,
                    timeout=120,
                )

                self.assertTrue(path.exists(), result.stderr)

                report = pr.read_result(
                    path, "multi-date-suite",
                    "pipeline", result.returncode
                )

                self.assertEqual(
                    report.status.value,
                    expected_status,
                    report.errors
                )

                return report.business_results

            def query(sql, args=()):
                conn = sqlite3.connect(root / "data" / "aljazeera_news.db")
                try:
                    return conn.execute(sql, args).fetchall()
                finally:
                    conn.close()

            past = "2025-01-02"
            other = "2025-01-03"

            # 1. 기존 과거 사건 분석 완료
            initial = run("initial", "SUCCESS", explicit=past)

            self.assertEqual(query(
                "SELECT summary_ko FROM news_event_summaries"
            ), [("original",)])

            self.assertEqual(query(
                "SELECT COUNT(*) FROM news_event_embeddings"
            ), [(1,)])

            # 2. 뒤늦은 기사 수집 및 재분석 실패
            failed = run("late_fail", "PARTIAL")

            selected = failed["date_selection"]["dates"]
            self.assertIn(past, selected)
            self.assertIn(other, selected)

            self.assertEqual(
                failed["steps"][f"group_articles:{past}"]["status"],
                "SKIPPED"
            )

            self.assertEqual(
                failed["steps"][f"rank_events:{past}"]["status"],
                "FAILED"
            )

            self.assertEqual(query(
                "SELECT summary_ko FROM news_event_summaries"
            ), [("original",)])

            self.assertEqual(query(
                "SELECT COUNT(*) FROM news_event_members"
            ), [(3,)])

            # 3. 실패했던 과거 사건 자동 재분석
            recovered = run("late_ok", "SUCCESS")

            self.assertIn(
                past, recovered["date_selection"]["analysis_dates"]
            )
            self.assertIn(
                other, recovered["date_selection"]["analysis_dates"]
            )

            self.assertEqual(query(
                "SELECT COUNT(*) FROM news_event_groups"
            ), [(2,)])

            self.assertEqual(query(
                "SELECT COUNT(*) FROM news_event_summaries"
                " WHERE summary_ko = ?", ("updated",)
            ), [(2,)])

            self.assertEqual(query(
                "SELECT COUNT(*) FROM news_event_validation"
                " WHERE is_valid = 1"
            ), [(2,)])

            self.assertEqual(query(
                "SELECT COUNT(*) FROM news_event_embeddings"
            ), [(2,)])

            # 4. 완료된 과거 사건은 다시 처리하지 않음
            repeat = run("empty", "NO_WORK")

            self.assertNotIn(
                past, repeat["date_selection"]["dates"]
            )
            self.assertNotIn(
                other, repeat["date_selection"]["dates"]
            )

            self.assertEqual(
                repeat["steps"]["index_events"]["counts"]
                ["vector"]["total"], 0
            )

            # 5. DB 무결성 및 중복 연결 확인
            self.assertEqual(query("PRAGMA integrity_check"), [("ok",)])
            self.assertEqual(query("PRAGMA foreign_key_check"), [])

            self.assertEqual(query("""
                SELECT g.target_date, m.article_url
                FROM news_event_members AS m
                JOIN news_event_groups AS g ON g.id = m.group_id
                GROUP BY g.target_date, m.article_url
                HAVING COUNT(*) > 1
            """), [])
