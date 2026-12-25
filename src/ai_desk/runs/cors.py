"""CORS for the run log, and for no other path."""

from collections.abc import Collection

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ai_desk.runs.routes import RUNS_PATH

ALLOWED_METHODS = "GET, OPTIONS"
PREFLIGHT_MAX_AGE = "600"


class RunsCorsMiddleware:
    """Echoes an allowed origin back. No credentials and no wildcard."""

    def __init__(self, app: ASGIApp, *, origins: Collection[str]) -> None:
        self.app = app
        self.origins = frozenset(origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] != RUNS_PATH:
            await self.app(scope, receive, send)
            return
        origin = Headers(scope=scope).get("origin")
        allowed = origin if origin in self.origins else None

        async def send_with_cors(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                # Always: a cached answer to one origin must not be served to another.
                headers.add_vary_header("Origin")
                if allowed:
                    headers["Access-Control-Allow-Origin"] = allowed
            await send(message)

        if scope["method"] != "OPTIONS":
            await self.app(scope, receive, send_with_cors)
            return
        preflight = Response(status_code=204, headers={"Allow": ALLOWED_METHODS})
        if allowed:
            preflight.headers["Access-Control-Allow-Methods"] = ALLOWED_METHODS
            preflight.headers["Access-Control-Max-Age"] = PREFLIGHT_MAX_AGE
        await preflight(scope, receive, send_with_cors)
