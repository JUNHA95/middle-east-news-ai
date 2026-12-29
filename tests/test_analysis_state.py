"""사건 근거 변경과 재분석 과정에서 후보와 확정 결과의 상태가 올바르게 바뀌는지 확인한다."""
from fixtures import IsolatedDBTest
from core import database
from core import analysis_state as refresh
from processing.extract_events import source_hash
from search.embedding import MODEL


class AnalysisStateTests(IsolatedDBTest):

    DATE = "2026-06-01"

    def make_event(self):
        article = self.add_article()

        return self.add_extracted_event(
            article, source_hash(article)
        )

    def make_group(self):
        return self.add_group(
            self.DATE,
            "Test event",
            [self.make_event()],
        )

    def state(self, gid):
        return self.conn.execute("""
            SELECT revision, attempt, state,
                   importance, reason, summary_ko, errors
            FROM news_event_refresh
            WHERE group_id=?
        """, (gid,)).fetchone()

    def prepare_draft(self, gid):
        with database.atomic(self.conn):
            self.conn.execute("""
                UPDATE news_event_refresh
                SET state='running',
                    importance=4,
                    reason='Test reason',
                    summary_ko='Test draft'
                WHERE group_id=?
            """, (gid,))

    def publish(self, gid, summary="Test verified summary"):
        self.prepare_draft(gid)

        with database.atomic(self.conn):
            refresh.publish(
                self.conn, gid, summary, []
            )

    def append(self, gid, event_id):
        self.conn.execute("""
            INSERT INTO news_extracted_event_members
                (group_id, extracted_event_id)
            VALUES (?, ?)
        """, (gid, event_id))

    def visible_groups(self):
        return {
            row[0] for row in self.conn.execute(
                "SELECT g.id FROM news_event_groups g "
                "WHERE 1=1 " + refresh.visible(self.conn)
            )
        }

    def test_initial_membership(self):
        gid = self.make_group()

        self.assertEqual(self.state(gid)[0], 1)
        self.assertEqual(self.state(gid)[2], "pending")
        self.assertNotIn(gid, self.visible_groups())

    def test_publish_verified_result(self):
        gid = self.make_group()
        self.publish(gid)

        self.assertEqual(self.state(gid)[2], "verified")
        self.assertIn(gid, self.visible_groups())

        self.assertEqual(
            self.conn.execute("""
                SELECT importance
                FROM news_event_importance
                WHERE group_id=?
            """, (gid,)).fetchone()[0],
            4,
        )

        self.assertEqual(
            self.conn.execute("""
                SELECT summary_ko
                FROM news_event_summaries
                WHERE group_id=?
            """, (gid,)).fetchone()[0],
            "Test verified summary",
        )

        self.assertEqual(
            self.conn.execute("""
                SELECT is_valid
                FROM news_event_validation
                WHERE group_id=?
            """, (gid,)).fetchone()[0],
            1,
        )

        self.assertEqual(
            self.state(gid)[3:],
            (None, None, None, None),
        )

    def test_new_evidence_invalidates_result(self):
        gid = self.make_group()
        self.publish(gid)

        before = self.state(gid)
        event_id = self.make_event()

        with database.atomic(self.conn):
            self.append(gid, event_id)

        after = self.state(gid)

        self.assertEqual(after[0], before[0] + 1)
        self.assertEqual(after[2], "pending")
        self.assertEqual(
            after[3:], (None, None, None, None)
        )

        self.assertNotIn(gid, self.visible_groups())

    def test_rejected_event_reactivated(self):
        gid = self.make_group()

        with database.atomic(self.conn):
            self.conn.execute("""
                UPDATE news_event_refresh
                SET state='rejected',
                    importance=4,
                    reason='Test reason',
                    summary_ko='Rejected summary',
                    errors='[]'
                WHERE group_id=?
            """, (gid,))

        before = self.state(gid)
        event_id = self.make_event()

        with database.atomic(self.conn):
            self.append(gid, event_id)

        after = self.state(gid)

        self.assertEqual(after[0], before[0] + 1)
        self.assertEqual(after[2], "pending")
        self.assertEqual(
            after[3:], (None, None, None, None)
        )

    def test_other_groups_remain_visible(self):
        first = self.make_group()
        second = self.make_group()

        self.publish(first)
        self.publish(second)

        event_id = self.make_event()

        with database.atomic(self.conn):
            self.append(first, event_id)

        self.assertNotIn(first, self.visible_groups())
        self.assertIn(second, self.visible_groups())

    def test_unverified_states_hidden(self):
        gid = self.make_group()

        for state in (
            "pending", "running", "failed",
            "rejected", "below_threshold",
        ):
            with self.subTest(state=state):
                with database.atomic(self.conn):
                    self.conn.execute("""
                        UPDATE news_event_refresh
                        SET state=?
                        WHERE group_id=?
                    """, (state, gid))

                self.assertNotIn(
                    gid, self.visible_groups()
                )

    def test_publish_removes_previous_embedding(self):
        gid = self.make_group()
        self.publish(gid)

        with database.atomic(self.conn):
            self.conn.execute("""
                INSERT INTO news_event_embeddings
                    (group_id, embedding, model)
                VALUES (?, ?, ?)
            """, (gid, "[1.0, 0.0]", MODEL))

        self.publish(gid, "Updated verified summary")

        self.assertIsNone(
            self.conn.execute("""
                SELECT group_id
                FROM news_event_embeddings
                WHERE group_id=?
            """, (gid,)).fetchone()
        )

        self.assertEqual(self.state(gid)[2], "verified")

    def test_membership_rollback(self):
        gid = self.make_group()
        self.publish(gid)

        before = self.state(gid)
        event_id = self.make_event()

        with self.assertRaises(RuntimeError):
            with database.atomic(self.conn):
                self.append(gid, event_id)
                raise RuntimeError("Test rollback")

        self.assertEqual(self.state(gid), before)
        self.assertIn(gid, self.visible_groups())

        self.assertIsNone(
            self.conn.execute("""
                SELECT group_id
                FROM news_extracted_event_members
                WHERE extracted_event_id=?
            """, (event_id,)).fetchone()
        )

    def test_publication_rollback(self):
        gid = self.make_group()
        self.publish(gid)
        self.prepare_draft(gid)

        before = self.state(gid)

        with self.assertRaises(RuntimeError):
            with database.atomic(self.conn):
                refresh.publish(
                    self.conn, gid, "Uncommitted summary", []
                )
                raise RuntimeError("Test rollback")

        self.assertEqual(self.state(gid), before)

        self.assertEqual(
            self.conn.execute("""
                SELECT summary_ko
                FROM news_event_summaries
                WHERE group_id=?
            """, (gid,)).fetchone()[0],
            "Test verified summary",
        )

    def test_token_changes_after_new_evidence(self):
        gid = self.make_group()

        before = refresh._token(self.conn, gid)
        event_id = self.make_event()

        with database.atomic(self.conn):
            self.append(gid, event_id)

        after = refresh._token(self.conn, gid)

        self.assertNotEqual(before, after)

    def test_migration_requires_transaction(self):
        with self.assertRaises(ValueError):
            refresh.migrate(self.conn)

    def test_migration_idempotent(self):
        gid = self.make_group()
        self.publish(gid)

        before = self.state(gid)

        with database.atomic(self.conn):
            refresh.migrate(self.conn)
            refresh.migrate(self.conn)

        self.assertEqual(self.state(gid), before)
        self.assertIn(gid, self.visible_groups())
