import asyncio
import logging
import time
from typing import cast

import pytest
from conftest import UNREACHABLE_DATABASE_URL, ClientFactory
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from ai_desk import db


def test_healthz_ok(client: TestClient) -> None:
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.integration
def test_readyz_ok(make_client: ClientFactory, database_url: str) -> None:
    response = make_client(database_url=database_url).get("/readyz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_readyz_reports_database_down(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    started = time.monotonic()
    with caplog.at_level(logging.WARNING):
        response = client.get("/readyz")

    assert time.monotonic() - started < 5
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "database": "down"}
    assert UNREACHABLE_DATABASE_URL not in response.text
    # Exact message: driver errors carry host and port, never the URL itself.
    assert [record.getMessage() for record in caplog.records if record.name == "ai_desk.db"] == [
        "Database check failed: OperationalError"
    ]
    assert UNREACHABLE_DATABASE_URL not in caplog.text


class _StubbornConnection:
    """Hangs, and keeps hanging for a while after it is cancelled."""

    async def __aenter__(self) -> None:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            await asyncio.sleep(2)
            raise

    async def __aexit__(self, *exc_info: object) -> None:
        return None


class _StubbornEngine:
    def connect(self) -> _StubbornConnection:
        return _StubbornConnection()


def test_check_database_answers_at_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(db, "CHECK_TIMEOUT_SECONDS", 0.2)

    async def timed_check() -> tuple[bool, float]:
        started = time.monotonic()
        result = await db.check_database(cast(AsyncEngine, _StubbornEngine()))
        return result, time.monotonic() - started

    result, elapsed = asyncio.run(timed_check())

    assert result is False
    assert elapsed < 1
