"""The app with its MCP server switched on, and the SDK's client pointed at it."""

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import Any

import httpx2
from conftest import FIXWELL_TOKEN, HARBOURSIDE_TOKEN, build_settings
from e2e.conftest import serve
from fastapi import FastAPI
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from ai_desk.main import create_app


def mcp_app(database_url: str, mcp_db_url: str) -> FastAPI:
    return create_app(
        build_settings(
            database_url=database_url,
            requests_per_minute=1000,
            mcp_db_readonly_url=mcp_db_url,
            mcp_token_fixwell=FIXWELL_TOKEN,
            mcp_token_harbourside=HARBOURSIDE_TOKEN,
        )
    )


@contextmanager
def serve_mcp(database_url: str, mcp_db_url: str) -> Iterator[tuple[str, FastAPI]]:
    app = mcp_app(database_url, mcp_db_url)
    with serve(database_url, None, app=app) as url:
        yield url, app


@asynccontextmanager
async def mcp_client(
    url: str, token: str = FIXWELL_TOKEN, mode: str = "auto"
) -> AsyncIterator[Client]:
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(f"{url}/mcp", http_client=http), mode=mode) as client,
    ):
        yield client


Call = tuple[str, dict[str, Any]]


async def call_all(url: str, calls: list[Call], token: str = FIXWELL_TOKEN) -> list[Any]:
    async with mcp_client(url, token) as client:
        return [await client.call_tool(name, arguments) for name, arguments in calls]
