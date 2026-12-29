"""실제 서비스 호출 없이 임베딩 요청 형식, 유사도 계산 및 공통 함수 연결을 확인한다."""
import ast
import inspect
import math
import unittest
from unittest.mock import patch

import requests

from search import embedding, similarity


class SharedVectors(unittest.TestCase):
    def test_request_and_first_vector(self):
        text = "أخبار\nNews — 뉴스"
        first = [0.25, -0.75]
        with patch.object(embedding.requests, "post") as post:
            response = post.return_value
            response.json.return_value = {"embeddings": [first, [1.0]]}
            self.assertIs(embedding.embed_text(text), first)
            post.assert_called_once_with(
                "http://localhost:11434/api/embed",
                json={"model": "bge-m3", "input": text}, timeout=120,
            )
            response.raise_for_status.assert_called_once_with()
            response.json.assert_called_once_with()

    def test_http_failure(self):
        with patch.object(embedding.requests, "post") as post:
            response = post.return_value
            response.raise_for_status.side_effect = requests.HTTPError("failed")
            with self.assertRaises(requests.HTTPError):
                embedding.embed_text("sample")
            response.json.assert_not_called()

    def test_timeout(self):
        error = requests.Timeout("timeout")
        with patch.object(embedding.requests, "post", side_effect=error):
            with self.assertRaises(requests.Timeout) as raised:
                embedding.embed_text("sample")
        self.assertIs(raised.exception, error)

    def test_invalid_json(self):
        with patch.object(embedding.requests, "post") as post:
            post.return_value.json.side_effect = ValueError("invalid JSON")
            with self.assertRaisesRegex(ValueError, "invalid JSON"):
                embedding.embed_text("sample")

    def test_response_shape(self):
        for body, expected in [({}, KeyError), ({"embeddings": []}, IndexError),
                               ({"embeddings": None}, TypeError), (None, TypeError)]:
            with self.subTest(body=body), patch.object(embedding.requests, "post") as post:
                post.return_value.json.return_value = body
                with self.assertRaises(expected):
                    embedding.embed_text("sample")

    def test_cosine(self):
        for a, b, expected in [([1, 2], [3, 4], 11 / math.sqrt(125)),
                               ([3, 4], [3, 4], 1.0), ([1, 0], [0, 1], 0.0),
                               ([1], [-1], -1.0)]:
            with self.subTest(a=a, b=b):
                self.assertAlmostEqual(similarity.cosine_similarity(a, b), expected)

    def test_zero_and_empty(self):
        for a, b in [([], []), ([0], [1]), ([1], [0]), ([0], [0])]:
            self.assertEqual(similarity.cosine_similarity(a, b), 0.0)

    def test_dimension_mismatch(self):
        with self.assertRaisesRegex(ValueError, "차원이 일치하지 않습니다"):
            similarity.cosine_similarity([0], [])

    def test_shared_dependencies(self):
        for module, dependencies in [
            (embedding, {"requests", "core.config", "math"}),
            (similarity, {"math"}),
        ]:
            tree = ast.parse(inspect.getsource(module))
            imports = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
            imports.update(a.name for n in ast.walk(tree) if isinstance(n, ast.Import)
                           for a in n.names)
            self.assertEqual(imports, dependencies)

    def test_consumer_bindings(self):
        from grouping import common
        from processing import process_event_units
        from search import index_events, search_history
        from legacy.search import embed_articles_v2, retrieve_articles_v2
        for module in (common, process_event_units, index_events,
                       search_history, embed_articles_v2):
            self.assertIs(module.embed_text, embedding.embed_text)
        for module in (common, search_history, retrieve_articles_v2):
            self.assertIs(module.cosine_similarity, similarity.cosine_similarity)
        self.assertIsNot(retrieve_articles_v2.embed_query, embedding.embed_text)

    def test_legacy_retrieval(self):
        from legacy.search import retrieve_articles_v2 as reader
        rows = [("a.md", "a", "[0, 1]"), ("b.md", "b", "[1, 0]")]
        with patch.object(reader, "load_articles", return_value=rows), \
                patch.object(reader, "embed_query", return_value=[1, 0]) as query:
            result = reader.retrieve("sample", top_k=1)
        query.assert_called_once_with("sample")
        self.assertEqual(result, [{"filename": "b.md", "content": "b", "similarity": 1.0}])
