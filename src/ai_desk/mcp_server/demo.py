"""The public demo of the MCP server: a real client call for the visitor, and the proof."""

import json
import logging
import shlex
import time
from dataclasses import asdict
from typing import Annotated, Any, Literal, cast, get_args

import httpx2
from fastapi import APIRouter, Body, HTTPException, Request
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client
from mcp_types.jsonrpc import REQUEST_TIMEOUT
from mcp_types.version import LATEST_MODERN_VERSION
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError

from ai_desk.mcp_server import proof, tools
from ai_desk.mcp_server.auth import FIXWELL_ID, HARBOURSIDE_ID
from ai_desk.mcp_server.db import within
from ai_desk.mcp_server.server import NOT_SWITCHED_ON, McpService
from ai_desk.security import MCP_PATH

logger = logging.getLogger(__name__)

# Over the deadline of a read, so that a slow database is answered by the tool itself.
CALL_TIMEOUT_SECONDS: float = 15
# For all the attempts together. Each is instant unless the database stops answering.
PROOF_DEADLINE_SECONDS: float = 10

Tenant = Literal["fixwell", "harbourside"]
COMPANIES: dict[Tenant, tuple[str, Any]] = {
    "fixwell": ("Fixwell Home Services", FIXWELL_ID),
    "harbourside": ("Harbourside Lettings", HARBOURSIDE_ID),
}

router = APIRouter(prefix="/api/mcp-demo")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# The arguments of each tool, of the same types as the tool's own, with nothing else allowed:
# the MCP server ignores an argument it does not know.
class ListJobsArguments(_Strict):
    status: tools.Status | None = None
    category: tools.Category | None = None
    limit: tools.JobLimit = 20


class GetJobArguments(_Strict):
    job_id: tools.JobId


class FindCustomersArguments(_Strict):
    name_contains: tools.NamePart
    limit: tools.CustomerLimit = 10


class GetCustomerArguments(_Strict):
    customer_id: tools.CustomerId


class NoArguments(_Strict):
    pass


class _Call(_Strict):
    tenant: Tenant


class ListJobsCall(_Call):
    tool: Literal["list_jobs"]
    arguments: ListJobsArguments


class GetJobCall(_Call):
    tool: Literal["get_job"]
    arguments: GetJobArguments


class FindCustomersCall(_Call):
    tool: Literal["find_customers"]
    arguments: FindCustomersArguments


class GetCustomerCall(_Call):
    tool: Literal["get_customer"]
    arguments: GetCustomerArguments


class JobsSummaryCall(_Call):
    tool: Literal["jobs_summary"]
    arguments: NoArguments


DemoCall = Annotated[
    ListJobsCall | GetJobCall | FindCustomersCall | GetCustomerCall | JobsSummaryCall,
    Field(discriminator="tool"),
]


def _service(request: Request) -> McpService:
    service: McpService | None = request.app.state.mcp
    if service is None:
        raise HTTPException(503, NOT_SWITCHED_ON)
    return service


def _leaves(error: BaseException) -> list[BaseException]:
    """What is inside the exception groups that the client wraps its failures in."""
    if isinstance(error, BaseExceptionGroup):
        group = cast("BaseExceptionGroup[BaseException]", error)
        return [leaf for inner in group.exceptions for leaf in _leaves(inner)]
    return [error]


def _timed_out(error: BaseException) -> bool:
    return isinstance(error, TimeoutError | httpx2.TimeoutException) or (
        isinstance(error, MCPError) and error.code == REQUEST_TIMEOUT
    )


def _call_failure(error: Exception, refused: httpx2.Response | None) -> HTTPException:
    """The visitor's answer to a failed call to /mcp, and the one line logged about it."""
    leaves = _leaves(error)
    names = ", ".join(sorted({type(leaf).__name__ for leaf in leaves}))
    status = "" if refused is None else f" (HTTP {refused.status_code})"
    logger.warning("MCP demo call failed: %s%s", names, status)
    if refused is not None and refused.status_code == 429:
        wait = refused.headers.get("Retry-After", "60")
        return HTTPException(429, "Too many requests", headers={"Retry-After": wait})
    if any(_timed_out(leaf) for leaf in leaves):
        return HTTPException(504, "The MCP server took too long to answer.")
    return HTTPException(503, "The MCP server did not answer. Try again shortly.")


@router.post("/call")
async def call_tool(call: DemoCall, request: Request) -> dict[str, Any]:
    service = _service(request)
    token = service.tokens.get(COMPANIES[call.tenant][1])
    if token is None:
        raise HTTPException(503, "No token is configured for this company.")
    sent: list[Any] = []

    async def keep_the_call(outgoing: httpx2.Request) -> None:
        message = json.loads(outgoing.content)
        if message.get("method") == "tools/call":
            sent.append(message)

    refusals: list[httpx2.Response] = []

    async def keep_a_refusal(incoming: httpx2.Response) -> None:
        # The client's own error does not say which status it was.
        if incoming.status_code >= 400:
            refusals.append(incoming)

    # A real client and a real request to /mcp, through its guards and its authentication,
    # without leaving the process. The visitor's address goes along, so that /mcp counts the
    # call against them.
    visitor = request.client.host if request.client else "unknown"
    settings = request.app.state.settings
    headers = {"Authorization": f"Bearer {token.decode()}"}
    # Behind a proxy the address is in a header, which goes along for the same reason.
    name = settings.client_ip_header
    if name and (address := request.headers.get(name)) is not None:
        headers[name] = address
    host = settings.public_host_list[0]
    started = time.perf_counter()
    try:
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=request.app, client=(visitor, 0)),
                headers=headers,
                event_hooks={"request": [keep_the_call], "response": [keep_a_refusal]},
                timeout=CALL_TIMEOUT_SECONDS,
            ) as http,
            Client(
                streamable_http_client(f"http://{host}{MCP_PATH}", http_client=http),
                # Pinned, so that no discovery request goes first.
                mode=LATEST_MODERN_VERSION,
                read_timeout_seconds=CALL_TIMEOUT_SECONDS,
            ) as client,
        ):
            result = await client.call_tool(
                call.tool, call.arguments.model_dump(mode="json", exclude_unset=True)
            )
    except Exception as error:
        raise _call_failure(error, refusals[0] if refusals else None) from None
    return {
        "request": sent[0],
        "result": result.model_dump(mode="json", by_alias=True, exclude_unset=True),
        "is_error": bool(result.is_error),
        "duration_ms": round((time.perf_counter() - started) * 1000),
    }


@router.post("/proof")
async def run_proof(
    request: Request, body: Annotated[NoArguments | None, Body()] = None
) -> dict[str, Any]:
    """Takes nothing: what is tried is fixed in the code."""
    service = _service(request)
    if not service.proof_slots.try_acquire():
        raise HTTPException(503, "busy")
    try:
        outcomes = await within(PROOF_DEADLINE_SECONDS, proof.run_proof(service.reader.engine))
    except (SQLAlchemyError, OSError) as error:
        logger.warning("MCP proof failed: %s", type(error).__name__)
        raise HTTPException(503, "The database cannot be reached.") from None
    finally:
        service.proof_slots.release()
    return {"attempts": [asdict(outcome) for outcome in outcomes]}


def page_context(request: Request) -> dict[str, Any]:
    service: McpService | None = request.app.state.mcp
    if service is None:
        return {"companies": [], "endpoint": None}
    # Without a configured address, as the visitor's request had it. Autoescaped by the template.
    base = request.app.state.settings.public_base_url or str(request.base_url).rstrip("/")
    endpoint = base + MCP_PATH
    companies: list[dict[str, str]] = []
    for slug, (name, tenant) in COMPANIES.items():
        token = service.tokens.get(tenant)
        if token is None:
            continue
        header = f"Authorization: Bearer {token.decode()}"
        server = {"type": "http", "url": endpoint, "headers": dict([header.split(": ", 1)])}
        companies.append(
            {
                "slug": slug,
                "name": name,
                "token": token.decode(),
                "command": f"claude mcp add --transport http {slug}-desk "
                f"{shlex.quote(endpoint)} --header {shlex.quote(header)}",
                "config": json.dumps({"mcpServers": {f"{slug}-desk": server}}, indent=2),
            }
        )
    return {
        "companies": companies,
        "endpoint": endpoint,
        "statuses": get_args(tools.Status),
        "categories": get_args(tools.Category),
    }
