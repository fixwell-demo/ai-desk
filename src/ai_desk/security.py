from ipaddress import IPv6Address, IPv6Network, ip_address
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ai_desk.triage.limits import SlidingWindowLimiter

SECURITY_HEADERS = {
    "X-Robots-Tag": "noindex, nofollow, noarchive",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
}
HSTS = "max-age=31536000; includeSubDomains"
MAX_BODY_BYTES = 16 * 1024
# Signed services send whole texts, which JSON escaping can make twelve bytes a character.
MAX_SIGNED_BODY_BYTES = 64 * 1024
SIGNED_PREFIX = "/api/v1/"
MCP_PATH = "/mcp"
UPLOAD_PATH = "/api/extract"
# A 5 MB file and what multipart wraps around it.
MAX_UPLOAD_BODY_BYTES = 5 * 1024 * 1024 + 64 * 1024
# Uploaded files are served as inert: no script, no load, no origin of their own.
DOCUMENT_PREFIX = "/documents/"
DOCUMENT_CSP = "default-src 'none'; sandbox"
MAX_MCP_BODY_BYTES = 64 * 1024
# One MCP session is several requests, so it is counted apart from the other POSTs.
MCP_REQUESTS_PER_MINUTE = 120


def client_key(scope: Scope, ip_header: str | None = None) -> str:
    """What limits and hashes count a visitor by: an IPv4 address, or an IPv6 /64.

    From the peer address, or from `ip_header` when a proxy in front names the visitor there.
    """
    if ip_header:
        # No fallback to the peer: that is the proxy, and every visitor would silently share
        # its address. "unknown" is one shared bucket too, but says what it is.
        value = Headers(scope=scope).get(ip_header, "")
    else:
        client = scope.get("client")
        value = client[0] if client else ""
    try:
        address = ip_address(value)
    except ValueError:
        return "unknown"
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        # A subscriber holds a whole /64 and can pick a new address in it at will.
        return str(IPv6Network((int(address) >> 64 << 64, 64)))
    return str(address)


def _same_origin(origin: str, host: str) -> bool:
    try:
        netloc = urlsplit(origin).netloc
    except ValueError:
        return False
    return netloc.lower() == host.lower()


def is_multipart(content_type: str) -> bool:
    return content_type.partition(";")[0].strip().lower() == "multipart/form-data"


def _body_cap(path: str, is_mcp: bool, content_type: str) -> int:
    # Only a file upload is large: JSON sent to the same path keeps the small cap.
    if path == UPLOAD_PATH and is_multipart(content_type):
        return MAX_UPLOAD_BODY_BYTES
    if is_mcp:
        return MAX_MCP_BODY_BYTES
    return MAX_SIGNED_BODY_BYTES if path.startswith(SIGNED_PREFIX) else MAX_BODY_BYTES


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp, *, hsts: bool) -> None:
        self.app = app
        self.headers = dict(SECURITY_HEADERS)
        if hsts:
            self.headers["Strict-Transport-Security"] = HSTS

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                headers.update(self.headers)
                if scope["path"].startswith(DOCUMENT_PREFIX):
                    headers["Content-Security-Policy"] = DOCUMENT_CSP
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception:
            # Starlette's own 500 page is produced outside this middleware and would
            # go out without the headers, so answer here and let the error propagate.
            if not started:
                response = PlainTextResponse("Internal Server Error", status_code=500)
                await response(scope, receive, send_with_headers)
            raise


class RequestGuardMiddleware:
    """Turns requests away before their body is read.

    A middleware, not a route dependency, so that a POST with an unparseable body still
    counts toward the rate limit.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        limiter: SlidingWindowLimiter,
        mcp_limiter: SlidingWindowLimiter,
        ip_header: str | None = None,
    ) -> None:
        self.app = app
        self.ip_header = ip_header
        self.limiter = limiter
        self.mcp_limiter = mcp_limiter

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and (refusal := self._refusal(scope)):
            await refusal(scope, receive, send)
            return
        await self.app(scope, receive, send)

    def _refusal(self, scope: Scope) -> JSONResponse | None:
        headers = Headers(scope=scope)
        is_api = scope["path"].startswith("/api/")
        is_mcp = scope["path"] == MCP_PATH or scope["path"].startswith(f"{MCP_PATH}/")
        is_api_post = is_api and scope["method"] == "POST"
        limiter = self.mcp_limiter if is_mcp else self.limiter if is_api_post else None
        if (
            limiter is not None
            and (wait := limiter.hit(client_key(scope, self.ip_header))) is not None
        ):
            return JSONResponse(
                {"detail": "Too many requests"}, 429, headers={"Retry-After": str(wait)}
            )
        origin = headers.get("origin")
        # MCP clients other than browsers send no Origin, so one here is a web page's doing.
        if (
            (is_api or is_mcp)
            and origin is not None
            and not _same_origin(origin, headers.get("host", ""))
        ):
            return JSONResponse({"detail": "Cross-origin request"}, 403)
        length = headers.get("content-length")
        # A chunked body has no size to check in advance.
        if is_api_post and (length is None or "transfer-encoding" in headers):
            return JSONResponse({"detail": "Content-Length required"}, 411)
        if length is not None:
            if not (length.isascii() and length.isdigit()):
                return JSONResponse({"detail": "Invalid Content-Length"}, 400)
            if int(length) > _body_cap(scope["path"], is_mcp, headers.get("content-type", "")):
                return JSONResponse({"detail": "Request body too large"}, 413)
        return None
