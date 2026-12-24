"""Who gets through to /mcp: configuration, tokens and the guards. No database is needed."""

from typing import Any

import pytest
from conftest import FIXWELL_TOKEN, HARBOURSIDE_TOKEN, ClientFactory
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_security_headers import EXPECTED

from ai_desk.config import Settings

UNREACHABLE_ROLE = "postgresql+psycopg://ai_desk_mcp:x@127.0.0.1:1/x"
CONFIGURED = {
    "mcp_db_readonly_url": UNREACHABLE_ROLE,
    "mcp_token_fixwell": FIXWELL_TOKEN,
    "mcp_token_harbourside": HARBOURSIDE_TOKEN,
}
HMAC_SECRET = "test-only-hmac-secret-automation-00000"  # noqa: S105
PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
MCP_HEADERS = {
    "Host": "localhost",
    "Accept": "application/json, text/event-stream",
}
AUTHORIZED = MCP_HEADERS | {"Authorization": f"Bearer {FIXWELL_TOKEN}"}


def post(client: TestClient, headers: Any = None, **kwargs: Any) -> Any:
    sent: dict[str, Any] = {"json": PING} | kwargs
    response = client.post("/mcp", headers=AUTHORIZED if headers is None else headers, **sent)
    for name, value in EXPECTED.items():
        assert response.headers[name] == value
    return response


@pytest.fixture
def mcp(make_client: ClientFactory) -> TestClient:
    return make_client(hmac_secrets={"automation": HMAC_SECRET}, **CONFIGURED)


def test_a_token_gets_through(mcp: TestClient) -> None:
    response = post(mcp)

    assert response.status_code == 200
    assert response.json() == {"jsonrpc": "2.0", "id": 1, "result": {}}


def test_the_scheme_is_not_case_sensitive(mcp: TestClient) -> None:
    headers = MCP_HEADERS | {"Authorization": f"bearer {HARBOURSIDE_TOKEN}"}

    assert post(mcp, headers).status_code == 200


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "",
        "Bearer",
        "Bearer ",
        "Bearer wrong-token-of-the-same-length-00",
        f"Bearer {FIXWELL_TOKEN[:-1]}",
        f"Bearer {FIXWELL_TOKEN}x",
        f"Bearer {FIXWELL_TOKEN} ",
        f"Bearer  {FIXWELL_TOKEN}",
        f"Basic {FIXWELL_TOKEN}",
        FIXWELL_TOKEN,
        f"Bearer {HMAC_SECRET}",
        "Bearer caf\xe9",
    ],
)
def test_anything_else_is_unauthorized(mcp: TestClient, authorization: str | None) -> None:
    headers: list[tuple[str, str | bytes]] = list(MCP_HEADERS.items())
    if authorization is not None:
        headers.append(("Authorization", authorization.encode("latin-1")))

    response = post(mcp, headers)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == {"error": "Unauthorized"}


def test_two_authorization_headers_are_refused(mcp: TestClient) -> None:
    headers = [*AUTHORIZED.items(), ("Authorization", f"Bearer {HARBOURSIDE_TOKEN}")]

    assert post(mcp, headers).status_code == 401


def test_a_token_in_the_address_counts_for_nothing(mcp: TestClient) -> None:
    response = mcp.post(f"/mcp?access_token={FIXWELL_TOKEN}", headers=MCP_HEADERS, json=PING)

    assert response.status_code == 401


@pytest.mark.parametrize(
    "missing",
    [
        ["mcp_db_readonly_url"],
        ["mcp_token_fixwell", "mcp_token_harbourside"],
        list(CONFIGURED),
    ],
)
def test_not_configured(make_client: ClientFactory, missing: list[str]) -> None:
    client = make_client(**{k: v for k, v in CONFIGURED.items() if k not in missing})

    for response in (post(client), client.get("/mcp")):
        assert response.status_code == 503
        assert response.json() == {"detail": "The MCP server is not switched on."}
    page = client.get("/mcp-demo")
    assert page.status_code == 200
    assert "not switched on" in page.text
    assert FIXWELL_TOKEN not in page.text
    assert HARBOURSIDE_TOKEN not in page.text
    assert client.post("/api/mcp-demo/proof").status_code == 503
    call = {"tenant": "fixwell", "tool": "jobs_summary", "arguments": {}}
    assert client.post("/api/mcp-demo/call", json=call).status_code == 503


def test_one_token_is_enough(make_client: ClientFactory) -> None:
    client = make_client(mcp_db_readonly_url=UNREACHABLE_ROLE, mcp_token_fixwell=FIXWELL_TOKEN)

    assert post(client).status_code == 200
    headers = MCP_HEADERS | {"Authorization": f"Bearer {HARBOURSIDE_TOKEN}"}
    assert post(client, headers).status_code == 401
    call = {"tenant": "harbourside", "tool": "jobs_summary", "arguments": {}}
    assert client.post("/api/mcp-demo/call", json=call).status_code == 503


def settings(**values: str) -> Settings:
    return Settings(database_url="postgresql+psycopg://x:x@127.0.0.1:1/x", **values)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    "values",
    [
        {"mcp_token_fixwell": "too-short-secret-value"},
        {"mcp_token_harbourside": "has a space in it, which no header takes"},
        {"mcp_token_fixwell": FIXWELL_TOKEN, "mcp_token_harbourside": FIXWELL_TOKEN},
    ],
)
def test_bad_tokens_stop_the_start_and_are_not_printed(values: dict[str, str]) -> None:
    with pytest.raises(ValidationError) as raised:
        settings(**values)

    for value in values.values():
        assert value not in str(raised.value)


def test_empty_means_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("MCP_TOKEN_FIXWELL", "MCP_TOKEN_HARBOURSIDE", "PUBLIC_HOSTS"):
        monkeypatch.setenv(name, "")

    loaded = settings()

    assert loaded.mcp_token_fixwell is None
    assert loaded.mcp_token_harbourside is None
    assert loaded.public_host_list == ["localhost", "127.0.0.1"]


def test_public_hosts_are_split(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBLIC_HOSTS", " ai.example.com , localhost:8600,")

    assert settings().public_host_list == ["ai.example.com", "localhost:8600"]


@pytest.mark.parametrize("value", [" , ", "http://ai.example.com", "*", "a.example.com/x"])
def test_public_hosts_are_host_names(value: str) -> None:
    with pytest.raises(ValidationError):
        settings(public_hosts=value)


@pytest.mark.parametrize(
    "origin", ["https://evil.example", "null", "http://localhost.evil.example", "http://[x"]
)
def test_a_request_from_another_site_is_refused(mcp: TestClient, origin: str) -> None:
    response = post(mcp, AUTHORIZED | {"Origin": origin})

    assert response.status_code == 403


def test_its_own_origin_is_fine(mcp: TestClient) -> None:
    assert post(mcp, AUTHORIZED | {"Origin": "http://localhost"}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example", "localhost.evil.example", "testserver"])
def test_a_host_that_is_not_listed_is_refused(mcp: TestClient, host: str) -> None:
    # Also as its own origin, which is what a rebound name looks like.
    headers = AUTHORIZED | {"Host": host, "Origin": f"http://{host}"}

    assert post(mcp, headers).status_code == 421


@pytest.mark.parametrize("host", ["localhost:8600", "127.0.0.1", "LOCALHOST"])
def test_listed_hosts_with_any_port(mcp: TestClient, host: str) -> None:
    assert post(mcp, AUTHORIZED | {"Host": host}).status_code == 200


def test_a_configured_public_host(make_client: ClientFactory) -> None:
    client = make_client(public_hosts="ai.example.com", **CONFIGURED)
    headers = AUTHORIZED | {"Host": "ai.example.com", "Origin": "https://ai.example.com"}

    assert post(client, headers).status_code == 200
    assert post(client).status_code == 421


def test_body_cap(mcp: TestClient) -> None:
    large = b" " * (64 * 1024 + 1)

    assert post(mcp, json=None, content=large).status_code == 413
    assert post(mcp, AUTHORIZED, json=None, content=iter([large])).status_code == 413


def test_a_body_under_the_cap_is_read(mcp: TestClient) -> None:
    ping = PING | {"params": {"_meta": {"padding": "a" * 30_000}}}
    headers = AUTHORIZED | {"Content-Type": "application/json"}

    assert post(mcp, headers, json=ping).status_code == 200


def test_its_own_rate_limit(mcp: TestClient) -> None:
    for _ in range(120):
        assert post(mcp, MCP_HEADERS).status_code == 401

    refused = post(mcp)

    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) > 0
    assert mcp.post("/api/triage", json={}).status_code == 422


def test_the_other_limit_does_not_count_here(make_client: ClientFactory) -> None:
    client = make_client(requests_per_minute=1, **CONFIGURED)
    client.post("/api/triage", json={})

    assert client.post("/api/triage", json={}).status_code == 429
    assert post(client).status_code == 200
