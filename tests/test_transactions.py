"""Isolated transaction and lock checks. Run with unittest discover -s tests."""
import sqlite3
import unittest
from unittest.mock import patch

from core import database
import test_pipeline_failure as fixtures
from legacy.processing import retry_english, summarize_english, validate_english


class Fault:
    """Delegate to a real isolated SQLite connection except at a specified boundary."""
    def __init__(self, db, *, commit=None, rollback=False):
        self.db = db
        self.failure = commit
        self.fail_rollback = rollback

    def __getattr__(self, key):
        return getattr(self.db, key)

    def commit(self):
        if self.failure == "before":
            raise sqlite3.OperationalError("commit before")
        self.db.commit()
        if self.failure == "after":
            raise sqlite3.OperationalError("commit after")

    def rollback(self):
        if self.fail_rollback:
            raise sqlite3.OperationalError("rollback lost")
        self.db.rollback()


class Transactions(unittest.TestCase):
    bind = fixtures.Checks.bind
    call = fixtures.Checks.call
    date = fixtures.Checks.date
    feed = fixtures.Checks.feed
    item = fixtures.Checks.item
    sources = fixtures.Checks.sources
    models = fixtures.Checks.models
    outputs = fixtures.Checks.outputs

    def setUp(self):
        fixtures.Checks.setUp(self)
        self.conn.execute("PRAGMA busy_timeout=0")
        self.conn.execute("CREATE TABLE probe(n INTEGER PRIMARY KEY)")

    def probe(self):
        # An independent connection must immediately acquire and release the writer lock.
        self.conn.execute("BEGIN IMMEDIATE")
        self.conn.execute("INSERT INTO probe DEFAULT VALUES")
        self.conn.commit()

    def rows(self, table="probe"):
        return self.conn.execute(f"SELECT * FROM {table}").fetchall()

    def closed(self, db):
        with self.assertRaises(sqlite3.ProgrammingError):
            db.execute("SELECT 1")

    def test_boundaries(self):
        with database.session(self.db) as db:
            with database.atomic(db):
                db.execute("INSERT INTO probe VALUES (0)")
            for failed in range(3):
                with self.subTest(failed=failed), self.assertRaises(sqlite3.IntegrityError):
                    with database.atomic(db):
                        for index in range(3):
                            db.execute("INSERT INTO probe VALUES (?)", (0 if index == failed else index+1,))
                self.assertFalse(db.in_transaction)
                self.assertEqual(self.rows(), [(0,)])
            with database.atomic(db):
                db.execute("INSERT INTO probe VALUES (1)")
                with self.assertRaises(sqlite3.ProgrammingError):
                    with database.atomic(db):
                        self.fail()
                self.assertTrue(db.in_transaction)
            self.assertEqual(self.rows(),[(0,), (1,)])
        self.closed(db)

    def test_setup_does_not_commit_caller(self):
        with database.session(self.db) as db:
            db.execute("BEGIN")
            db.execute("INSERT INTO probe VALUES (1)")
            fixtures.ce.prepare_db(db)
            fixtures.en.prepare_db(db)
            fixtures.ar.prepare_db(db)
            self.assertTrue(db.in_transaction)
            db.rollback()
        self.assertEqual(self.rows(),[])

    def test_read_only_and_cleanup(self):
        with self.assertRaises(sqlite3.OperationalError):
            with database.session(self.db,read_only=True) as reader:
                reader.execute("INSERT INTO probe DEFAULT VALUES")
        self.closed(reader)
        with self.assertRaises(RuntimeError):
            with database.session(self.db) as writer:
                writer.execute("INSERT INTO probe DEFAULT VALUES")
                raise RuntimeError()
        self.closed(writer)
        self.assertFalse(self.rows())
        self.probe()

    def test_foreign_key(self):
        self.feed(fixtures.en,self.item,'SUCCESS')
        with database.session(self.db) as db:
            fixtures.ce.prepare_db(db)
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone(), (1,))
            with self.assertRaises(sqlite3.IntegrityError):
                with database.atomic(db):
                    db.execute("INSERT INTO english_relevance VALUES(-1,1,'x')")
            self.assertFalse(self.rows('english_relevance'))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(),[])

    def test_unknown_commit(self):
        self.feed(fixtures.ar,self.item,'SUCCESS')
        for failure, persisted in [('before',0),('after',1)]:
            with self.subTest(failure=failure):
                raw = database.open_db(self.db)
                with patch.object(database,'open_db',return_value=Fault(raw,commit=failure)), \
                     patch.object(fixtures.ca,'classify_article',return_value=True):
                    r = self.call(fixtures.ca,'FAILED')
                self.assertIsNone(r.committed)
                self.assertEqual(r.counts['article'].succeeded,0)
                self.assertIsNone(r.counts['article'].unprocessed)
                self.assertEqual(len(self.rows('arabic_relevance')),persisted)
                self.closed(raw)
        self.call(fixtures.ca,'NO_WORK')
        self.assertEqual(len(self.rows('arabic_relevance')),1)

    def test_rollback_failure(self):
        self.feed(fixtures.ar,self.item,'SUCCESS')
        fixtures.ca.prepare_db(self.conn)
        self.conn.execute("""CREATE TRIGGER fail BEFORE INSERT ON arabic_relevance
                           BEGIN SELECT RAISE(ABORT,'insert error'); END""")
        raw = database.open_db(self.db)
        with patch.object(database,'open_db',return_value=Fault(raw,rollback=True)), \
             patch.object(fixtures.ca,'classify_article',return_value=True):
            result = self.call(fixtures.ca,'FAILED')
        self.assertIn("rollback lost",result.errors[0]['message'])
        self.assertIn("insert error",result.errors[0]['message'])
        self.assertFalse(self.rows('arabic_relevance'))
        self.closed(raw)
        self.probe()

    def test_group_member_atomicity(self):
        self.sources()
        self.call(self.group,"NO_WORK","--date","2025-01-03")
        self.conn.execute("""CREATE TRIGGER stop BEFORE INSERT ON news_event_members
          WHEN EXISTS (SELECT 1 FROM news_event_members)
          BEGIN SELECT RAISE(ABORT,'last member'); END""")
        self.call(self.group,'FAILED',*self.date)
        self.assertFalse(self.rows('news_event_members'))
        self.assertFalse(self.rows('news_event_groups'))
        self.conn.execute('DROP TRIGGER stop')
        self.call(self.group,'SUCCESS',*self.date)
        self.call(self.group,'SKIPPED',*self.date)
        self.assertEqual(len(self.rows('news_event_members')),2)

    def test_group_source_drift(self):
        self.sources()
        def change(*args):
            self.conn.execute("UPDATE english_articles SET title=title||'!'")
            self.conn.commit()
            return True
        self.group.is_same_event.side_effect=change
        r=self.call(self.group,'FAILED',*self.date)
        self.assertEqual(r.errors[0]['scope'],'database')
        self.group.is_same_event.side_effect = None
        self.call(self.group,'SUCCESS',*self.date)

    def test_update_lock_and_revision(self):
        self.sources()
        self.call(self.group,'SUCCESS',*self.date)
        self.models()
        self.call(self.rank,'SUCCESS',*self.date)
        self.conn.execute("""INSERT INTO english_articles(title,description,url,published_at,collected_at)
            SELECT title,description,url||'/more',published_at,collected_at FROM english_articles""")
        self.conn.execute("INSERT INTO english_relevance VALUES(last_insert_rowid(),1,'')")
        self.conn.execute("""INSERT INTO articles(title,description,url,published_at,collected_at)
            SELECT title,description,url||'/more',published_at,collected_at FROM articles""")
        self.conn.execute("INSERT INTO arabic_relevance VALUES(last_insert_rowid(),1)")
        self.conn.commit()
        self.update.embed_text.side_effect=lambda text: (self.probe(),[1.0])[1]
        self.update.is_same_event.side_effect=lambda *args: (self.probe(),False)[1]
        groups=self.rows('news_event_groups')
        self.call(self.update,'SUCCESS',*self.date)
        self.assertGreaterEqual(len(self.rows('probe')),5)
        self.assertEqual(len(self.rows('news_event_groups')),len(groups)+2)
        self.call(self.update,'NO_WORK',*self.date)

    def test_english_retry_pair(self):
        self.sources()
        self.bind(retry_english,summarize_english,validate_english)
        with patch.object(summarize_english,'summarize_article',return_value='first'):
            summarize_english.main()
        with patch.object(validate_english,'validate_article',return_value=(False,[])):
            validate_english.main()
        before = self.rows("english_analysis")
        self.conn.execute("""CREATE TRIGGER stop BEFORE UPDATE ON english_validation
            BEGIN SELECT RAISE(ABORT,'failed validation write'); END""")
        with patch.object(retry_english,'regenerate_summary',return_value='next'), \
             patch.object(retry_english,'validate_article',return_value=(True,[])):
            with self.assertRaises(sqlite3.IntegrityError):
                retry_english.main()
            self.assertEqual(self.rows('english_analysis'),before)
            self.conn.execute("DROP TRIGGER stop")
            retry_english.main()
        self.assertEqual(self.rows('english_analysis')[0][1],'next')
        self.assertEqual(self.rows('english_validation')[0][1],1)


    def test_external_calls_no_writer_lock(self):
        probes=[]
        def checked(name, value):
            def invoke(*args, **kwargs):
                self.probe()
                probes.append(name)
                return value
            return invoke
        self.sources()
        self.models()
        self.outputs()
        self.group.is_same_event.side_effect = checked("compare",True)
        self.group.embed_text.side_effect = checked("embedding",[1.0])
        self.call(self.group,"SUCCESS",*self.date)
        self.rank.evaluate_event.side_effect=checked("rank",(5,"test"))
        self.summary.summarize_event.side_effect=checked("summary","test")
        self.validate.validate_event.side_effect=checked("validate",(False,["test"]))
        self.retry.regenerate_summary.side_effect=checked("retry","new")
        self.retry.validate_event.side_effect=checked("verify",(True,[]))
        for mod in (self.rank,self.summary,self.validate,self.retry):
            self.call(mod,'SUCCESS',*self.date)
        self.embed.side_effect=checked("index",[1.0])
        self.call(self.index,"SUCCESS")
        self.assertEqual(set(probes),{"compare","embedding","rank","summary","validate","retry","verify","index"})

        # 검색 모델 호출 중에도 DB 쓰기 잠금이 없어야 한다.
        before = self.rows("news_event_embeddings")
        self.query_embed.side_effect=checked("query",[1.0])
        result = self.call(self.history,"SUCCESS","--query","test")
        self.assertEqual(result.counts["query"].succeeded,1)
        self.assertFalse(result.committed)
        self.assertEqual(self.rows("news_event_embeddings"),before)
        self.assertEqual(set(probes),{"compare","embedding","rank","summary","validate","retry","verify","index","query"})

    def test_rss_classify_drift(self):
        import io
        def download(*args,**kwargs):
            self.probe()
            return io.BytesIO(('<rss><channel>'+self.item+'</channel></rss>').encode())
        self.net.side_effect=download
        self.call(fixtures.en,'SUCCESS')
        def change(*args):
            self.probe()
            self.conn.execute("UPDATE english_articles SET title='changed'")
            self.conn.commit()
            return True
        with patch.object(fixtures.ce,'classify_article',side_effect=change):
            r = self.call(fixtures.ce,'FAILED')
        self.assertEqual(r.errors[0]['scope'],'database')
        self.assertFalse(self.rows('english_relevance'))

    def test_changed_source_during_rank(self):
        self.sources()
        self.models()
        self.group.is_same_event.return_value=True
        self.call(self.group,"SUCCESS",*self.date)
        def change(*args):
            self.conn.execute("UPDATE articles SET title='changed'")
            self.conn.commit()
            return (5,"old")
        self.rank.evaluate_event.side_effect=change
        r=self.call(self.rank,"FAILED",*self.date)
        self.assertEqual(r.business_results["superseded"],1)
        self.assertEqual(self.rows("news_event_importance"),[])
        self.rank.evaluate_event.side_effect=None
        self.call(self.rank,"SUCCESS",*self.date)

    def test_refresh_trigger_rollback(self):
        self.sources()
        self.models()
        self.call(self.group,'SUCCESS',*self.date)
        self.call(self.rank,'SUCCESS',*self.date)
        before=self.rows("news_event_refresh")
        original=self.rows("news_event_members")
        self.conn.execute("""INSERT INTO english_articles(title,description,url,published_at,collected_at)
            SELECT title,description,url||'/more',published_at,collected_at FROM english_articles""")
        self.conn.execute("INSERT INTO english_relevance VALUES(last_insert_rowid(),1,'')")
        self.conn.commit()
        self.update.is_same_event.return_value=True
        self.conn.execute("""CREATE TRIGGER fail AFTER UPDATE ON news_event_refresh
             WHEN new.revision>old.revision BEGIN SELECT RAISE(ABORT,'test'); END""")
        self.call(self.update,'FAILED',*self.date)
        self.assertEqual(self.rows("news_event_refresh"),before)
        self.assertEqual(self.rows("news_event_members"),original)
        self.conn.execute("DROP TRIGGER fail")
        self.call(self.update,'SUCCESS',*self.date)
        self.call(self.update,'NO_WORK',*self.date)
        self.assertEqual(len(self.rows("news_event_members")),len(original)+1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM news_event_refresh WHERE state='pending'").fetchone()[0],1)

    def test_file_and_article_helpers(self):
        from legacy.search import embed_articles, embed_articles_v2, retrieve_articles, retrieve_articles_v2
        from legacy.processing import process_articles, normalize_analysis
        self.sources()
        self.bind(process_articles,normalize_analysis)
        skill=self.root/'skill.txt'
        skill.write_text('test',encoding='utf8')
        result={'countries':[],'category':next(iter(process_articles.CATEGORIES)), 'summary_ko':'test'}
        with patch.object(process_articles,'SKILL_PATH',skill), \
             patch.object(process_articles,'analyze_article',return_value=result), \
             patch.object(process_articles,'save_markdown',return_value=True):
            process_articles.main()
        self.assertEqual(len(self.rows('article_analysis')),1)
        category=next(iter(normalize_analysis.CATEGORY_MAP))
        self.conn.execute('UPDATE article_analysis SET category=?',(category,))
        self.conn.commit()
        normalize_analysis.main()
        self.assertEqual(self.rows('article_analysis')[0][2],normalize_analysis.CATEGORY_MAP[category])
        md=self.root/'sample.md'
        md.write_text('# test',encoding='utf8')
        for writer,reader in [(embed_articles,retrieve_articles),(embed_articles_v2,retrieve_articles_v2)]:
            self.bind(writer,reader)
            with patch.object(writer,'ARTICLES_DIR',self.root),patch.object(writer,'embed_text',return_value=[1.0]) as model:
                writer.main()
                writer.main()
                self.assertEqual(model.call_count,1)
            self.assertEqual(len(reader.load_articles()),1)

