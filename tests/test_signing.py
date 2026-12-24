import json
import logging
from typing import Any

import pytest
from conftest import ClientFactory
from fastapi.testclient import TestClient
from signed import SECRETS, headers, signature

NOW = 1_800_000_000
PATH = "/api/v1/triage"
# Signed and well formed JSON, but not an event: a 422 shows that the signature passed.
BODY = b'{"id": "x"}'
REFUSED = {"detail": "Unauthorized"}


@pytest.fixture
def api(make_client: ClientFactory) -> TestClient:
    return make_client(hmac_secrets=SECRETS, clock=lambda: NOW, requests_per_minute=1000)


def send(api: TestClient, sent: dict[str, str], body: bytes = BODY) -> Any:
    return api.post(PATH, content=body, headers=sent)


def good(body: bytes = BODY, client: str = "automation", at: int = NOW) -> dict[str, str]:
    return headers(client, body, timestamp=at)


@pytest.mark.parametrize("client", list(SECRETS))
def test_a_valid_signature_passes(api: TestClient, client: str) -> None:
    assert send(api, good(client=client)).status_code == 422


@pytest.mark.parametrize("skew", [-300, 300])
def test_the_edge_of_the_window_passes(api: TestClient, skew: int) -> None:
    assert send(api, good(at=NOW + skew)).status_code == 422


def without(name: str) -> dict[str, str]:
    sent = good()
    del sent[name]
    return sent


def with_timestamp(value: str) -> dict[str, str]:
    signed = signature(SECRETS["automation"], value, BODY)
    return good() | {"X-Fixwell-Timestamp": value, "X-Fixwell-Signature": signed}


def mac() -> str:
    return good()["X-Fixwell-Signature"].removeprefix("sha256=")


FAILURES = {
    "no client": lambda: without("X-Fixwell-Client"),
    "no timestamp": lambda: without("X-Fixwell-Timestamp"),
    "no signature": lambda: without("X-Fixwell-Signature"),
    "unknown client": lambda: good() | {"X-Fixwell-Client": "website"},
    "old": lambda: good(at=NOW - 301),
    "ahead": lambda: good(at=NOW + 301),
    "not a number": lambda: with_timestamp("soon"),
    "a fraction": lambda: with_timestamp(f"{NOW}.0"),
    "signed number": lambda: with_timestamp(f"+{NOW}"),
    "endless number": lambda: with_timestamp("9" * 5000),
    "other body": lambda: good(body=b'{"id": "y"}'),
    "other timestamp": lambda: good() | {"X-Fixwell-Timestamp": str(NOW - 1)},
    "other secret": lambda: good(client="ops-app") | {"X-Fixwell-Client": "automation"},
    "uppercase hex": lambda: good() | {"X-Fixwell-Signature": f"sha256={mac().upper()}"},
    "no prefix": lambda: good() | {"X-Fixwell-Signature": mac()},
}


@pytest.mark.parametrize("case", list(FAILURES))
def test_every_failure_looks_the_same(
    api: TestClient, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    sent = FAILURES[case]()
    caplog.set_level(logging.DEBUG)

    response = send(api, sent)

    assert (response.status_code, response.json()) == (401, REFUSED)
    assert "Signed request refused" in caplog.text
    secrets = [*SECRETS.values(), sent.get("X-Fixwell-Signature", "").removeprefix("sha256=")]
    for secret in filter(None, secrets):
        assert secret not in caplog.text
    assert '"id"' not in caplog.text


def test_a_non_ascii_signature_is_refused(api: TestClient) -> None:
    sent: dict[str, Any] = good() | {"X-Fixwell-Signature": "sha256=é".encode("latin-1")}

    assert send(api, sent).status_code == 401


def test_a_client_without_a_secret_is_refused(make_client: ClientFactory) -> None:
    api = make_client(hmac_secrets={"ops-app": SECRETS["ops-app"]}, clock=lambda: NOW)

    response = send(api, good(client="automation"))

    assert (response.status_code, response.json()) == (401, REFUSED)


def test_the_raw_bytes_are_signed(api: TestClient) -> None:
    compact = json.dumps(json.loads(BODY), separators=(",", ":")).encode()
    assert compact != BODY

    assert send(api, good(body=compact)).status_code == 401


def test_a_get_is_signed_over_the_empty_body(api: TestClient) -> None:
    def get(signed_over: bytes) -> int:
        sent = good(body=signed_over, client="automation")
        return api.request("GET", "/api/v1/approvals", content=b"ignored", headers=sent).status_code

    # 403: the signature passed, and this client may not read the queue.
    assert get(b"") == 403
    assert get(b"ignored") == 401


def test_signing_does_not_get_past_the_origin_check(api: TestClient) -> None:
    response = send(api, good() | {"Origin": "https://elsewhere.example"})

    assert response.status_code == 403


def test_signed_requests_are_rate_limited(make_client: ClientFactory) -> None:
    api = make_client(hmac_secrets=SECRETS, clock=lambda: NOW, requests_per_minute=1)

    assert send(api, good()).status_code == 422
    assert send(api, good()).status_code == 429
