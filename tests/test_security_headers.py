import pytest
from conftest import ClientFactory
from fastapi import FastAPI
from fastapi.testclient import TestClient

EXPECTED = {
    "x-robots-tag": "noindex, nofollow, noarchive",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "content-security-policy": (
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "permissions-policy": "camera=(), geolocation=(), microphone=()",
}
HSTS = "max-age=31536000; includeSubDomains"


@pytest.mark.parametrize(
    "path",
    ["/", "/triage", "/extract", "/evals", "/approvals", "/mcp-demo", "/healthz", "/no-such-page"],
)
def test_security_headers_on_every_response(client: TestClient, path: str) -> None:
    response = client.get(path)

    for name, value in EXPECTED.items():
        assert response.headers[name] == value
    assert "strict-transport-security" not in response.headers


@pytest.mark.parametrize(
    "path",
    ["/", "/triage", "/extract", "/evals", "/approvals", "/mcp-demo", "/healthz", "/no-such-page"],
)
def test_hsts_in_production(make_client: ClientFactory, path: str) -> None:
    response = make_client(environment="production").get(path)

    assert response.headers["strict-transport-security"] == HSTS


def test_security_headers_on_unhandled_error(client: TestClient) -> None:
    app = client.app
    assert isinstance(app, FastAPI)

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("boom")

    response = client.get("/boom")

    assert response.status_code == 500
    for name, value in EXPECTED.items():
        assert response.headers[name] == value


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_docs_disabled_in_production(make_client: ClientFactory, path: str) -> None:
    assert make_client(environment="production").get(path).status_code == 404
