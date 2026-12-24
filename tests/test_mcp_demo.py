"""The demo page of the MCP server and the two endpoints behind it."""

import asyncio
import json
import re
import time
from typing import Any, cast

import pytest
from conftest import FIXWELL_TOKEN, HARBOURSIDE_TOKEN, ClientFactory
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from test_mcp_server import FIXWELL, HARBOURSIDE, row_counts

from ai_desk.mcp_server import demo as mcp_demo
from ai_desk.security import MCP_REQUESTS_PER_MINUTE
from ai_desk.triage.limits import LiveSlots, SlidingWindowLimiter

pytestmark = pytest.mark.integration

TOKENS = (FIXWELL_TOKEN, HARBOURSIDE_TOKEN)


@pytest.fixture
def demo(make_client: ClientFactory, mcp_db_url: str) -> TestClient:
    return make_client(
        mcp_db_readonly_url=mcp_db_url,
        mcp_token_fixwell=FIXWELL_TOKEN,
        mcp_token_harbourside=HARBOURSIDE_TOKEN,
        # A deployment that answers to its own name only: the demo's call must use it.
        public_hosts="ai.example.com",
    )


def call(client: TestClient, tool: str, arguments: Any, tenant: str = "fixwell") -> Any:
    return client.post(
        "/api/mcp-demo/call", json={"tenant": tenant, "tool": tool, "arguments": arguments}
    )


@pytest.mark.parametrize(
    ("tool", "arguments", "expected"),
    [
        ("list_jobs", {"status": "done", "limit": 50}, {"job_003", "job_006"}),
        ("get_job", {"job_id": "job_002"}, {"job_002"}),
        ("find_customers", {"name_contains": "velling"}, {"cus_001"}),
        ("get_customer", {"customer_id": "cus_002"}, {"cus_002", "job_002", "job_003"}),
        ("jobs_summary", {}, set[str]()),
    ],
)
def test_call(demo: TestClient, tool: str, arguments: dict[str, Any], expected: set[str]) -> None:
    response = call(demo, tool, arguments)

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"request", "result", "is_error", "duration_ms"}
    assert body["is_error"] is False
    assert body["duration_ms"] >= 0
    assert body["request"]["jsonrpc"] == "2.0"
    assert body["request"]["method"] == "tools/call"
    assert body["request"]["params"]["name"] == tool
    assert body["request"]["params"]["arguments"] == arguments
    shown = json.dumps(body["result"]["structuredContent"])
    assert expected <= set(re.findall(r"(?:job|cus)_\d+", shown))
    for token in TOKENS:
        assert token not in response.text


def test_call_for_the_other_company(demo: TestClient) -> None:
    body = call(demo, "jobs_summary", {}, "harbourside").json()

    assert body["result"]["structuredContent"]["total"] == len(HARBOURSIDE["jobs"])
    assert len(HARBOURSIDE["jobs"]) != len(FIXWELL["jobs"])


@pytest.mark.parametrize(
    "payload",
    [
        {"tenant": "fixwell", "tool": "drop_tables", "arguments": {}},
        {"tenant": "fixwell", "tool": "jobs_summary", "arguments": {"tenant": "harbourside"}},
        {"tenant": "fixwell", "tool": "list_jobs", "arguments": {"limit": 51}},
        {"tenant": "fixwell", "tool": "list_jobs", "arguments": {"limit": "5"}},
        {"tenant": "fixwell", "tool": "get_job", "arguments": {"job_id": "x' OR 1=1"}},
        {"tenant": "fixwell", "tool": "get_job", "arguments": {}},
        {"tenant": "fixwell", "tool": "find_customers", "arguments": {"name_contains": "\x00"}},
        {"tenant": "northwind", "tool": "jobs_summary", "arguments": {}},
        {"tenant": "fixwell", "tool": "jobs_summary", "arguments": {}, "token": "x"},
        {"tenant": "fixwell", "tool": "jobs_summary", "arguments": []},
        {"tool": "jobs_summary", "arguments": {}},
    ],
)
def test_call_is_validated(demo: TestClient, payload: dict[str, Any]) -> None:
    assert demo.post("/api/mcp-demo/call", json=payload).status_code == 422


@pytest.mark.parametrize("path", ["call", "proof"])
def test_the_endpoints_are_guarded_like_the_other_api(demo: TestClient, path: str) -> None:
    url = f"/api/mcp-demo/{path}"

    assert demo.post(url, headers={"Origin": "https://evil.example"}).status_code == 403
    assert demo.post(url, content=b" " * (16 * 1024 + 1)).status_code == 413


REFUSED = {"insert", "update", "delete", "raw_contacts", "triage_log", "create_table"}


def test_proof(demo: TestClient, tenants_engine: Engine) -> None:
    before = row_counts(tenants_engine)

    response = demo.post("/api/mcp-demo/proof")

    assert response.status_code == 200, response.text
    attempts = {attempt["id"]: attempt for attempt in response.json()["attempts"]}
    assert set(attempts) == REFUSED | {"no_company", "other_company", "control"}
    for attempt in attempts.values():
        assert attempt["as_expected"] is True, attempt
        assert attempt["title"]
        assert attempt["statement"]
    for name in REFUSED:
        assert attempts[name]["refused"] is True
        assert attempts[name]["sqlstate"] == "42501"
        assert attempts[name]["condition"] == "insufficient_privilege"
        assert attempts[name]["rows"] is None
    assert attempts["no_company"]["rows"] == 0
    assert attempts["other_company"]["rows"] == 0
    assert attempts["control"]["rows"] == len(FIXWELL["jobs"])
    assert attempts["control"]["refused"] is False
    assert row_counts(tenants_engine) == before
    for token in TOKENS:
        assert token not in response.text
    # The server's own words are not passed on.
    assert "permission denied" not in response.text


def proof_slots(client: TestClient) -> LiveSlots:
    return cast(FastAPI, client.app).state.mcp.proof_slots


def test_proof_takes_nothing(demo: TestClient) -> None:
    assert demo.post("/api/mcp-demo/proof", json={"sql": "SELECT 1"}).status_code == 422
    assert demo.post("/api/mcp-demo/proof", json={}).status_code == 200


def test_proof_runs_two_at_a_time(demo: TestClient) -> None:
    slots = proof_slots(demo)
    assert slots.try_acquire()
    assert slots.try_acquire()

    response = demo.post("/api/mcp-demo/proof")

    assert response.status_code == 503
    assert response.json() == {"detail": "busy"}
    slots.release()
    assert demo.post("/api/mcp-demo/proof").status_code == 200
    assert slots.in_flight == 1


def test_proof_without_a_database(make_client: ClientFactory) -> None:
    client = make_client(
        mcp_db_readonly_url="postgresql+psycopg://ai_desk_mcp:x@127.0.0.1:1/x",
        mcp_token_fixwell=FIXWELL_TOKEN,
    )

    response = client.post("/api/mcp-demo/proof")

    assert response.status_code == 503
    assert response.json() == {"detail": "The database cannot be reached."}
    assert proof_slots(client).in_flight == 0  # pyright: ignore[reportAttributeAccessIssue]


def test_page(demo: TestClient) -> None:
    response = demo.get("/mcp-demo", headers={"Host": "ai.example.com"})

    assert response.status_code == 200
    page = response.text
    assert "Model Context Protocol" in page
    assert "http://ai.example.com/mcp" in page
    assert "claude mcp add --transport http" in page
    for token in TOKENS:
        assert token in page
    assert "public demo credentials" in page
    assert "Fixwell Home Services" in page
    assert "Harbourside Lettings" in page
    assert "not switched on" not in page
    assert "panels below need JavaScript" in page
    assert "<style" not in page
    assert "style=" not in page
    assert re.findall(r"<script[^>]*>", page) == ['<script src="/static/mcp_demo.js" defer>']
    ids = re.findall(r'<(?:select|input)[^>]*\sid="([^"]+)"', page)
    assert len(ids) >= 8
    for control in ids:
        assert f'for="{control}"' in page


def test_landing_page_links_to_it(demo: TestClient) -> None:
    page = demo.get("/").text

    assert 'href="/mcp-demo"' in page
    assert "live: five read-only tools and the permission checks" in page


def test_configured_base_url_is_the_endpoint(make_client: ClientFactory, mcp_db_url: str) -> None:
    # Behind a proxy that ends TLS the request itself says http.
    client = make_client(
        mcp_db_readonly_url=mcp_db_url,
        mcp_token_fixwell=FIXWELL_TOKEN,
        public_base_url="https://ai.example.com",
    )

    page = client.get("/mcp-demo").text

    assert "https://ai.example.com/mcp</code>" in page
    assert "fixwell-desk https://ai.example.com/mcp --header" in page
    assert "http://testserver" not in page


def test_the_demo_call_is_counted_against_the_visitor_behind_the_proxy(
    make_client: ClientFactory, mcp_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = make_client(
        mcp_db_readonly_url=mcp_db_url,
        mcp_token_fixwell=FIXWELL_TOKEN,
        client_ip_header="cf-connecting-ip",
    )
    counted: list[str] = []
    hit = SlidingWindowLimiter.hit

    def noting(limiter: SlidingWindowLimiter, key: str) -> int | None:
        counted.append(key)
        return hit(limiter, key)

    monkeypatch.setattr(SlidingWindowLimiter, "hit", noting)

    response = client.post(
        "/api/mcp-demo/call",
        json={"tenant": "fixwell", "tool": "jobs_summary", "arguments": {}},
        headers={"cf-connecting-ip": "198.51.100.23"},
    )

    assert response.status_code == 200, response.text
    # The page's own POST, then the requests the client makes to /mcp.
    assert len(counted) > 1
    assert set(counted) == {"198.51.100.23"}


def test_script_is_served(demo: TestClient) -> None:
    response = demo.get("/static/mcp_demo.js")

    assert response.status_code == 200
    assert "innerHTML" not in response.text


def warnings_of_the_demo(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == mcp_demo.__name__]


def test_call_over_the_mcp_limit(demo: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    for _ in range(MCP_REQUESTS_PER_MINUTE):
        assert demo.post("/mcp", json={}).status_code == 401

    response = call(demo, "jobs_summary", {})

    assert response.status_code == 429
    assert 0 < int(response.headers["retry-after"]) <= 60
    assert response.json() == {"detail": "Too many requests"}
    [line] = warnings_of_the_demo(caplog)
    assert line == "MCP demo call failed: MCPError (HTTP 429)"


def test_call_that_takes_too_long(
    demo: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def never(*_: Any) -> None:
        await asyncio.sleep(30)

    monkeypatch.setattr(mcp_demo, "CALL_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(cast(FastAPI, demo.app).state.mcp.reader, "run", never)
    started = time.monotonic()

    response = call(demo, "jobs_summary", {})

    assert time.monotonic() - started < 5
    assert response.status_code == 504
    assert response.json() == {"detail": "The MCP server took too long to answer."}
    [line] = warnings_of_the_demo(caplog)
    assert line == "MCP demo call failed: RequestTimeoutError"


def test_call_that_fails_otherwise(
    demo: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def broken(*_: Any) -> None:
        raise RuntimeError("secret detail of the failure")

    monkeypatch.setattr(cast(FastAPI, demo.app).state.mcp.sessions, "handle_request", broken)

    response = call(demo, "jobs_summary", {})

    assert response.status_code == 503
    assert response.json() == {"detail": "The MCP server did not answer. Try again shortly."}
    [line] = warnings_of_the_demo(caplog)
    assert re.fullmatch(r"MCP demo call failed: [A-Za-z]+( \(HTTP 500\))?", line), line
    assert "secret" not in line
