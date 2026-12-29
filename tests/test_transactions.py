"""저장 도중 오류를 유도해 관련 변경의 롤백과 이미 완료된 작업의 보존을 확인한다."""
import sqlite3

from fixtures import IsolatedDBTest
from core import database
from core.pipeline_result import Progress
from processing.extract_events import source_hash
from processing.process_event_units import prepare
from grouping.save_event_assignments import save_assignments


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


class Transactions(IsolatedDBTest):

    def setUp(self):
        super().setUp()
        self.conn.execute("PRAGMA busy_timeout=0")
        self.conn.execute(
            "CREATE TABLE probe(n INTEGER PRIMARY KEY)"
        )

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

    def test_setup_does_not_commit_caller(self):
        with database.atomic(self.conn):
            self.conn.execute(
                "INSERT INTO probe VALUES (1)"
            )
            prepare(self.conn)
            self.assertTrue(self.conn.in_transaction)

        self.assertEqual(self.rows(), [(1,)])

        with self.assertRaises(RuntimeError):
            with database.atomic(self.conn):
                self.conn.execute(
                    "INSERT INTO probe VALUES (2)"
                )
                prepare(self.conn)
                raise RuntimeError("Test rollback")

        self.assertEqual(self.rows(), [(1,)])

    def test_foreign_key(self):
        self.assertEqual(
            self.conn.execute(
                "PRAGMA foreign_keys"
            ).fetchone(),
            (1,),
        )

        with self.assertRaises(sqlite3.IntegrityError):
            with database.atomic(self.conn):
                self.conn.execute("""
                    INSERT INTO english_relevance
                    VALUES (-1, 1, 'test')
                """)

        self.assertFalse(
            self.rows("english_relevance")
        )

    def test_unknown_commit(self):
        for failure, persisted in (
            ("before", 0),
            ("after", 1),
        ):
            with self.subTest(failure=failure):
                progress = Progress("test")
                db = Fault(
                    self.conn, commit=failure
                )

                with self.assertRaises(
                    sqlite3.OperationalError
                ):
                    with database.atomic(db, progress):
                        db.execute(
                            "INSERT INTO probe VALUES (1)"
                        )

                self.assertIsNone(
                    progress.result.committed
                )
                self.assertEqual(
                    len(self.rows()), persisted
                )

    def test_rollback_failure(self):
        db = Fault(self.conn, rollback=True)

        try:
            with self.assertRaises(
                database.RollbackError
            ) as caught:
                with database.atomic(db):
                    db.execute(
                        "INSERT INTO probe VALUES (1)"
                    )
                    raise RuntimeError("original error")

            self.assertIn(
                "original error", str(caught.exception)
            )
            self.assertIn(
                "rollback lost", str(caught.exception)
            )
        finally:
            self.conn.rollback()

        self.assertFalse(self.rows())
        self.probe()

    def test_unfinished_transaction(self):
        with self.assertRaises(
            sqlite3.ProgrammingError
        ):
            with database.session(self.db) as db:
                db.execute(
                    "INSERT INTO probe VALUES (1)"
                )

        self.assertFalse(self.rows())

    def test_group_source_drift(self):
        for language, table in (
            ("ar", "articles"),
            ("en", "english_articles"),
        ):
            article = self.add_article(
                language=language
            )

            with database.atomic(self.conn):
                database.check_group_articles(
                    self.conn, [article]
                )

            with database.atomic(self.conn):
                self.conn.execute(
                    f"UPDATE {table} SET title=? WHERE id=?",
                    ("Changed title", article["id"]),
                )

            with self.assertRaises(
                sqlite3.IntegrityError
            ):
                with database.atomic(self.conn):
                    database.check_group_articles(
                        self.conn, [article]
                    )

    def test_classification_source_drift(self):
        article = self.add_article()

        with database.atomic(self.conn):
            database.check_article(
                self.conn,
                "en",
                article["id"],
                article["title"],
                article["description"],
            )

        with self.assertRaises(sqlite3.IntegrityError):
            with database.atomic(self.conn):
                database.check_article(
                    self.conn,
                    "en",
                    article["id"],
                    article["title"],
                    article["description"],
                    pending=True,
                )

        with database.atomic(self.conn):
            self.conn.execute("""
                UPDATE english_articles
                SET description='Changed'
                WHERE id=?
            """, (article["id"],))

        with self.assertRaises(sqlite3.IntegrityError):
            with database.atomic(self.conn):
                database.check_article(
                    self.conn,
                    "en",
                    article["id"],
                    article["title"],
                    article["description"],
                )

    def test_refresh_trigger_rollback(self):
        article = self.add_article()
        first = self.add_extracted_event(
            article, source_hash(article)
        )

        gid = self.add_group(
            "2026-06-01", article["title"], [first]
        )

        another = self.add_article()
        second = self.add_extracted_event(
            another, source_hash(another)
        )

        before = self.rows("news_event_refresh")
        members = self.rows(
            "news_extracted_event_members"
        )

        self.conn.execute("""
            CREATE TRIGGER test_stop
            AFTER UPDATE ON news_event_refresh
            WHEN NEW.revision > OLD.revision
            BEGIN
                SELECT RAISE(ABORT, 'test failure');
            END
        """)

        assignment = {
            "event_id": second,
            "group_id": gid,
            "new_group": False,
            "group_index": 0,
        }

        event = {
            "event_id": second,
            "title": another["title"],
        }

        with self.assertRaises(sqlite3.IntegrityError):
            save_assignments(
                self.conn,
                [assignment],
                [event],
                "2026-06-01",
            )

        self.assertEqual(
            self.rows("news_event_refresh"), before
        )
        self.assertEqual(
            self.rows("news_extracted_event_members"),
            members,
        )

        self.conn.execute("DROP TRIGGER test_stop")

        result = save_assignments(
            self.conn,
            [assignment],
            [event],
            "2026-06-01",
        )

        self.assertEqual(result["saved_events"], 1)
        self.assertEqual(result["created_groups"], 0)
        self.assertEqual(
            len(self.rows("news_extracted_event_members")),
            len(members) + 1,
        )
