"""RSS 근거 복원부터 추출 결과 저장, 그룹 배정 계획과 저장까지 사건 처리 단위를 검증한다."""
import unittest

from fixtures import IsolatedDBTest
from processing.source_evidence import (
    build_evidence_units,
    resolve_evidence,
)
from processing.extract_events import source_hash
from processing.store_event_boundaries import save_article_results
from grouping.plan_extracted_events import plan_event_assignments
from grouping.save_event_assignments import save_assignments


class EvidenceTests(unittest.TestCase):

    def setUp(self):
        self.units = build_evidence_units({
            "title": "Test event",
            "description": "Additional evidence.",
        })

    def test_resolve_original_evidence(self):
        self.assertEqual(
            resolve_evidence(self.units, [1, 2, 1]),
            ["Test event", "Additional evidence."],
        )

    def test_invalid_evidence(self):
        for ids in ([999], [True], ["1"], [], "1"):
            with self.subTest(ids=ids):
                with self.assertRaises(ValueError):
                    resolve_evidence(self.units, ids)

    def test_optional_empty_evidence(self):
        self.assertEqual(
            resolve_evidence(
                self.units, [], allow_empty=True
            ),
            [],
        )


class ExtractionStorageTests(IsolatedDBTest):

    def test_source_hash(self):
        article = self.add_article()

        self.assertEqual(
            source_hash(article),
            source_hash(dict(article)),
        )

        changed = {
            **article,
            "description": "Changed evidence.",
        }

        self.assertNotEqual(
            source_hash(article),
            source_hash(changed),
        )

    def test_repeated_save(self):
        article = self.add_article()
        events = [
            (article["title"], [], [article["title"]])
        ]

        save_article_results(
            self.conn, article, events, {}, {}
        )

        before = self.conn.execute("""
            SELECT * FROM extracted_news_events
        """).fetchall()

        save_article_results(
            self.conn, article, events, {}, {}
        )

        after = self.conn.execute("""
            SELECT * FROM extracted_news_events
        """).fetchall()

        self.assertEqual(len(before), 1)
        self.assertEqual(before, after)

    def test_changed_extraction_rejected(self):
        article = self.add_article()
        events = [
            (article["title"], [], [article["title"]])
        ]

        save_article_results(
            self.conn, article, events, {}, {}
        )

        before = self.conn.execute("""
            SELECT * FROM extracted_news_events
        """).fetchall()

        with self.assertRaises(ValueError):
            save_article_results(
                self.conn,
                article,
                [("Changed event", [], [article["title"]])],
                {},
                {},
            )

        self.assertEqual(
            before,
            self.conn.execute("""
                SELECT * FROM extracted_news_events
            """).fetchall(),
        )

    def test_boundary_failure_rolls_back(self):
        article = self.add_article()

        events = [
            ("Event A", [], [article["title"]]),
            ("Event B", [], [article["description"]]),
        ]

        decisions = {
            (0, 1): {
                "decision": "different",
                "reason": "Test decision",
                "supporting_evidence": [],
            }
        }

        # 검증 결과 누락으로 저장 중 오류 발생
        with self.assertRaises(KeyError):
            save_article_results(
                self.conn,
                article,
                events,
                decisions,
                {},
            )

        for table in (
            "extracted_news_events",
            "event_boundary_decisions",
        ):
            self.assertEqual(
                self.conn.execute(
                    f"SELECT COUNT(*) FROM {table}"
                ).fetchone()[0],
                0,
            )


class GroupPlanningTests(unittest.TestCase):

    def event(self, event_id):
        return {
            "event_id": event_id,
            "language": "en",
            "url": f"https://example.invalid/{event_id}",
            "title": f"Test event {event_id}",
            "description": "Test evidence.",
            "vector": [1.0, 0.0],
        }

    def plan(self, existing, answer):
        return plan_event_assignments(
            events=[self.event(10)],
            existing=existing,
            threshold=0.5,
            judge=lambda a, b: answer,
            embed=lambda text: [1.0, 0.0],
        )

    def test_same_event(self):
        assignments, deferred = self.plan(
            {1: [self.event(1)]}, True
        )

        self.assertEqual(assignments[0]["group_id"], 1)
        self.assertFalse(assignments[0]["new_group"])
        self.assertFalse(deferred)

    def test_different_event(self):
        assignments, deferred = self.plan(
            {1: [self.event(1)]}, False
        )

        self.assertTrue(assignments[0]["new_group"])
        self.assertFalse(deferred)

    def test_uncertain_event(self):
        assignments, deferred = self.plan(
            {1: [self.event(1)]}, None
        )

        self.assertTrue(assignments[0]["new_group"])
        self.assertFalse(deferred)

    def test_multiple_matching_groups(self):
        assignments, deferred = self.plan(
            {
                1: [self.event(1)],
                2: [self.event(2)],
            },
            True,
        )

        self.assertTrue(assignments[0]["new_group"])
        self.assertFalse(deferred)

    def test_all_group_members_must_match(self):
        assignments, deferred = plan_event_assignments(
            events=[self.event(10)],
            existing={
                1: [self.event(1), self.event(2)]
            },
            threshold=0.5,
            judge=lambda a, b: b["event_id"] == 1,
            embed=lambda text: [1.0, 0.0],
        )

        self.assertTrue(assignments[0]["new_group"])
        self.assertFalse(deferred)


class AssignmentStorageTests(IsolatedDBTest):

    def make_event(self):
        article = self.add_article()

        event_id = self.add_extracted_event(
            article, source_hash(article)
        )

        return {
            "event_id": event_id,
            "title": article["title"],
        }

    def assignment(self, event, index=0):
        return {
            "event_id": event["event_id"],
            "group_id": None,
            "new_group": True,
            "group_index": index,
        }

    def test_save_group(self):
        event = self.make_event()

        result = save_assignments(
            self.conn,
            [self.assignment(event)],
            [event],
            "2026-06-01",
        )

        self.assertEqual(result["saved_events"], 1)
        self.assertEqual(result["created_groups"], 1)

        members = self.conn.execute("""
            SELECT extracted_event_id
            FROM news_extracted_event_members
        """).fetchall()

        self.assertEqual(
            members, [(event["event_id"],)]
        )

        self.assertFalse(
            self.conn.execute(
                "PRAGMA foreign_key_check"
            ).fetchall()
        )

    def test_assignment_failure_rolls_back(self):
        event = self.make_event()
        missing = {
            "event_id": event["event_id"] + 1,
            "title": "Missing test event",
        }

        with self.assertRaises(ValueError):
            save_assignments(
                self.conn,
                [
                    self.assignment(event),
                    self.assignment(missing, 1),
                ],
                [event, missing],
                "2026-06-01",
            )

        for table in (
            "news_event_groups",
            "news_extracted_event_members",
            "news_event_refresh",
        ):
            self.assertEqual(
                self.conn.execute(
                    f"SELECT COUNT(*) FROM {table}"
                ).fetchone()[0],
                0,
            )
