"""신규 사건 단위 구조의 공통 테스트 환경."""

import contextlib
import json
import os
import sqlite3
import tempfile
import unittest

from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname
from unittest.mock import patch

from core import database, init_db


class IsolatedDBTest(unittest.TestCase):

    def setUp(self):
        self.stack = stack = contextlib.ExitStack()
        self.addCleanup(stack.close)

        # 1. 테스트 전용 임시 경로
        self.root = Path(
            stack.enter_context(tempfile.TemporaryDirectory())
        )
        self.db = self.root / "test.db"
        self.file = self.root / "step.json"

        stack.enter_context(patch.dict(os.environ, {
            "NEWS_DB_PATH": str(self.db),
            "PIPELINE_RUN_ID": "test",
            "PIPELINE_RESULT_PATH": str(self.file),
        }))

        # 2. 실제 네트워크 및 AI 모델 호출 차단
        stack.enter_context(patch(
            "urllib.request.urlopen",
            side_effect=AssertionError("외부 네트워크 호출 금지"),
        ))

        stack.enter_context(patch(
            "socket.socket.connect",
            side_effect=AssertionError("외부 네트워크 호출 금지"),
        ))

        # 3. 테스트 DB 이외의 SQLite 접근 차단
        connect = sqlite3.connect

        allowed = {
            str(self.db),
            self.db.as_uri() + "?mode=ro",
            self.db.as_uri() + "?mode=rw",
        }

        initializing = True

        def isolated(path, *args, **kwargs):
            value = str(path)
            permitted = value in allowed

            if initializing and not permitted:
                if value.startswith("file:"):
                    uri = urlsplit(value)

                    if not uri.netloc:
                        candidate = Path(
                            url2pathname(uri.path)
                        ).resolve()

                        permitted = (
                            candidate.is_relative_to(
                                self.root.resolve()
                            )
                            and candidate.name == self.db.name
                        )

            if not permitted:
                raise AssertionError(
                    f"허용되지 않은 DB 접근: {path}"
                )

            conn = connect(path, *args, **kwargs)
            stack.callback(conn.close)
            return conn

        stack.enter_context(patch(
            "sqlite3.connect", isolated
        ))

        # 4. 실제 서비스와 동일한 DB 구조 생성
        try:
            init_db.initialize(self.db)
        finally:
            initializing = False

        self.conn = stack.enter_context(
            database.session(self.db)
        )

    def bind(self, *modules):
        """각 모듈의 DB 경로를 테스트 DB로 연결한다."""

        for module in modules:
            self.stack.enter_context(patch.object(
                module, "DB_PATH", self.db
            ))


    def add_article(
        self,
        language="en",
        title="Test event",
        description="Test event evidence.",
        published_at="Mon, 01 Jun 2026 03:00:00 +0000",
        related=True,
    ):
        """테스트 전용 원본 기사와 관련성 판정을 저장한다."""

        tables = {
            "ar": ("articles", "arabic_relevance"),
            "en": ("english_articles", "english_relevance"),
        }

        article_table, relevance_table = tables[language]

        from uuid import uuid4
        url = f"https://example.invalid/{uuid4().hex}"

        with database.atomic(self.conn):
            cursor = self.conn.execute(f"""
                INSERT INTO {article_table}
                    (title, description, url,
                     published_at, collected_at)
                VALUES (?, ?, ?, ?, ?)
            """, (
                title, description, url,
                published_at, published_at,
            ))

            article_id = cursor.lastrowid

            if language == "ar":
                self.conn.execute(f"""
                    INSERT INTO {relevance_table}
                        (article_id, is_related)
                    VALUES (?, ?)
                """, (article_id, int(related)))
            else:
                self.conn.execute(f"""
                    INSERT INTO {relevance_table}
                        (article_id, is_related, reason)
                    VALUES (?, ?, ?)
                """, (
                    article_id, int(related), "Test fixture"
                ))

        return {
            "id": article_id,
            "language": language,
            "url": url,
            "title": title,
            "description": description,
            "published_at": published_at,
        }

    def add_extracted_event(
        self,
        article,
        source_hash,
        event_index=0,
        title=None,
        evidence=None,
        related_facts=None,
    ):
        """테스트 전용 추출 사건을 저장한다."""

        title = title or article["title"]

        if evidence is None:
            evidence = [article["title"]]

        if related_facts is None:
            related_facts = []

        with database.atomic(self.conn):
            cursor = self.conn.execute("""
                INSERT INTO extracted_news_events
                    (language, article_url, source_hash,
                     event_index, event_title, evidence,
                     related_facts_json, evidence_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                article["language"],
                article["url"],
                source_hash,
                event_index,
                title,
                "\\n".join(evidence),
                json.dumps(related_facts, ensure_ascii=False),
                json.dumps(evidence, ensure_ascii=False),
            ))

            event_id = cursor.lastrowid

        return event_id

    def add_group(self, target_date, title, event_ids=()):
        """테스트 전용 그룹과 사건 연결 정보를 저장한다."""

        with database.atomic(self.conn):
            cursor = self.conn.execute("""
                INSERT INTO news_event_groups
                    (target_date, representative_title)
                VALUES (?, ?)
            """, (target_date, title))

            group_id = cursor.lastrowid

            self.conn.executemany("""
                INSERT INTO news_extracted_event_members
                    (group_id, extracted_event_id)
                VALUES (?, ?)
            """, [
                (group_id, event_id)
                for event_id in event_ids
            ])

        return group_id
