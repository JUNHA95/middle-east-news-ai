"""AI 모델과 MCP 서버를 연결하기 위한 공통 클라이언트."""

import sys
from contextlib import asynccontextmanager

from core.config import PROJECT_ROOT

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import AnyUrl


# 1. MCP 서버 연결 및 종료
@asynccontextmanager
async def connect():

    server = StdioServerParameters(
        command=sys.executable,
        cwd=PROJECT_ROOT,
        args=[
            "-X", "utf8",
            "-B",
            "-m", "mcp_server.server",
        ],
    )

    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:

            await session.initialize()

            yield session


# 2. 사용 가능한 Tool 목록 조회
async def list_tools(session):

    tools = []
    cursor = None

    while True:

        result = await session.list_tools(cursor=cursor)

        tools.extend(result.tools)

        cursor = result.nextCursor

        if not cursor:
            return tools


# 3. 사용 가능한 Resource 목록 조회
async def list_resources(session):

    resources = []
    cursor = None

    while True:

        result = await session.list_resources(cursor=cursor)

        resources.extend(result.resources)

        cursor = result.nextCursor

        if not cursor:
            return resources


# 4. 지정된 Tool 실행
async def call_tool(session, name, arguments):

    result = await session.call_tool(
        name,
        arguments,
    )

    return result.model_dump(
        mode="json",
        exclude_none=True,
    )


# 5. 지정된 Resource 읽기
async def read_resource(session, uri):

    result = await session.read_resource(
        AnyUrl(uri)
    )

    return result.model_dump(
        mode="json",
        exclude_none=True,
    )
