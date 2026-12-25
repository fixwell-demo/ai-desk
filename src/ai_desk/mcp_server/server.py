"""The Streamable HTTP endpoint at /mcp: stateless, answering in JSON."""

from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from mcp.server.context import ServerMiddleware
from mcp.server.mcpserver import MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from ai_desk.config import Settings
from ai_desk.mcp_server import tools
from ai_desk.mcp_server.auth import configured_tokens, tenant_of, unauthorized
from ai_desk.mcp_server.db import TenantReader, create_reader_engine
from ai_desk.security import MAX_MCP_BODY_BYTES
from ai_desk.triage.limits import LiveSlots

NOT_SWITCHED_ON = "The MCP server is not switched on."
# Each proof holds a connection of the role for several statements.
MAX_CONCURRENT_PROOFS = 2

INSTRUCTIONS = (
    "Read-only access to the jobs and customers of your fictional home services company. "
    "All data is made up. Contact details are masked."
)


@dataclass(frozen=True)
class McpService:
    tokens: dict[UUID, bytes]
    reader: TenantReader
    sessions: StreamableHTTPSessionManager
    proof_slots: LiveSlots


def transport_security(hosts: list[str]) -> TransportSecuritySettings:
    """The SDK's check of Host and Origin, for the names the deployment answers to."""
    allowed = [*hosts, *(f"{host}:*" for host in hosts if not _has_port(host))]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed,
        allowed_origins=[f"{scheme}://{host}" for scheme in ("http", "https") for host in allowed],
    )


def _has_port(host: str) -> bool:
    _, colon, port = host.rpartition(":")
    return bool(colon) and port.isdigit()


@asynccontextmanager
async def build_service(
    settings: Settings, *, middleware: Sequence[ServerMiddleware[Any]] = ()
) -> AsyncGenerator[McpService | None]:
    """The running server, or None unless both a database login and a token are configured."""
    url = settings.mcp_db_readonly_url
    tokens = configured_tokens(settings)
    if url is None or not tokens:
        yield None
        return
    engine = create_reader_engine(url.get_secret_value())
    reader = TenantReader(engine)
    # log_level=None: the SDK would otherwise configure logging for the whole process.
    # No subscriptions: nothing changes here, and listening would hold a stream open.
    server = MCPServer(
        "fixwell-desk",
        title="Fixwell AI desk",
        instructions=INSTRUCTIONS,
        log_level=None,
        subscriptions=False,
        middleware=middleware,
    )
    tools.register(server, reader)
    # Building the SDK's own app is what creates the session manager; only that is used.
    server.streamable_http_app(
        json_response=True,
        stateless_http=True,
        max_request_body_size=MAX_MCP_BODY_BYTES,
        transport_security=transport_security(settings.public_host_list),
    )
    try:
        async with server.session_manager.run():
            yield McpService(
                tokens=tokens,
                reader=reader,
                sessions=server.session_manager,
                proof_slots=LiveSlots(MAX_CONCURRENT_PROOFS),
            )
    finally:
        await engine.dispose()


class McpEndpoint:
    """Authenticates, then hands the request to the SDK with the caller's company on it."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        service: McpService | None = scope["app"].state.mcp
        if service is None:
            await JSONResponse({"detail": NOT_SWITCHED_ON}, 503)(scope, receive, send)
            return
        tenant = tenant_of(Headers(scope=scope), service.tokens)
        if tenant is None:
            await unauthorized()(scope, receive, send)
            return
        scope[tools.TENANT_SCOPE_KEY] = tenant
        await service.sessions.handle_request(scope, receive, send)
