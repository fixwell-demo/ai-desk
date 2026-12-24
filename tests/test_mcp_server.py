"""The MCP server, asked by the SDK's client over HTTP and reading through the read-only role."""

import asyncio
import itertools
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import FIXWELL_TOKEN, HARBOURSIDE_TOKEN, MCP_ROLE, role_url
from fastapi import FastAPI
from mcp_support import Call, call_all, mcp_client, serve_mcp
from sqlalchemy import Engine, func, select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from ai_desk.mcp_server import tools
from ai_desk.mcp_server.db import create_reader_engine, jobs
from ai_desk.tenants.constants import FIXWELL_ID

pytestmark = pytest.mark.integration

DATA = Path(__file__).resolve().parents[1] / "src" / "ai_desk" / "data"
FIXWELL = json.loads((DATA / "directory.json").read_text(encoding="utf-8"))
HARBOURSIDE = json.loads((DATA / "tenant_harbourside.json").read_text(encoding="utf-8"))
TENANTS = [(FIXWELL_TOKEN, FIXWELL, HARBOURSIDE), (HARBOURSIDE_TOKEN, HARBOURSIDE, FIXWELL)]
NOT_FOUND = {"found": False}
CATEGORIES = ["plumbing", "electrical", "cleaning", "appliance_repair"]
STATUSES = ["scheduled", "in_progress", "done"]


@pytest.fixture
def server(database_url: str, mcp_db_url: str) -> Iterator[tuple[str, FastAPI]]:
    with serve_mcp(database_url, mcp_db_url) as served:
        yield served


@pytest.fixture
def url(server: tuple[str, FastAPI]) -> str:
    return server[0]


def call(url: str, calls: list[Call], token: str = FIXWELL_TOKEN) -> list[Any]:
    return asyncio.run(call_all(url, calls, token))


def ok(url: str, calls: list[Call], token: str = FIXWELL_TOKEN) -> list[Any]:
    results = call(url, calls, token)
    for result in results:
        assert not result.is_error, result.content
    return [result.structured_content for result in results]


def jobs_of(data: dict[str, Any]) -> list[dict[str, str]]:
    return sorted(data["jobs"], key=lambda job: (job["scheduled_for"], job["id"]))


def masked(customer: dict[str, str], data: dict[str, Any]) -> dict[str, Any]:
    local, domain = customer["email"].split("@")
    return {
        "id": customer["id"],
        "name": customer["name"],
        "email_masked": f"{local[0]}***@{domain}",
        "phone_masked": "***-**" + customer["phone"][-2:],
        "town": customer["address"].split(",")[-1].strip(),
        "open_jobs": sum(
            job["customer_id"] == customer["id"] and job["status"] != "done" for job in data["jobs"]
        ),
    }


def private_values(data: dict[str, Any]) -> list[str]:
    return [
        value
        for customer in data["customers"]
        for value in (customer["email"], customer["phone"], customer["address"].split(",")[0])
    ]


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_five_read_only_tools(url: str, mode: str) -> None:
    async def listed() -> list[Any]:
        async with mcp_client(url, mode=mode) as client:
            return (await client.list_tools()).tools

    found = {tool.name: tool for tool in asyncio.run(listed())}

    assert set(found) == {
        "list_jobs",
        "get_job",
        "find_customers",
        "get_customer",
        "jobs_summary",
    }
    parameters = {
        name: set(tool.input_schema.get("properties", {})) for name, tool in found.items()
    }
    assert parameters == {
        "list_jobs": {"status", "category", "limit"},
        "get_job": {"job_id"},
        "find_customers": {"name_contains", "limit"},
        "get_customer": {"customer_id"},
        "jobs_summary": set(),
    }
    for tool in found.values():
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.idempotent_hint is True
        assert tool.description
        assert tool.output_schema is not None
        published = (tool.name + json.dumps([tool.input_schema, tool.output_schema])).lower()
        for word in ("sql", "tenant", "write", "update", "delete", "token"):
            assert word not in published

    def bounds(tool: str, name: str) -> dict[str, Any]:
        return found[tool].input_schema["properties"][name]

    assert bounds("list_jobs", "limit") | {"minimum": 1, "maximum": 50, "default": 20} == bounds(
        "list_jobs", "limit"
    )
    assert bounds("find_customers", "limit")["maximum"] == 25
    assert bounds("find_customers", "name_contains")["minLength"] == 1
    assert bounds("find_customers", "name_contains")["maxLength"] == 80
    assert bounds("get_job", "job_id")["pattern"] == "^[a-z]{1,8}_[0-9]{1,6}$"
    assert found["find_customers"].input_schema["required"] == ["name_contains"]


@pytest.mark.parametrize(("token", "own", "other"), TENANTS, ids=["fixwell", "harbourside"])
def test_every_tool_tells_what_the_fixtures_say(
    url: str, token: str, own: dict[str, Any], other: dict[str, Any]
) -> None:
    job = own["jobs"][0]
    customer = own["customers"][1]
    [owner] = [c for c in own["customers"] if c["id"] == job["customer_id"]]

    listed, filtered, limited, one, found, person, summary = ok(
        url,
        [
            ("list_jobs", {"limit": 50}),
            ("list_jobs", {"status": "scheduled", "category": "electrical"}),
            ("list_jobs", {"limit": 2}),
            ("get_job", {"job_id": job["id"]}),
            ("find_customers", {"name_contains": customer["name"].upper()[1:-1]}),
            ("get_customer", {"customer_id": customer["id"]}),
            ("jobs_summary", {}),
        ],
        token,
    )

    assert listed == {"jobs": jobs_of(own)}
    assert filtered == {
        "jobs": [
            j for j in jobs_of(own) if (j["status"], j["category"]) == ("scheduled", "electrical")
        ]
    }
    assert limited == {"jobs": jobs_of(own)[:2]}
    owner_shown = masked(owner, own)
    assert one == {
        "found": True,
        "job": job | {"customer_name": owner["name"], "customer_town": owner_shown["town"]},
    }
    assert found == {"customers": [masked(customer, own)]}
    assert person == {
        "found": True,
        "customer": masked(customer, own),
        "jobs": [j for j in jobs_of(own) if j["customer_id"] == customer["id"]],
    }
    assert summary == {
        "total": len(own["jobs"]),
        "by_status": {s: sum(j["status"] == s for j in own["jobs"]) for s in STATUSES},
        "by_category": {c: sum(j["category"] == c for j in own["jobs"]) for c in CATEGORIES},
    }
    everything = json.dumps([listed, one, found, person, summary])
    for value in private_values(own) + private_values(other):
        assert value not in everything


@pytest.mark.parametrize(("token", "own", "other"), TENANTS, ids=["fixwell", "harbourside"])
def test_the_other_tenant_is_not_there(
    url: str, token: str, own: dict[str, Any], other: dict[str, Any]
) -> None:
    job_ids = [job["id"] for job in other["jobs"]]
    customer_ids = [customer["id"] for customer in other["customers"]]

    jobs = ok(url, [("get_job", {"job_id": i}) for i in [*job_ids, "nope_999999"]], token)
    customers = ok(
        url,
        [("get_customer", {"customer_id": i}) for i in [*customer_ids, "nope_999999"]],
        token,
    )
    searches = ok(
        url,
        [("find_customers", {"name_contains": c["name"]}) for c in other["customers"]],
        token,
    )
    listed, summary = ok(url, [("list_jobs", {"limit": 50}), ("jobs_summary", {})], token)

    assert jobs == [NOT_FOUND] * len(jobs)
    assert customers == [NOT_FOUND] * len(customers)
    assert searches == [{"customers": []}] * len(searches)
    assert not {job["id"] for job in listed["jobs"]} & set(job_ids)
    assert summary["total"] == len(own["jobs"])
    assert sum(summary["by_status"].values()) == len(own["jobs"])


def row_counts(engine: Engine) -> list[int]:
    with engine.connect() as connection:
        return [
            connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()  # noqa: S608
            for table in ("tenants", "customers", "jobs")
        ]


HOSTILE = ["'; DROP TABLE customers; --", "%", "_", "\\", "../"]
REFUSED: list[Call] = [
    ("find_customers", {"name_contains": "a" * 10_000}),
    ("find_customers", {"name_contains": ""}),
    ("find_customers", {"name_contains": "a\x00b"}),
    ("find_customers", {"name_contains": "a", "limit": 26}),
    ("find_customers", {}),
    *[("list_jobs", {"limit": limit}) for limit in (0, 51, -1, "all", "5", 2.5)],
    ("list_jobs", {"status": "cancelled"}),
    ("list_jobs", {"category": "' OR 1=1 --"}),
    *[
        ("get_job", {"job_id": value})
        for value in [*HOSTILE, "a" * 10_000, "job_001\x00", "job_001\n", "JOB_001", "job-001", 1]
    ],
    ("get_customer", {"customer_id": "cus_0000001"}),
    ("get_customer", {}),
]


def test_hostile_arguments(url: str, tenants_engine: Engine) -> None:
    before = row_counts(tenants_engine)

    searched = ok(url, [("find_customers", {"name_contains": value}) for value in HOSTILE])
    refused = call(url, REFUSED)

    assert searched == [{"customers": []}] * len(HOSTILE)
    for (name, arguments), result in zip(REFUSED, refused, strict=True):
        assert result.is_error, (name, str(arguments)[:80])
        said = result.content[0].text
        assert "SELECT" not in said
        assert "psycopg" not in said
        assert "a" * 100 not in said
    assert row_counts(tenants_engine) == before


@pytest.mark.parametrize("wildcard", ["%", "_", "\\", "0%_\\"])
def test_wildcards_match_only_themselves(url: str, tenants_engine: Engine, wildcard: str) -> None:
    with tenants_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO customers (id, tenant_id, name, email, phone, address, town) VALUES"
                " ('cus_900', :tenant, :name, 'x@example.com', '555-0199', '1 A St', 'Northbay')"
            ),
            {"tenant": FIXWELL_ID, "name": "Percy 100%_\\ Test"},
        )

    [found] = ok(url, [("find_customers", {"name_contains": wildcard})])

    assert [customer["id"] for customer in found["customers"]] == ["cus_900"]


def test_tokens_never_reach_a_log(url: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    ok(url, [("jobs_summary", {})])
    ok(url, [("jobs_summary", {})], HARBOURSIDE_TOKEN)
    with pytest.raises(Exception):  # noqa: B017 - the client wraps a 401 in a group
        call(url, [("jobs_summary", {})], FIXWELL_TOKEN + "x")

    assert caplog.records
    for token in (FIXWELL_TOKEN, HARBOURSIDE_TOKEN):
        assert token not in caplog.text
        assert not any(token in str(record.__dict__) for record in caplog.records)


def assert_fixed_error(result: Any) -> None:
    assert result.is_error
    assert result.content[0].text.endswith(": " + tools.UNAVAILABLE)


def test_an_unreachable_database_is_a_tool_error(
    database_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    nowhere = role_url("postgresql+psycopg://x:x@127.0.0.1:1/x")

    with serve_mcp(database_url, nowhere) as (url, _):
        first, second = call(url, [("jobs_summary", {}), ("list_jobs", {})])

    assert_fixed_error(first)
    assert_fixed_error(second)
    logged = [r.getMessage() for r in caplog.records if r.name.startswith("ai_desk.mcp_server")]
    assert (
        logged == ["MCP read failed: OperationalError", "MCP tool failed: DatabaseUnavailable"] * 2
    )
    # What the driver itself says: "connection to server at "127.0.0.1", port 1 failed: ..."
    said = caplog.text + first.content[0].text
    for fragment in (
        "port 1",
        "connection to server",
        "Connection refused",
        "psycopg",
        "127.0.0.1",
        "set_config",
        str(FIXWELL_ID),
        MCP_ROLE,
    ):
        assert fragment not in said


def test_a_statement_that_takes_too_long(
    database_url: str,
    mcp_db_url: str,
    tenants_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Shorter than the role's 5 seconds, so that the test need not wait that long.
    with tenants_engine.begin() as connection:
        connection.execute(text(f"ALTER ROLE {MCP_ROLE} SET statement_timeout = '200ms'"))

    with serve_mcp(database_url, mcp_db_url) as (url, app):
        with monkeypatch.context() as patch:
            patch.setattr(tools, "list_jobs_statement", lambda *_: select(func.pg_sleep(3)))
            results = call(url, [("list_jobs", {})] * 4)
        pool = app.state.mcp.reader.engine.pool
        assert pool.checkedout() == 0
        [summary] = ok(url, [("jobs_summary", {})])

    for result in results:
        assert_fixed_error(result)
    assert summary["total"] == len(FIXWELL["jobs"])
    assert "pg_sleep" not in caplog.text


def test_a_tenant_left_on_a_pooled_connection_is_gone_at_the_next_read(mcp_db_url: str) -> None:
    async def reads() -> list[tuple[int, int]]:
        engine = create_reader_engine(mcp_db_url)
        seen: list[tuple[int, int]] = []

        async def read(connection: AsyncConnection) -> None:
            rows = (await connection.execute(select(jobs))).all()
            seen.append(
                ((await connection.execute(select(func.pg_backend_pid()))).scalar_one(), len(rows))
            )

        try:
            async with engine.connect() as connection:
                # What no code of the server does: for the session, not the transaction.
                await connection.execute(
                    select(func.set_config("app.tenant_id", str(FIXWELL_ID), False))
                )
                await read(connection)
                await connection.commit()
            # No step that sets a tenant, on the same connection.
            async with engine.begin() as connection:
                await read(connection)
        finally:
            await engine.dispose()
        return seen

    (first, before), (second, after) = asyncio.run(reads())

    assert first == second
    assert before == len(FIXWELL["jobs"])
    assert after == 0


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_overlapping_requests_keep_to_their_own_company(
    server: tuple[str, FastAPI], monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    url, app = server
    delays = itertools.cycle([0.03, 0.0, 0.05, 0.01, 0.02])
    handle = app.state.mcp.sessions.handle_request
    run = app.state.mcp.reader.run
    at_once = busiest = 0

    # Once between the token and the tool, once between the tool and the database: whatever
    # held the company in one place for all requests would be overwritten at one of them.
    async def slow_handle(*args: Any) -> None:
        await asyncio.sleep(next(delays))
        await handle(*args)

    async def slow_run(*args: Any) -> Any:
        nonlocal at_once, busiest
        at_once += 1
        busiest = max(busiest, at_once)
        try:
            await asyncio.sleep(next(delays))
            return await run(*args)
        finally:
            at_once -= 1

    monkeypatch.setattr(app.state.mcp.sessions, "handle_request", slow_handle)
    monkeypatch.setattr(app.state.mcp.reader, "run", slow_run)

    async def visit(token: str, own: dict[str, Any]) -> None:
        async with mcp_client(url, token, mode) as client:
            for _ in range(2):
                listed = await client.call_tool("list_jobs", {"limit": 50})
                assert listed.structured_content == {"jobs": jobs_of(own)}
                found = await client.call_tool("find_customers", {"name_contains": "a"})
                assert found.structured_content is not None
                assert {c["id"] for c in found.structured_content["customers"]} == {
                    c["id"] for c in own["customers"] if "a" in c["name"].lower()
                }

    async def everyone() -> None:
        await asyncio.gather(*[visit(token, own) for token, own, _ in TENANTS * 6])

    asyncio.run(everyone())

    assert busiest > 3
