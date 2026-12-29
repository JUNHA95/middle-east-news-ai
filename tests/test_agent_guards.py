"""도구 선택 교정, 사건 ID 제한, 출처 수정 및 답변 재생성 조건을 검증한다."""

import json
import unittest
from contextlib import asynccontextmanager
from unittest.mock import patch, AsyncMock

from mcp_server import agent
from mcp_server.routing_guard import check_call


class RoutingGuardTests(unittest.TestCase):

    def test_topic_search(self):
        name, args, error = check_call(
            "외교 관련 사건을 찾아줘",
            "search_news_by_date",
            {"target_date": "2026-01-01"},
            [],
        )
        self.assertEqual(name, "search_news_history")
        self.assertEqual(args["start_date"], "2026-01-01")
        self.assertIsNone(error)

    def test_unrequested_importance(self):
        _, args, _ = check_call(
            "외교 관련 사건을 찾아줘",
            "search_news_history",
            {"query": "외교", "min_importance": 4},
            [],
        )
        self.assertNotIn("min_importance", args)

    def test_requested_importance(self):
        _, args, _ = check_call(
            "중요도 4점 이상인 사건을 찾아줘",
            "search_news_history",
            {"query": "외교", "min_importance": 4},
            [],
        )
        self.assertEqual(args["min_importance"], 4)

    def test_unknown_event_id(self):
        _, _, error = check_call(
            "사건 상세 내용을 알려줘",
            "get_event_details",
            {"group_id": 123},
            [],
        )
        self.assertIsNotNone(error)

    def test_explicit_event_id(self):
        _, _, error = check_call(
            "사건 ID 123의 상세 내용",
            "get_event_details",
            {"group_id": 123},
            [],
        )
        self.assertIsNone(error)

    def test_observed_event_id(self):
        evidence = [{
            "tool_name": "search_news_history",
            "content": json.dumps({
                "status": "success",
                "data": {
                    "result": [{"group_id": 123}]
                },
            }),
        }]
        _, _, error = check_call(
            "관련 사건의 상세 내용",
            "get_event_details",
            {"group_id": 123},
            evidence,
        )
        self.assertIsNone(error)


@asynccontextmanager
async def fake_connect():
    yield object()


class CitationRetryTests(unittest.IsolatedAsyncioTestCase):

    async def check_case(self, statuses, limit):
        responses = [
            {"role": "assistant", "content": "테스트 답변"}
            for _ in statuses
        ]

        validations = [
            {"answer": status, "status": status}
            for status in statuses
        ]

        with (
            patch.object(agent, "connect", fake_connect),
            patch.object(agent, "list_tools",
                         AsyncMock(return_value=[])),
            patch.object(agent, "list_resources",
                         AsyncMock(return_value=[])),
            patch.object(agent, "convert_tools",
                         return_value=[]),
            patch.object(agent, "MCP_AGENT_MAX_MODEL_CALLS",
                         limit),
            patch.object(agent, "chat",
                         AsyncMock(side_effect=responses)) as chat,
            patch.object(agent, "validate_answer",
                         side_effect=validations) as validate,
            patch.object(agent, "call_tool",
                         AsyncMock()) as tool,
        ):
            result = await agent.run_agent(
                "테스트 질문", use_skills=False
            )

            self.assertEqual(tool.await_count, 0)
            self.assertEqual(chat.await_count, len(statuses))
            self.assertEqual(validate.call_count, len(statuses))
            self.assertEqual(
                result["model_calls"], len(statuses)
            )
            self.assertEqual(
                result["validation"], statuses[-1]
            )

            if len(statuses) > 1:
                self.assertEqual(
                    chat.await_args_list[-1].args[1], []
                )

    async def test_normal_answer(self):
        await self.check_case(["passed"], 3)

    async def test_retry_success(self):
        await self.check_case(
            ["missing_citation", "passed"], 3
        )

    async def test_retry_failure(self):
        await self.check_case(
            ["missing_citation", "missing_citation"], 3
        )

    async def test_model_call_limit(self):
        await self.check_case(["missing_citation"], 1)

    async def test_invalid_citation(self):
        await self.check_case(["invalid_citation"], 3)


class AnswerGenerationTests(unittest.IsolatedAsyncioTestCase):

    async def test_empty_after_search_uses_answer_generation(self):
        from types import SimpleNamespace

        responses = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "function": {
                        "name": "search_news_history",
                        "arguments": {"query": "테스트"},
                    },
                }],
            },
            {"role": "assistant", "content": ""},
            {"role": "assistant", "content": "테스트 답변 [S1]"},
        ]

        with (
            patch.object(agent, "connect", fake_connect),
            patch.object(agent, "list_tools", AsyncMock(
                return_value=[SimpleNamespace(name="search_news_history")]
            )),
            patch.object(agent, "list_resources", AsyncMock(
                return_value=[]
            )),
            patch.object(agent, "convert_tools", return_value=[{}]),
            patch.object(agent, "chat", AsyncMock(
                side_effect=responses
            )) as chat,
            patch.object(agent, "call_tool", AsyncMock()) as tool,
            patch.object(agent, "compact_result", return_value={
                "status": "success",
                "data": {"result": []},
            }),
            patch.object(agent, "validate_answer", return_value={
                "answer": "테스트 답변",
                "status": "passed",
            }) as validate,
        ):
            result = await agent.run_agent(
                "테스트 질문", use_skills=False
            )

            self.assertEqual(tool.await_count, 1)
            self.assertEqual(chat.await_count, 3)
            self.assertEqual(chat.await_args_list[-1].args[1], [])
            self.assertEqual(result["model_calls"], 3)
            self.assertEqual(result["validation"], "passed")
            self.assertEqual(
                validate.call_args.args[0], "테스트 답변 [S1]"
            )
