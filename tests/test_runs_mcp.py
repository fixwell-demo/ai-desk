"""The log of tool calls, filled by the SDK's client through the real /mcp."""

import asyncio
import threading
from collections.abc import Iterator
from typing import Any

import pytest
from conftest import FIXWELL_TOKEN, HARBOURSIDE_TOKEN
from fastapi import FastAPI
from mcp_support import Call, call_all, serve_mcp
from runs_support import NOW, assert_contract
from sqlalchemy import Engine

from ai_desk.mcp_server import demo
from ai_desk.runs.mcp_log import TOOL_NAMES, McpCall, McpLog


def entry(number: int) -> McpCall:
    return McpCall(NOW, "list_jobs", "fixwell", number, False)


def test_the_log_holds_the_last_fifty_newest_first() -> None:
    log = McpLog()
    for number in range(70):
        log.add(entry(number))

    assert [call.duration_ms for call in log.newest()] == list(range(69, 19, -1))


def test_the_log_takes_calls_from_many_threads() -> None:
    log = McpLog()

    def write() -> None:
        for number in range(500):
            log.add(entry(number))
            log.newest()

    threads = [threading.Thread(target=write) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(log.newest()) == 50


def test_the_known_tools_are_the_ones_that_can_be_asked_for() -> None:
    from typing import get_args

    calls = get_args(get_args(demo.DemoCall)[0])
    names = {get_args(call.model_fields["tool"].annotation)[0] for call in calls}

    assert set(TOOL_NAMES) == names


@pytest.fixture
def server(database_url: str, mcp_db_url: str) -> Iterator[tuple[str, FastAPI]]:
    with serve_mcp(database_url, mcp_db_url) as served:
        yield served


def logged(app: FastAPI) -> list[McpCall]:
    return list(app.state.mcp_log.newest())


@pytest.mark.integration
@pytest.mark.parametrize(
    ("token", "company", "customer"),
    [
        (FIXWELL_TOKEN, "fixwell", "cus_001"),
        (HARBOURSIDE_TOKEN, "harbourside", "hcus_001"),
    ],
)
def test_one_entry_for_each_call(
    server: tuple[str, FastAPI], token: str, company: str, customer: str
) -> None:
    url, app = server
    calls: list[Call] = [
        ("list_jobs", {"limit": 2}),
        ("find_customers", {"name_contains": "zzzz-nobody"}),
        ("get_job", {"job_id": "job_999999"}),
        ("get_customer", {"customer_id": customer}),
        ("jobs_summary", {}),
        ("list_jobs", {"limit": "canary-argument"}),
        ("canary_tool", {"x": "canary-argument"}),
    ]

    results = asyncio.run(call_all(url, calls, token))

    seen = [(c.tool, c.company, c.is_error, c.rows, c.found) for c in reversed(logged(app))]
    assert seen == [
        ("list_jobs", company, False, 2, None),
        ("find_customers", company, False, 0, None),
        ("get_job", company, False, None, False),
        ("get_customer", company, False, None, True),
        ("jobs_summary", company, False, None, None),
        ("list_jobs", company, True, None, None),
        ("unknown", company, True, None, None),
    ]
    assert all(c.duration_ms >= 0 and c.at.utcoffset() is not None for c in logged(app))
    held = repr(logged(app))
    assert "canary" not in held and "zzzz" not in held and customer not in held
    job: Any = results[0].structured_content["jobs"][0]
    assert job["id"] not in held and job["description"] not in held


@pytest.mark.integration
def test_the_demo_pages_calls_are_runs(server: tuple[str, FastAPI], runs_engine: Engine) -> None:
    import httpx2

    url, app = server
    body = {"tenant": "harbourside", "tool": "jobs_summary", "arguments": {}}
    httpx2.post(f"{url}/api/mcp-demo/call", json=body, headers={"Origin": url}).raise_for_status()

    response = httpx2.get(f"{url}/demo/runs", params={"skill": "mcp-server"}).json()

    assert_contract(response)
    assert [(run["input"], run["output"], run["result"]) for run in response["runs"]] == [
        ("jobs_summary for harbourside", "summary", "ok")
    ]


@pytest.mark.integration
def test_concurrent_calls_are_all_kept_up_to_fifty(server: tuple[str, FastAPI]) -> None:
    url, app = server

    async def together() -> None:
        calls: list[Call] = [("jobs_summary", {})] * 12
        await asyncio.gather(
            *[call_all(url, calls, token) for token in (FIXWELL_TOKEN, HARBOURSIDE_TOKEN) * 3]
        )

    asyncio.run(together())

    calls = logged(app)
    assert len(calls) == 50
    assert {call.company for call in calls} == {"fixwell", "harbourside"}
    assert not any(call.is_error for call in calls)
