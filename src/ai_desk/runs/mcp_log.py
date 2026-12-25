"""The last MCP tool calls, in memory: who asked for what kind of thing, never the data."""

import threading
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from mcp.server.context import CallNext, HandlerResult, ServerMiddleware, ServerRequestContext
from pydantic import BaseModel

from ai_desk.mcp_server.tools import TENANT_SCOPE_KEY
from ai_desk.tenants.constants import FIXWELL_ID, FIXWELL_SLUG, HARBOURSIDE_ID, HARBOURSIDE_SLUG

TOOL_NAMES = ("list_jobs", "get_job", "find_customers", "get_customer", "jobs_summary")
# The list tools and the field their rows are in.
LIST_TOOLS = {"list_jobs": "jobs", "find_customers": "customers"}
LOOKUP_TOOLS = ("get_job", "get_customer")
COMPANIES = {FIXWELL_ID: FIXWELL_SLUG, HARBOURSIDE_ID: HARBOURSIDE_SLUG}
MAX_CALLS = 50


@dataclass(frozen=True)
class McpCall:
    at: datetime
    tool: str
    company: str
    duration_ms: int
    is_error: bool
    rows: int | None = None
    found: bool | None = None


class McpLog:
    """Lost on restart."""

    def __init__(self) -> None:
        self._calls: deque[McpCall] = deque(maxlen=MAX_CALLS)
        self._lock = threading.Lock()

    def add(self, call: McpCall) -> None:
        with self._lock:
            self._calls.append(call)

    def newest(self) -> list[McpCall]:
        with self._lock:
            calls = list(self._calls)
        # Added when they end; `at` is when they began.
        return sorted(reversed(calls), key=lambda call: call.at, reverse=True)


def _outcome(tool: str, result: HandlerResult) -> tuple[bool, int | None, bool | None]:
    """Whether it failed, how many rows it listed and whether it found its one."""
    if isinstance(result, BaseModel):
        result = result.model_dump(by_alias=True)
    wire = result or {}
    if wire.get("isError"):
        return True, None, None
    content = cast("Mapping[str, Any]", wire.get("structuredContent") or {})
    if field := LIST_TOOLS.get(tool):
        return False, len(content.get(field, [])), None
    if tool in LOOKUP_TOOLS:
        return False, None, content.get("found") is True
    return False, None, None


def recorder(log: McpLog) -> ServerMiddleware[Any]:
    """A middleware and not a wrapper of the tools: it also sees the calls no tool receives."""

    async def record(ctx: ServerRequestContext[Any, Any], call_next: CallNext) -> HandlerResult:
        if ctx.method != "tools/call" or ctx.request_id is None:
            return await call_next(ctx)
        # The name is the caller's text: only a known one is kept.
        name = (ctx.params or {}).get("name")
        tool = next((known for known in TOOL_NAMES if known == name), "unknown")
        company = COMPANIES[ctx.request.scope[TENANT_SCOPE_KEY]]  # pyright: ignore[reportOptionalMemberAccess]
        at, started = datetime.now(UTC), time.perf_counter()
        is_error, rows, found = True, None, None
        try:
            result = await call_next(ctx)
            is_error, rows, found = _outcome(tool, result)
            return result
        finally:
            duration = round((time.perf_counter() - started) * 1000)
            log.add(McpCall(at, tool, company, duration, is_error, rows, found))

    return record
