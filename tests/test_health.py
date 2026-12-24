import logging
import time

import pytest
from conftest import UNREACHABLE_DATABASE_URL, ClientFactory
from fastapi.testclient import TestClient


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
    assert "Database check failed" in caplog.text
    assert UNREACHABLE_DATABASE_URL not in caplog.text
