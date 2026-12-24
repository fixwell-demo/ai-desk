"""HTTP transports that replay Claude API responses, record them and watch them.

The SDK turns any exception raised by a transport into a connection error, which the code
under test handles. So a misuse is also noted in `violations`, for the caller to check.
"""

import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any, cast

import httpx2
from anthropic import AsyncAnthropic

DUMMY_API_KEY = "test-key-not-real"
API_HOST = "api.anthropic.com"
MESSAGES_PATH = "/v1/messages"
COUNT_TOKENS_PATH = f"{MESSAGES_PATH}/count_tokens"

Interaction = dict[str, Any]


def canonical_digest(value: object) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


class ReplayTransport(httpx2.AsyncBaseTransport):
    """With `verify`, a request has to be the very one its interaction was recorded for.

    An interaction marked `count_tokens` answers the token-counting endpoint, and only that one.
    """

    def __init__(self, interactions: list[Interaction], *, verify: bool = False) -> None:
        self.interactions = interactions
        self.verify = verify
        self.stale = False
        self.requests: list[dict[str, Any]] = []
        self.violations: list[str] = []

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(await request.aread()))
        if len(self.requests) > len(self.interactions):
            self._fail(f"cassette holds only {len(self.interactions)} interactions")
        interaction = self.interactions[len(self.requests) - 1]
        path = COUNT_TOKENS_PATH if interaction.get("count_tokens") else MESSAGES_PATH
        target = (request.method, request.url.scheme, request.url.host, request.url.path)
        if target != ("POST", "https", API_HOST, path):
            self._fail(f"unexpected request: {request.method} {request.url}")
        if self.verify and interaction.get("request_sha256") != canonical_digest(self.requests[-1]):
            self.stale = True
            raise AssertionError("the request is not the recorded one")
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
    """Keeps each answer with a digest of the request body that asked for it."""

    def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
        self.inner = inner
        self.interactions: list[Interaction] = []

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        sent = canonical_digest(json.loads(await request.aread()))
        response = await self.inner.handle_async_request(request)
        await response.aread()
        try:
            interaction = serialise_interaction(response)
        except ValueError:
            # A gateway's error page, say: nothing to replay, and the caller sees it as it is.
            return response
        self.interactions.append({"request_sha256": sent, **interaction})
        return response

    async def aclose(self) -> None:
        await self.inner.aclose()


def _is_message(response: httpx2.Response) -> dict[str, Any] | None:
    try:
        body: Any = response.json()
    except ValueError:
        return None
    if isinstance(body, dict) and cast("dict[str, Any]", body).get("type") == "message":
        return cast("dict[str, Any]", body)
    return None


class ModelWatchTransport(httpx2.AsyncBaseTransport):
    """Notes what was asked and what kind of thing answered.

    Closing it leaves the inner transport open, so that one connection pool can serve many
    clients.
    """

    def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
        self.inner = inner
        self.served_models: list[str | None] = []
        # Answers with status 200 that are not a message of the API at all.
        self.not_messages = 0
        # Of the prompt, tools and output configuration of the first request.
        self.prompt_digest: str | None = None

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if self.prompt_digest is None:
            body: dict[str, Any] = json.loads(await request.aread())
            self.prompt_digest = canonical_digest(
                {name: body.get(name) for name in ("system", "tools", "output_config")}
            )
        response = await self.inner.handle_async_request(request)
        await response.aread()
        if response.status_code == 200:
            message = _is_message(response)
            if message is None:
                self.not_messages += 1
            else:
                self.served_models.append(message.get("model"))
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
