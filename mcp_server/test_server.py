"""MCP 클라이언트에서 서버의 도구 3개를 호출한다."""

import asyncio
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.config import PROJECT_ROOT

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    # 1. 현재 가상환경의 Python으로 MCP 서버 실행
    server = StdioServerParameters(
        command=sys.executable,
        cwd=PROJECT_ROOT,
        args=["-m", "mcp_server.server"],
    )

    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            # 2. 날짜별 뉴스 조회
            result = await session.call_tool(
                "search_news_by_date",
                {"target_date": "2026-12-21"},
            )
            print("1. 날짜별 뉴스 조회")
            print("성공:", not result.isError)

            # 3. 한국어 브리핑 조회
            result = await session.call_tool(
                "get_daily_briefing",
                {
                    "target_date": "2026-12-21",
                    "min_importance": 4,
                },
            )
            print("\n2. 한국어 브리핑 조회")
            print("성공:", not result.isError)

            # 4. 과거 뉴스 검색
            result = await session.call_tool(
                "search_news_history",
                {
                    "query": "이란과 이스라엘의 군사적 충돌",
                    "top_k": 3,
                },
            )
            print("\n3. 과거 뉴스 검색")
            print("성공:", not result.isError)

            if result.isError:
                print("오류:", result.content)


if __name__ == "__main__":
    asyncio.run(main())
