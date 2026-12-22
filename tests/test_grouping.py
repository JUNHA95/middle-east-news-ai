"""모의 판단에 대한 그룹 배정과 실행 결과를 검증한다. 모델 품질 평가는 제외한다."""
import io
import json
import unittest
from itertools import permutations
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_pipeline_failure as fixtures
import run_pipeline
from core.config import GROUP_THRESHOLD
from core.pipeline_result import Progress
from grouping import group_articles as grouping


def article(url, title=None, language="en", vector=(1., 0.)):
    return dict(url=url, title=title or url, language=language,
                description="", vector=vector)


def plan(items, decisions, existing=None):
    progress = Progress("group_articles")
    judge = Mock(side_effect=decisions)
    result = grouping.plan_groups(items, existing or {}, GROUP_THRESHOLD, judge,
                                  progress, progress.start("pair", 0))
    return ([(gid, "".join(a["url"] for a in added)) for added, gid in result],
            progress.result.business_results, judge)


class Decisions(unittest.TestCase):
    def test_mock_event_cases(self):
        for left, right, same in [
            ("Council passes bill", "Council approves bill", True),
            ("Talks open", "Talks postponed next month", False),
            ("Mayor signs bill", "Mayor appoints deputy", False),
            ("Fire in port", "Flood in port", False),
            ("Bridge closed", "Traffic barred from bridge", True),
            ("Bridge collapse", "Rescue update on bridge collapse", True),
        ]:
            with self.subTest(left=left):
                groups, stats, judge = plan([article("a", left), article("b", right)], [same])
                self.assertEqual(groups, [(None, "ab")] if same else [(None, "a"), (None, "b")])
                self.assertEqual(stats["model_calls"], judge.call_count)
                self.assertEqual(stats["same" if same else "different"], 1)

    def test_cross_language_recall(self):
        a = article("a", "إغلاق الجسر", "ar")
        b = article("b", "Bridge closed", vector=(0., 1.))
        self.assertEqual(plan([a, b], [True])[0], [(None, "ab")])
        b["language"] = "ar"
        self.assertEqual(plan([a, b], [])[1]["model_calls"], 0)

    def test_json_protocol(self):
        for value in [True, False, None, "false", 1, {}]:
            data = {} if value == {} else {"is_same_event": value}
            response = io.BytesIO(json.dumps({"message": {"content": json.dumps(data)}}).encode())
            with patch("urllib.request.urlopen", return_value=response) as post:
                if value is None or type(value) is bool:
                    self.assertIs(grouping.is_same_event(article("a"), article("b")), value)
                else:
                    with self.assertRaises((KeyError, ValueError)):
                        grouping.is_same_event(article("a"), article("b"))
                self.assertEqual(json.loads(post.call_args.args[0].data)["model"], "qwen3:14b")

    def test_chain_and_order(self):
        def decision(a, b):
            return {a["url"], b["url"]} != {"a", "c"}
        for order in permutations(map(article, "abc")):
            groups, stats, judge = plan(order, decision)
            self.assertEqual(groups, [(None, "ab"), (None, "c")])
            self.assertEqual(stats["candidate_groups"], 2)
            self.assertEqual(stats["model_calls"], judge.call_count)
            self.assertEqual(judge.call_count, 2)

    def test_weak_link_below_threshold(self):
        items = [article("a"), article("b", vector=(.7, .7)), article("c", vector=(0., 1.))]
        groups, stats, _ = plan(items, [True, True, False])
        self.assertEqual(groups, [(None, "ab"), (None, "c")])
        self.assertEqual(stats["model_calls"], 3)

    def test_all_candidates_and_tie(self):
        old = {1: [article("a")], 2: [article("b"), article("c")]}
        groups, stats, judge = plan([article("d")], [True, True, True], old)
        self.assertEqual(groups, [(2, "d")])
        self.assertEqual(stats["ambiguous"], 1)
        self.assertEqual(judge.call_count, 3)
        self.assertEqual(len(old[2]), 2)
        old[2].pop()
        groups, stats, _ = plan([article("d")], [True, True], old)
        self.assertEqual(groups, [])
        self.assertEqual(stats["deferred"], 1)
        self.assertEqual(plan([article("d", "b")], [True, True], old)[0], [(2, "d")])

    def test_updates_visible(self):
        old = {1: [article("a")]}
        groups, _, judge = plan([article("b"), article("c"), article("d")],
                                [True, True, False, False, True], old)
        self.assertEqual(groups, [(1, "b"), (None, "cd")])
        self.assertEqual([call.args[1]["url"] for call in judge.call_args_list],
                         ["a", "a", "b", "a", "c"])

    def test_duplicate_url(self):
        self.assertEqual(plan([article("a"), article("a")], [])[0], [(None, "a")])


class Storage(unittest.TestCase):
    setUp = fixtures.Checks.setUp
    bind = fixtures.Checks.bind
    call = fixtures.Checks.call
    sources = fixtures.Checks.sources
    feed = fixtures.Checks.feed
    item = fixtures.Checks.item
    date = fixtures.Checks.date

    def test_invalid_embedding(self):
        self.sources()
        for vector in ([], [0.], [float("nan")]):
            self.group.embed_text.return_value = vector
            result = self.call(self.group, "FAILED", *self.date)
            self.assertIs(result.committed, False)
            self.group.is_same_event.assert_not_called()
        self.group.embed_text.return_value = [1.]
        self.call(self.group, "SUCCESS", *self.date)

    def test_defer_and_recover(self):
        self.sources()
        self.group.is_same_event.return_value = None
        first = self.call(self.group, "SUCCESS", *self.date)
        self.assertEqual(first.counts["article"].skipped, 1)
        self.assertEqual(first.business_results["insufficient"], 1)
        self.update.is_same_event.return_value = None
        pending = self.call(self.update, "SUCCESS", *self.date)
        self.assertIs(pending.committed, False)
        self.assertEqual(pending.business_results["deferred"], 1)
        with patch.object(run_pipeline.subprocess, "run", return_value=SimpleNamespace(returncode=0)), \
                patch.object(run_pipeline, "read_result", return_value=pending):
            run_pipeline.run_step(pending.step, [], {"article"}, "test", self.root)
            pending.business_results["deferred"] = 0
            with self.assertRaises(ValueError):
                run_pipeline.run_step(pending.step, [], {"article"}, "test", self.root)
        self.update.is_same_event.side_effect = TimeoutError
        failure = self.call(self.update, "FAILED", *self.date)
        self.assertEqual(failure.business_results["comparison_errors"], 1)
        self.assertTrue(run_pipeline.must_stop(failure))
        self.update.is_same_event.side_effect = None
        self.update.is_same_event.return_value = True
        done = self.call(self.update, "SUCCESS", *self.date)
        self.assertEqual(done.business_results["existing_assignments"], 1)
        self.call(self.update, "NO_WORK", *self.date)
        self.assertEqual(self.conn.execute("SELECT count(*), count(DISTINCT article_url), "
                                           "count(DISTINCT group_id) FROM news_event_members").fetchone(),
                         (2, 2, 1))

