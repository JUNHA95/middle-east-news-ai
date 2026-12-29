"""사건 단위 후보 선정, 그룹 일관성 및 판단 응답을 검증한다."""

import itertools
import json
import sqlite3
import unittest
from unittest.mock import Mock, patch

from fixtures import IsolatedDBTest

from core import database
from core.config import GROUP_MODEL, GROUP_THRESHOLD
from grouping import batch_judge, common
from grouping.embedding_cache import validate_vector
from grouping.event_membership import add_membership
from grouping.plan_extracted_events import plan_event_assignments
from processing.extract_events import source_hash


def event(number, language="en", vector=None):
    return {
        "event_id": number,
        "language": language,
        "url": f"https://example.invalid/{number}",
        "title": f"Event {number}",
        "description": f"Evidence {number}",
        "vector": vector if vector is not None else [1.0, 0.0],
    }


def plan(events, existing, judge, threshold=GROUP_THRESHOLD):
    vectors = {
        item["title"]: item["vector"]
        for item in events
    }

    def embed(text):
        for title, vector in vectors.items():
            if text.startswith(title + "\n") or text.startswith(title + "\\n"):
                return vector

        raise AssertionError(f"예상하지 않은 입력: {text}")

    return plan_event_assignments(
        events,
        existing,
        threshold,
        judge,
        embed,
    )


class GroupingContractTests(unittest.TestCase):

    def test_cross_language_recall(self):
        existing = {1: [event(1, "ar", [1.0, 0.0])]}
        incoming = event(2, "en", [0.0, 1.0])

        judge = Mock(return_value=True)

        assignments, deferred = plan(
            [incoming], existing, judge
        )

        self.assertEqual(assignments[0]["group_id"], 1)
        self.assertEqual(deferred, [])
        judge.assert_called_once()

    def test_same_language_below_threshold(self):
        existing = {1: [event(1, "en", [1.0, 0.0])]}
        incoming = event(2, "en", [0.0, 1.0])

        judge = Mock(return_value=True)

        assignments, deferred = plan(
            [incoming], existing, judge
        )

        judge.assert_not_called()
        self.assertIsNone(assignments[0]["group_id"])
        self.assertTrue(assignments[0]["new_group"])
        self.assertEqual(deferred, [])

    def test_weak_link_requires_all_members(self):
        a = event(1, vector=[1.0, 0.0])
        b = event(2, vector=[0.7, 0.7])
        c = event(3, vector=[0.0, 1.0])

        judge = Mock(
            side_effect=lambda new, old: old["event_id"] == 2
        )

        assignments, _ = plan(
            [c], {1: [a, b]}, judge, threshold=0.6
        )

        compared = {
            call.args[1]["event_id"]
            for call in judge.call_args_list
        }

        self.assertEqual(compared, {1, 2})
        self.assertTrue(assignments[0]["new_group"])

    def test_chain_does_not_merge_conflicting_events(self):
        cases = [event(1), event(2), event(3)]

        def judge(a, b):
            return {a["event_id"], b["event_id"]} != {1, 3}

        for order in itertools.permutations(cases):
            with self.subTest(
                order=[item["event_id"] for item in order]
            ):
                assignments, deferred = plan(
                    list(order), {}, judge
                )

                groups = {
                    item["event_id"]: item["group_index"]
                    for item in assignments
                }

                self.assertNotEqual(groups[1], groups[3])
                self.assertEqual(len(groups), len(cases))
                self.assertEqual(deferred, [])

    def test_updates_visible_in_same_run(self):
        existing = {1: [event(1)]}
        incoming = [event(2), event(3), event(4)]

        calls = []

        def judge(new, old):
            pair = (new["event_id"], old["event_id"])
            calls.append(pair)

            return pair in {
                (2, 1),
                (3, 1),
                (4, 3),
            }

        assignments, deferred = plan(
            incoming, existing, judge
        )

        by_id = {
            item["event_id"]: item
            for item in assignments
        }

        self.assertEqual(by_id[2]["group_id"], 1)
        self.assertIn((3, 2), calls)
        self.assertIn((4, 3), calls)

        self.assertTrue(by_id[3]["new_group"])

        self.assertEqual(
            by_id[3]["group_index"],
            by_id[4]["group_index"],
        )

        self.assertEqual(len(existing[1]), 1)
        self.assertEqual(deferred, [])

    def test_multiple_candidates_are_examined(self):
        existing = {
            1: [event(1)],
            2: [event(2), event(3)],
        }

        judge = Mock(return_value=True)

        assignments, deferred = plan(
            [event(4)], existing, judge
        )

        self.assertEqual(judge.call_count, 3)

        self.assertEqual(
            {call.args[1]["event_id"]
             for call in judge.call_args_list},
            {1, 2, 3},
        )

        self.assertTrue(assignments[0]["new_group"])
        self.assertEqual(deferred, [])
        self.assertEqual(len(existing[2]), 2)

    def test_single_decision_protocol(self):
        for value in (True, False, None, "true", 1, [], {}):
            with self.subTest(value=value):
                response = {
                    "message": {
                        "content": json.dumps(
                            {"is_same_event": value}
                        )
                    }
                }

                with patch.object(
                    common, "invoke_chat", return_value=response
                ) as invoke:
                    if value is None or type(value) is bool:
                        self.assertIs(
                            common.is_same_event(
                                event(1), event(2)
                            ),
                            value,
                        )
                    else:
                        with self.assertRaises(ValueError):
                            common.is_same_event(
                                event(1), event(2)
                            )

                    self.assertEqual(
                        invoke.call_args.args[0]["model"],
                        GROUP_MODEL,
                    )

        with patch.object(
            common, "invoke_chat",
            return_value={"message": {"content": "{}"}},
        ):
            with self.assertRaises((KeyError, ValueError)):
                common.is_same_event(event(1), event(2))

    def test_batch_decisions_follow_candidate_order(self):
        response = {
            "message": {
                "content": json.dumps({
                    "decisions": [
                        {"id": 3, "decision": "uncertain"},
                        {"id": 1, "decision": "same"},
                        {"id": 2, "decision": "different"},
                    ]
                })
            }
        }

        with patch.object(
            batch_judge, "invoke_chat", return_value=response
        ) as invoke:
            result = batch_judge.judge_batch(
                event(4), [event(1), event(2), event(3)]
            )

        self.assertEqual(result, [True, False, None])
        self.assertEqual(
            invoke.call_args.args[0]["model"],
            GROUP_MODEL,
        )

    def test_batch_rejects_invalid_decisions(self):
        cases = [
            [],
            [{"id": 1, "decision": "same"}],
            [
                {"id": 1, "decision": "same"},
                {"id": 1, "decision": "different"},
            ],
            [
                {"id": 1, "decision": "same"},
                {"id": 3, "decision": "different"},
            ],
            [
                {"id": 1, "decision": "invalid"},
                {"id": 2, "decision": "same"},
            ],
        ]

        for decisions in cases:
            with self.subTest(decisions=decisions):
                response = {
                    "message": {
                        "content": json.dumps({
                            "decisions": decisions
                        })
                    }
                }

                with patch.object(
                    batch_judge, "invoke_chat",
                    return_value=response,
                ):
                    with self.assertRaises(ValueError):
                        batch_judge.judge_batch(
                            event(3), [event(1), event(2)]
                        )

    def test_truncated_batch_is_rejected(self):
        with patch.object(
            batch_judge, "invoke_chat",
            return_value={"done_reason": "length"},
        ):
            with self.assertRaises(ValueError):
                batch_judge.judge_batch(event(2), [event(1)])

    def test_invalid_grouping_vectors(self):
        for vector in ([], [0.0], [float("nan")], [float("inf")]):
            with self.subTest(vector=vector):
                judge = Mock()

                with self.assertRaises(ValueError):
                    common.checked_vector(
                        lambda text: vector, "sample"
                    )

                with self.assertRaises(ValueError):
                    validate_vector(vector)

                with self.assertRaises(ValueError):
                    plan_event_assignments(
                        [event(2)],
                        {1: [event(1)]},
                        GROUP_THRESHOLD,
                        judge,
                        lambda text: common.checked_vector(
                            lambda value: vector, text
                        ),
                    )

                judge.assert_not_called()

    def test_model_failure_does_not_finish_plan(self):
        existing = {1: [event(1), event(2)]}
        incoming = [event(3)]

        judge = Mock(side_effect=[True, TimeoutError()])

        with self.assertRaises(TimeoutError):
            plan(incoming, existing, judge)

        self.assertEqual(len(existing[1]), 2)

        assignments, _ = plan(
            incoming, existing, Mock(return_value=True)
        )

        self.assertEqual(assignments[0]["group_id"], 1)


class MembershipContractTests(IsolatedDBTest):

    def test_extracted_event_cannot_join_two_groups(self):
        article = self.add_article()

        event_id = self.add_extracted_event(
            article, source_hash(article)
        )

        first = self.add_group(
            "2026-06-01", "First", [event_id]
        )

        second = self.add_group(
            "2026-06-01", "Second"
        )

        with self.assertRaises(sqlite3.IntegrityError):
            with database.atomic(self.conn):
                add_membership(
                    self.conn, second, event_id
                )

        rows = self.conn.execute("""
            SELECT group_id
            FROM news_extracted_event_members
            WHERE extracted_event_id = ?
        """, (event_id,)).fetchall()

        self.assertEqual(rows, [(first,)])

    def test_distinct_events_from_same_article(self):
        article = self.add_article()
        digest = source_hash(article)

        first_event = self.add_extracted_event(
            article, digest, event_index=0
        )

        second_event = self.add_extracted_event(
            article, digest, event_index=1
        )

        self.add_group("2026-06-01", "First", [first_event])
        self.add_group("2026-06-01", "Second", [second_event])

        rows = self.conn.execute("""
            SELECT extracted_event_id
            FROM news_extracted_event_members
            ORDER BY extracted_event_id
        """).fetchall()

        self.assertEqual(
            rows,
            [(first_event,), (second_event,)],
        )
