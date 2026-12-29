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



class CollectionRecoveryTests(unittest.TestCase):
    item = '<item><title>T</title><link>https://example.org/a</link></item>'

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
        stack.enter_context(patch.dict(
            os.environ, NEWS_DB_PATH=str(self.db)
        ))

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

    def feed(self, module, items, status):
        body = '<rss><channel>' + items + '</channel></rss>'
        self.net.side_effect = lambda *a, **kw: io.BytesIO(body.encode())
        return self.call(module, status)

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
