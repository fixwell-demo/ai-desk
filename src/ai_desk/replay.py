"""HTTP transports that replay Claude API responses, record them and watch them.

The SDK turns any exception raised by a transport into a connection error, which the code
under test handles. So a misuse is also noted in `violations`, for the caller to check.
"""

import json
from datetime import date
from pathlib import Path
from typing import Any

import httpx2
from anthropic import AsyncAnthropic

DUMMY_API_KEY = "test-key-not-real"
API_HOST = "api.anthropic.com"
MESSAGES_PATH = "/v1/messages"

Interaction = dict[str, Any]


class ReplayTransport(httpx2.AsyncBaseTransport):
    def __init__(self, interactions: list[Interaction]) -> None:
        self.interactions = interactions
        self.requests: list[dict[str, Any]] = []
        self.violations: list[str] = []

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        target = (request.method, request.url.scheme, request.url.host, request.url.path)
        if target != ("POST", "https", API_HOST, MESSAGES_PATH):
            self._fail(f"unexpected request: {request.method} {request.url}")
        self.requests.append(json.loads(await request.aread()))
        if len(self.requests) > len(self.interactions):
            self._fail(f"cassette holds only {len(self.interactions)} interactions")
        interaction = self.interactions[len(self.requests) - 1]
        if interaction.get("timeout"):
            raise httpx2.ReadTimeout("replayed timeout", request=request)
        response = interaction["response"]
        return httpx2.Response(response["status"], json=response["body"])

    def _fail(self, reason: str) -> None:
        self.violations.append(reason)
        raise AssertionError(reason)


def replay_client(transport: httpx2.AsyncBaseTransport) -> AsyncAnthropic:
    # An explicit base URL and trust_env=False keep the environment from redirecting requests.
    return AsyncAnthropic(
        api_key=DUMMY_API_KEY,
        base_url=f"https://{API_HOST}",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=transport, trust_env=False),
    )


def serialise_interaction(response: httpx2.Response) -> Interaction:
    """Status and body only: headers of either side must never reach a cassette."""
    return {"response": {"status": response.status_code, "body": response.json()}}


class RecordingTransport(httpx2.AsyncBaseTransport):
    def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
        self.inner = inner
        self.interactions: list[Interaction] = []

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        response = await self.inner.handle_async_request(request)
        await response.aread()
        self.interactions.append(serialise_interaction(response))
        return response

    async def aclose(self) -> None:
        await self.inner.aclose()


class ModelWatchTransport(httpx2.AsyncBaseTransport):
    """Notes which model each answer says it came from.

    Closing it leaves the inner transport open, so that one connection pool can serve many
    clients.
    """

    def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
        self.inner = inner
        self.served_models: list[str | None] = []

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        response = await self.inner.handle_async_request(request)
        await response.aread()
        if response.status_code == 200:
            try:
                body: Any = response.json()
                self.served_models.append(body.get("model"))
            except (ValueError, AttributeError):
                pass  # not a message at all: the caller finds that out by itself
        return response


def write_cassette(path: Path, name: str, interactions: list[Interaction], **details: str) -> None:
    data = {
        "name": name,
        "recorded": True,
        "recorded_on": date.today().isoformat(),
        **details,
        "interactions": interactions,
    }
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
