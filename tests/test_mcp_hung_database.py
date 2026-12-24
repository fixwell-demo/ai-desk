"""A database that takes the connection and then stops answering."""

import asyncio
import logging
import time
from collections.abc import Callable

import httpx2
import pytest
from mcp_support import call_all, serve_mcp
from mute_proxy import MuteProxy, mute_proxy

from ai_desk.mcp_server import db, demo, tools

pytestmark = pytest.mark.integration

DEADLINE = 0.5
# Far under the minutes a silent socket lives, and over the deadline by a wide margin.
PROMPT = DEADLINE + 3


def wait_until(condition: Callable[[], bool], seconds: float) -> None:
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "it did not happen"
        time.sleep(0.05)


def silence_at_once(proxy: MuteProxy) -> None:
    # The pooled connection stops answering: the next read hangs at its pre-ping.
    proxy.mute = True


def silence_at_the_statement(proxy: MuteProxy) -> None:
    # The read hangs half way, its connection taken from the pool.
    proxy.mute_on = b"FROM mcp."


@pytest.mark.parametrize("silence", [silence_at_once, silence_at_the_statement])
def test_a_silent_database_ends_at_the_deadline(
    database_url: str,
    mcp_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    silence: Callable[[MuteProxy], None],
) -> None:
    monkeypatch.setattr(db, "READ_DEADLINE_SECONDS", DEADLINE)
    with mute_proxy(mcp_db_url) as (proxy, through), serve_mcp(database_url, through) as served:
        url, app = served
        pool = app.state.mcp.reader.engine.pool
        [before] = asyncio.run(call_all(url, [("jobs_summary", {})]))
        assert not before.is_error
        silence(proxy)

        started = time.monotonic()
        [hung] = asyncio.run(call_all(url, [("jobs_summary", {})]))

        assert time.monotonic() - started < PROMPT
        assert hung.is_error
        assert hung.content[0].text.endswith(": " + tools.UNAVAILABLE)
        # The driver gives up on a cancellation nobody answers after some ten seconds.
        wait_until(lambda: pool.checkedout() == 0, 20)
        proxy.mute, proxy.mute_on = False, None
        results = asyncio.run(call_all(url, [("jobs_summary", {})] * 4))

    assert not any(result.is_error for result in results)


def test_a_proof_on_a_silent_database(
    database_url: str, mcp_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(demo, "PROOF_DEADLINE_SECONDS", DEADLINE)
    with mute_proxy(mcp_db_url) as (proxy, through), serve_mcp(database_url, through) as served:
        url, app = served
        service = app.state.mcp
        silence_at_the_statement(proxy)

        def proof() -> httpx2.Response:
            return httpx2.post(f"{url}/api/mcp-demo/proof", timeout=30, trust_env=False)

        started = time.monotonic()
        response = proof()

        assert time.monotonic() - started < PROMPT
        assert response.status_code == 503
        assert response.json() == {"detail": "The database cannot be reached."}
        assert service.proof_slots.in_flight == 0
        wait_until(lambda: service.reader.engine.pool.checkedout() == 0, 20)
        proxy.mute_on = None
        assert proof().status_code == 200


def test_the_deadlines_leave_room_for_the_statement_timeout() -> None:
    # The role's own limit is 5 seconds: the server's refusal must be able to arrive first.
    assert db.READ_DEADLINE_SECONDS > 5
    assert demo.PROOF_DEADLINE_SECONDS > 5
    assert demo.CALL_TIMEOUT_SECONDS > db.READ_DEADLINE_SECONDS


def test_an_abandoned_read_is_logged_by_type_only(
    database_url: str,
    mcp_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(db, "READ_DEADLINE_SECONDS", DEADLINE)
    with mute_proxy(mcp_db_url) as (proxy, through), serve_mcp(database_url, through) as served:
        url, app = served
        silence_at_the_statement(proxy)
        asyncio.run(call_all(url, [("jobs_summary", {})]))
        wait_until(lambda: app.state.mcp.reader.engine.pool.checkedout() == 0, 20)

    ours = [r for r in caplog.records if r.name == db.__name__ and r.levelno >= logging.WARNING]
    assert [r.getMessage() for r in ours] == ["MCP read failed: TimeoutError"]
    assert "set_config" not in caplog.text
