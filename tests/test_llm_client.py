"""LangChain 호출을 모의 처리해 기존 요청 옵션, 응답 형식과 오류 전달이 유지되는지 확인한다."""
import unittest
import json
import httpx
import ollama

from types import SimpleNamespace
from unittest.mock import patch

from core.config import RELEVANCE_MODEL
from core.llm_client import invoke_chat
from processing.classify_english import OLLAMA_URL


class TestLLMClient(unittest.TestCase):

    def payload(self):
        return {
            "model": RELEVANCE_MODEL,
            "stream": False,
            "think": False,
            "format": "json",
            "options": {"temperature": 0},
            "messages": [
                {"role": "system", "content": "Test rules"},
                {"role": "user", "content": "Test input"},
            ],
        }

    @patch("core.llm_client.ChatOllama")
    def test_options_and_response(self, mock):
        mock.return_value.invoke.return_value = SimpleNamespace(
            content='{"ok": true}'
        )

        result = invoke_chat(
            self.payload(), url=OLLAMA_URL, timeout=10
        )

        kwargs = mock.call_args.kwargs

        self.assertEqual(kwargs["model"], RELEVANCE_MODEL)
        self.assertFalse(kwargs["reasoning"])
        self.assertEqual(kwargs["temperature"], 0)
        self.assertEqual(kwargs["format"], "json")
        self.assertEqual(kwargs["client_kwargs"]["timeout"], 10)

        messages = mock.return_value.invoke.call_args.args[0]

        self.assertEqual(messages[0].content, "Test rules")
        self.assertEqual(messages[1].content, "Test input")
        self.assertEqual(
            json.loads(result["message"]["content"]),
            {"ok": True},
        )

    @patch("core.llm_client.ChatOllama")
    def test_schema(self, mock):
        payload = self.payload()
        schema = {
            "type": "object",
            "properties": {"ok": {"type": "boolean"}},
            "required": ["ok"],
        }

        payload["format"] = schema
        mock.return_value.invoke.return_value = SimpleNamespace(
            content='{"ok": true}'
        )

        invoke_chat(payload, url=OLLAMA_URL, timeout=10)

        self.assertEqual(mock.call_args.kwargs["format"], schema)

    @patch("core.llm_client.ChatOllama")
    def test_unspecified_reasoning(self, mock):
        payload = self.payload()
        del payload["think"]

        mock.return_value.invoke.return_value = SimpleNamespace(
            content="{}"
        )

        invoke_chat(payload, url=OLLAMA_URL, timeout=10)

        self.assertNotIn("reasoning", mock.call_args.kwargs)

    @patch("core.llm_client.ChatOllama")
    def test_model_errors(self, mock):
        errors = [
            httpx.ConnectError("test"),
            httpx.ReadTimeout("test"),
            ollama.ResponseError("test", 500),
        ]

        for error in errors:
            with self.subTest(error=type(error).__name__):
                mock.return_value.invoke.side_effect = error

                with self.assertRaises(type(error)):
                    invoke_chat(
                        self.payload(), url=OLLAMA_URL, timeout=1
                    )

    @patch("core.llm_client.ChatOllama")
    def test_unknown_options(self, mock):
        payload = self.payload()
        payload["unsupported"] = True

        with self.assertRaises(ValueError):
            invoke_chat(payload, url=OLLAMA_URL, timeout=1)

        mock.assert_not_called()

    @patch("core.llm_client.ChatOllama")
    def test_invalid_content(self, mock):
        mock.return_value.invoke.return_value = SimpleNamespace(
            content=None
        )

        with self.assertRaises(ValueError):
            invoke_chat(
                self.payload(), url=OLLAMA_URL, timeout=1
            )

    def test_http_network_guard(self):
        with patch.object(
            httpx.Client,
            "send",
            side_effect=httpx.ConnectError("blocked"),
        ) as blocked:
            with self.assertRaises(httpx.ConnectError):
                invoke_chat(
                    self.payload(), url=OLLAMA_URL, timeout=1
                )

            self.assertTrue(blocked.called)
