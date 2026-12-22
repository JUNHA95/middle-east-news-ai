"""Run from project root with unittest discover -s tests. All writes go to test DBs."""
import sqlite3
import unittest

from core import analysis_state as refresh
import test_pipeline_failure as fixtures


class Preservation(unittest.TestCase):
    # Reuse 1-4's DB isolation and external-call guards, without inheriting its tests.
    bind = fixtures.Checks.bind
    call = fixtures.Checks.call
    date = fixtures.Checks.date
    sources = fixtures.Checks.sources
    models = fixtures.Checks.models
    outputs = fixtures.Checks.outputs
    feed = fixtures.Checks.feed
    item = fixtures.Checks.item

    def setUp(self):
        fixtures.Checks.setUp(self)
        self.sources()
        self.group.is_same_event.return_value = True
        self.update.is_same_event.return_value = True
        self.call(self.group, "SUCCESS", *self.date)
        self.models()
        self.outputs()
        self.query = ("--query", "sample")
        self.gid, = self.conn.execute("SELECT id FROM news_event_groups").fetchone()
        self.stages = [self.rank, self.summary, self.validate]

    def run_stages(self, *steps):
        for step in steps:
            self.call(step, "SUCCESS", *self.date)

    def snapshot(self):
        return tuple(self.conn.execute(
            f"SELECT * FROM news_event_{table} WHERE group_id=?", (self.gid,)
        ).fetchall() for table in ("importance", "summaries", "validation", "embeddings"))

    def state(self):
        return self.conn.execute(
            "SELECT state FROM news_event_refresh WHERE group_id=?", (self.gid,)
        ).fetchone()[0]

    def append_article(self):
        self.conn.execute("""
            INSERT INTO english_articles(title,description,url,published_at,collected_at)
            SELECT title,description,hex(randomblob(16)),published_at,collected_at
            FROM english_articles LIMIT 1
        """)
        self.conn.execute("INSERT INTO english_relevance VALUES(last_insert_rowid(),1,'')")
        self.conn.commit()
        self.call(self.update, "SUCCESS", *self.date)

    def initial(self):
        self.run_stages(*self.stages)
        self.call(self.index, "SUCCESS")
        self.original = self.snapshot()
        self.assertTrue(all(self.original))
        self.rank.evaluate_event.return_value = (5, "new reason")
        self.summary.summarize_event.return_value = "new summary"
        self.embed.return_value = [0.5]

    def changed(self):
        self.initial()
        self.append_article()

    def hidden(self):
        self.assertEqual(self.brief.load_briefing(self.date[1],1), [])
        self.assertEqual(self.history.load_indexed_events(self.conn), [])
        self.assertEqual(self.index.load_pending_events(self.conn), [])

    def preserved(self):
        self.assertEqual(self.snapshot(),self.original)
        self.hidden()

    def test_first_and_unchanged(self):
        self.run_stages(self.rank,self.summary)
        self.validate.prepare_db(self.conn)
        self.index.prepare_db(self.conn)
        self.hidden()
        self.run_stages(self.validate)
        self.call(self.index,"SUCCESS")
        self.assertEqual(self.state(),"current")
        before = self.snapshot()
        self.assertTrue(all(before))
        self.assertEqual(len(self.brief.load_briefing(self.date[1],1)),1)
        for step in [self.update,*self.stages,self.retry]:
            self.call(step,"NO_WORK",*self.date)
        self.assertEqual(self.call(self.index,"NO_WORK").counts["vector"].total,0)
        self.assertEqual(before,self.snapshot())

    def test_append(self):
        self.changed()
        self.assertEqual(self.state(),"pending")
        self.preserved()
        self.run_stages(self.rank)
        self.assertEqual(self.state(),"running")
        self.preserved()

    def fail_stage(self, step, model):
        self.changed()
        index = self.stages.index(step)
        self.run_stages(*self.stages[:index])
        model.side_effect = TimeoutError()
        r = self.call(step,"FAILED",*self.date)
        self.assertEqual(r.counts["event"].failed,1)
        self.assertFalse(r.committed)
        self.assertEqual(self.state(),"failed")
        self.preserved()
        model.side_effect = None
        for done in self.stages[:index]:
            self.call(done,"NO_WORK",*self.date)
        self.run_stages(*self.stages[index:])
        self.assertEqual(self.state(),"verified")

    def test_fail_rank(self):
        self.fail_stage(self.rank,self.rank.evaluate_event)

    def test_fail_summary(self):
        self.fail_stage(self.summary,self.summary.summarize_event)

    def test_fail_validation(self):
        self.fail_stage(self.validate,self.validate.validate_event)

    def rejection(self):
        self.changed()
        self.validate.validate_event.return_value = (False,["quality"])
        self.run_stages(*self.stages)
        self.assertEqual(self.state(),"rejected")
        self.preserved()

    def test_reject_exhaust_and_recover(self):
        self.rejection()
        self.retry.validate_event.return_value = (False,["quality"])
        r = self.call(self.retry,"SUCCESS",*self.date)
        self.assertEqual(r.business_results["unresolved"],1)
        self.assertEqual(self.state(),"rejected")
        self.preserved()
        self.retry.validate_event.side_effect = ValueError()
        self.call(self.retry,"FAILED",*self.date)
        self.assertEqual(self.state(),"failed")
        self.preserved()
        self.retry.validate_event.side_effect = None
        self.retry.validate_event.return_value = (True,[])
        self.run_stages(self.retry)
        self.assertEqual(self.state(),"verified")
        self.assertEqual(self.snapshot()[1][0][1],self.retry.regenerate_summary.return_value)
        self.assertFalse(self.snapshot()[3])

    def test_publish_and_reindex(self):
        self.changed()
        self.run_stages(self.rank,self.summary)
        self.preserved()
        self.run_stages(self.validate)
        importance, summary, validation, vectors = self.snapshot()
        self.assertEqual(importance[0][1:],(5,"new reason"))
        self.assertEqual(summary[0][1],"new summary")
        self.assertEqual(validation[0][1],1)
        self.assertFalse(vectors)
        self.assertEqual(self.brief.load_briefing(self.date[1],1)[0]["summary"],"new summary")
        self.embed.side_effect = TimeoutError()
        self.call(self.index,"FAILED")
        self.assertEqual(self.history.load_indexed_events(self.conn),[])
        self.embed.side_effect = None
        self.call(self.index,"SUCCESS")
        row, = self.history.load_indexed_events(self.conn)
        self.assertEqual(row[-2:],("new summary","[0.5]"))
        self.assertIn("new summary",self.embed.call_args_list[-1].args[0])
        for step in self.stages:
            self.call(step,"NO_WORK",*self.date)

    def test_drop_and_lower_cutoff(self):
        self.changed()
        self.rank.evaluate_event.return_value = (2,"low")
        r = self.call(self.rank,"SUCCESS",*self.date,"--min-importance","3")
        self.assertEqual(r.business_results["below_threshold"],1)
        self.assertEqual(self.state(),"below_threshold")
        for step in self.stages + [self.retry]:
            self.call(step,"NO_WORK",*self.date)
        self.preserved()
        self.call(self.summary,"SUCCESS",*self.date,"--min-importance","2")
        self.run_stages(self.validate)
        self.assertEqual(self.state(),"verified")
        self.assertEqual(self.snapshot()[0][0][1],2)

    def test_member_during_validation(self):
        self.changed()
        self.run_stages(self.rank,self.summary)
        def concurrent(*args):
            self.append_article()
            return True,[]
        self.validate.validate_event.side_effect = concurrent
        r = self.call(self.validate,"FAILED",*self.date)
        self.assertEqual(r.business_results["superseded"],1)
        self.assertEqual(self.state(),"pending")
        self.preserved()
        self.validate.validate_event.side_effect = None
        self.run_stages(*self.stages)
        self.assertEqual(self.state(),"verified")

    def test_member_during_embedding(self):
        self.changed()
        self.run_stages(*self.stages)
        def concurrent(*args):
            self.append_article()
            return [0.8]
        self.embed.side_effect = concurrent
        result = self.call(self.index,"FAILED")
        self.assertEqual(result.counts["vector"].total,1)
        self.assertEqual(result.counts["vector"].failed,1)
        self.assertEqual(result.counts["vector"].succeeded,0)
        self.assertFalse(result.committed)
        self.assertEqual(self.state(),"pending")
        self.assertFalse(self.snapshot()[3])
        self.hidden()

    def test_abort_publication(self):
        self.changed()
        self.run_stages(self.rank,self.summary)
        self.conn.execute("""CREATE TRIGGER stop BEFORE DELETE ON news_event_embeddings
            BEGIN SELECT RAISE(ABORT,'test'); END""")
        r = self.call(self.validate,"FAILED",*self.date)
        self.assertFalse(r.committed)
        self.assertEqual(r.errors[0]["scope"],"database")
        self.preserved()
        self.assertEqual(self.state(),"failed")
        self.conn.execute("DROP TRIGGER stop")
        self.run_stages(self.validate)
        self.assertEqual(self.state(),"verified")


    def test_repeated_generation(self):
        self.changed()
        self.run_stages(*self.stages)
        self.call(self.index,"SUCCESS")
        self.original = self.snapshot()
        self.append_article()
        self.preserved()
        self.run_stages(self.rank,self.summary)
        self.append_article()
        self.call(self.validate,"NO_WORK",*self.date)
        self.preserved()
        self.assertEqual(self.state(),"pending")
        self.run_stages(*self.stages)
        self.assertEqual(self.state(),"verified")

    def test_legacy_schema(self):
        self.initial()
        self.conn.executescript("""
            DROP TRIGGER news_event_refresh_on_member;
            DROP TABLE news_event_refresh;
        """)
        before = self.brief.load_briefing(self.date[1],1)
        search = self.history.load_indexed_events(self.conn)
        self.assertFalse(refresh.installed(self.conn))
        self.conn.execute("BEGIN IMMEDIATE")
        refresh.migrate(self.conn)
        self.conn.rollback()
        self.assertFalse(refresh.installed(self.conn))
        for _ in range(2):
            self.conn.execute("BEGIN IMMEDIATE")
            refresh.migrate(self.conn)
            self.conn.commit()
            self.assertEqual(self.snapshot(),self.original)
            self.assertEqual(self.brief.load_briefing(self.date[1],1),before)
            self.assertEqual(self.history.load_indexed_events(self.conn),search)
            self.assertEqual(self.state(),"current")
        self.append_article()
        self.preserved()

    def test_one_change_does_not_hide_other_events(self):
        self.initial()
        self.update.is_same_event.return_value = False
        self.append_article()
        self.run_stages(*self.stages)
        self.call(self.index,"SUCCESS")
        self.assertEqual(len(self.history.load_indexed_events(self.conn)),2)
        self.update.is_same_event.return_value = True
        self.append_article()
        self.assertEqual(len(self.brief.load_briefing(self.date[1],1)),1)
        self.assertEqual(len(self.history.load_indexed_events(self.conn)),1)
        for step in self.stages:
            result = self.call(step,"SUCCESS",*self.date)
            self.assertEqual(result.counts["event"].total,1)

    def test_initial_unvalidated_draft_superseded(self):
        self.run_stages(self.rank,self.summary)
        self.append_article()
        self.validate.prepare_db(self.conn)
        self.call(self.validate,"NO_WORK",*self.date)
        self.assertEqual(self.brief.load_briefing(self.date[1],1),[])
        self.run_stages(*self.stages)
        self.assertEqual(self.state(),"verified")

