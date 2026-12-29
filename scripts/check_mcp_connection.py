"""실제 MCP 서버의 네 가지 조회 도구와 DB 읽기 전용 동작을 검증한다."""

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import database
from core.config import PROJECT_ROOT, DB_PATH, MIN_IMPORTANCE
from search.search_history import load_indexed_events
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def digest():
    return hashlib.sha256(DB_PATH.read_bytes()).hexdigest()


def unpack(result):
    if result.isError:
        raise RuntimeError(str(result.content))

    data = result.structuredContent

    if data is not None:
        if isinstance(data, dict) and "result" in data:
            return data["result"]
        return data

    items = [
        json.loads(item.text)
        for item in result.content
        if item.type == "text"
    ]

    if len(items) == 1:
        return items[0]

    return items


async def main():
    before = digest()

    # 실제 검색 가능한 사건에서 검증 입력을 선정한다.
    with database.session(DB_PATH, read_only=True) as conn:
        events = load_indexed_events(
            conn,
            min_importance=MIN_IMPORTANCE,
            include_details=True,
        )

    assert events, "검색 가능한 사건이 없습니다."

    selected = events[0]
    group_id, target_date, title = selected[:3]

    print("DB:", DB_PATH)
    print("Target date:", target_date)
    print("Selected event:", group_id)

    server = StdioServerParameters(
        command=sys.executable,
        cwd=PROJECT_ROOT,
        args=["-m", "mcp_server.server"],
        env={
            **os.environ,
            "NEWS_DB_PATH": str(DB_PATH),
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
        },
    )

    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            print("[PASS] MCP connection")

            tools = await session.list_tools()
            names = {tool.name for tool in tools.tools}

            assert names == {
                "search_news_by_date",
                "get_daily_briefing",
                "search_news_history",
                "get_event_details",
            }

            print("[PASS] Four MCP tools")

            articles = unpack(await session.call_tool(
                "search_news_by_date",
                {"target_date": target_date},
            ))

            if isinstance(articles, dict):
                articles = [articles]

            assert articles
            assert all(
                a["published_date"] == target_date
                and a["title"]
                and a["url"]
                for a in articles
            )

            print("[PASS] Article search:", len(articles))

            briefing = unpack(await session.call_tool(
                "get_daily_briefing",
                {
                    "target_date": target_date,
                    "min_importance": MIN_IMPORTANCE,
                },
            ))

            if isinstance(briefing, dict):
                briefing = [briefing]

            assert briefing
            assert all(
                e["date"] == target_date
                and e["importance"] >= MIN_IMPORTANCE
                and e["summary"]
                and e["sources"]
                for e in briefing
            )

            print("[PASS] Daily briefing:", len(briefing))

            history = unpack(await session.call_tool(
                "search_news_history",
                {
                    "query": title,
                    "start_date": target_date,
                    "end_date": target_date,
                    "top_k": 3,
                },
            ))

            if isinstance(history, dict):
                history = [history]

            assert history
            assert len(history) <= 3
            assert all(
                e["date"] == target_date
                and e["summary"]
                and e["sources"]
                and -1.000001 <= e["score"] <= 1.000001
                for e in history
            )

            scores = [e["score"] for e in history]
            assert scores == sorted(scores, reverse=True)

            print("[PASS] Semantic search:", len(history))

            # 실제 검색 결과에서 반환된 사건 ID를 사용한다.
            selected_id = history[0]["group_id"]

            details = unpack(await session.call_tool(
                "get_event_details",
                {"group_id": selected_id},
            ))

            assert details["found"] is True
            assert details["group_id"] == selected_id
            assert details["is_valid"] is True
            assert details["summary"]
            assert details["articles"]
            assert all(
                a["url"] and a["evidence"]
                for a in details["articles"]
            )

            print("[PASS] Event details:", selected_id)
            print("[PASS] RSS evidence")

    assert digest() == before
    print("[PASS] Database unchanged")
    print("[PASS] All MCP checks completed")


if __name__ == "__main__":
    asyncio.run(main())
