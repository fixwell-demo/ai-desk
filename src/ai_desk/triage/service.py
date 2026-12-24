"""Decides between a live run and a stored one, and records what a live run cost."""

import hashlib
import hmac
import logging
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal
from uuid import UUID

from anthropic import AsyncAnthropic
from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_desk.config import Settings
from ai_desk.models import ExtractionRun, TriageRun
from ai_desk.triage.agent import (
    ErrorCode,
    Status,
    TriageOutcome,
    reservation_usd,
    run_triage,
)
from ai_desk.triage.directory import Directory
from ai_desk.triage.limits import LiveSlots
from ai_desk.triage.masking import mask_inquiry, mask_text
from ai_desk.triage.pricing import TokenUsage
from ai_desk.triage.samples import RunSource, Sample, ToolCallSummary
from ai_desk.triage.schemas import Inquiry, TriageResult
from ai_desk.triage.tools import TOOLS

logger = logging.getLogger(__name__)

MAX_CONCURRENT_LIVE = 2

Mode = Literal["live", "replay", "unavailable"]
Reason = Literal[
    "live",
    "no_api_key",
    "daily_budget_reached",
    "visitor_limit_reached",
    "busy",
    "store_unavailable",
    "live_run_failed",
]

# Failures of the call itself: a sample's stored run can stand in for these.
_CALL_FAILURES: frozenset[ErrorCode] = frozenset({"api_error", "rate_limited", "timeout"})

# NUL and lone surrogates: Postgres cannot store them.
_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")


class TriageResponse(BaseModel):
    mode: Mode
    reason: Reason
    stored_run_source: RunSource | None = None
    status: Status | None = None
    error_code: str | None = None
    result: TriageResult | None = None
    customer_known: bool = False
    tool_calls: list[ToolCallSummary] = []
    model: str | None = None
    usage: TokenUsage | None = None
    cost_usd: str | None = None
    latency_ms: int | None = None
    run_id: UUID | None = None
    stored_run_recorded_on: date | None = None


def has_unstorable_text(text: str) -> bool:
    return _UNSTORABLE.search(text) is not None


def hash_ip(secret: bytes, ip: str) -> str:
    return hmac.new(secret, ip.encode(), hashlib.sha256).hexdigest()


async def reached_limit(
    session: AsyncSession,
    settings: Settings,
    ip_hash: str,
    *,
    per_visitor: bool,
) -> Reason | None:
    """The cap that has been reached. Both kinds of live run count toward both caps."""
    # The database's clock throughout: it is the one that stamps created_at.
    spent = Decimal(0)
    runs = 0
    for table in (TriageRun, ExtractionRun):
        spent_today = select(func.coalesce(func.sum(table.cost_usd), 0)).where(
            table.created_at >= func.date_trunc("day", func.now(), "UTC")
        )
        spent += (await session.execute(spent_today)).scalar_one()
        if per_visitor:
            visitor_runs = select(func.count()).where(
                table.ip_hash == ip_hash, table.created_at > func.now() - timedelta(hours=1)
            )
            runs += (await session.execute(visitor_runs)).scalar_one()
    if spent >= settings.daily_budget_usd:
        return "daily_budget_reached"
    if per_visitor and runs >= settings.live_runs_per_hour:
        return "visitor_limit_reached"
    return None


def _storable(text: str) -> str:
    return mask_text(_UNSTORABLE.sub("", text))


def _tool_calls(outcome: TriageOutcome) -> list[ToolCallSummary]:
    known = {tool["name"] for tool in TOOLS}
    # The name comes from the model: repeat only the ones that exist.
    return [
        ToolCallSummary(name=c.name if c.name in known else "unknown", is_error=c.is_error)
        for c in outcome.tool_calls
    ]


async def reserve(
    sessionmaker: async_sessionmaker[AsyncSession],
    inquiry: Inquiry,
    *,
    model: str,
    sample_id: str | None,
    ip_hash: str,
    source_event_id: UUID | None = None,
) -> UUID:
    """Counts the run at its worst before anything is spent on it.

    An earlier run of the same event gives up the id: the caller has seen that it may.
    """
    run = TriageRun(
        sample_id=sample_id,
        source_event_id=source_event_id,
        inquiry=mask_inquiry(inquiry),
        status="pending",
        model=model,
        cost_usd=reservation_usd(model),
        latency_ms=0,
        ip_hash=ip_hash,
    )
    async with sessionmaker() as session:
        if source_event_id is not None:
            await session.execute(
                update(TriageRun)
                .where(TriageRun.source_event_id == source_event_id)
                .values(source_event_id=None)
            )
        session.add(run)
        await session.commit()
    return run.id


async def apply_record(session: AsyncSession, run_id: UUID, outcome: TriageOutcome) -> None:
    """Replaces the reservation with what the run really was. The caller commits."""
    result = outcome.result
    if result is not None:
        result = result.model_copy(
            update={
                "summary": _storable(result.summary),
                "draft_reply": _storable(result.draft_reply),
            }
        )
    statement = (
        update(TriageRun)
        .where(TriageRun.id == run_id)
        .values(
            status=outcome.status,
            error_code=outcome.error_code,
            result=result.model_dump() if result else None,
            tool_calls=[call.model_dump() for call in _tool_calls(outcome)],
            input_tokens=outcome.usage.input_tokens,
            output_tokens=outcome.usage.output_tokens,
            cache_read_input_tokens=outcome.usage.cache_read_input_tokens,
            cache_creation_input_tokens=outcome.usage.cache_creation_input_tokens,
            cost_usd=outcome.cost_usd,
            latency_ms=outcome.latency_ms,
        )
        .returning(TriageRun.id)
    )
    (await session.execute(statement)).scalar_one()


class NotLive(Exception):
    """A live run is not possible now. Nothing was spent or stored."""

    def __init__(self, reason: Reason) -> None:
        super().__init__(reason)
        self.reason: Reason = reason


@asynccontextmanager
async def live_slot(slots: LiveSlots) -> AsyncGenerator[None]:
    """One of the live slots, or `NotLive` at once: nothing waits for one."""
    if not slots.try_acquire():
        raise NotLive("busy")
    try:
        yield
    finally:
        slots.release()


def _not_live(reason: Reason, sample: Sample | None, run_id: UUID | None = None) -> TriageResponse:
    # A stored run answers only for its own sample: for any other text it would mislead.
    if sample is None:
        return TriageResponse(mode="unavailable", reason=reason)
    stored = sample.stored_run
    return TriageResponse(
        mode="replay",
        reason=reason,
        stored_run_source=stored.source,
        stored_run_recorded_on=stored.recorded_on,
        status="ok",
        result=stored.result,
        customer_known=stored.customer_known,
        tool_calls=stored.tool_calls,
        model=stored.model,
        usage=stored.usage,
        cost_usd=None if stored.cost_usd is None else f"{stored.cost_usd:.6f}",
        latency_ms=stored.latency_ms,
        run_id=run_id,
    )


def log_database_error(error: SQLAlchemyError) -> None:
    # Only the type: database messages can quote the row and the connection.
    logger.error("Triage database access failed: %s", type(error).__name__)


async def triage(
    inquiry: Inquiry,
    *,
    sample: Sample | None,
    ip_hash: str,
    settings: Settings,
    client: AsyncAnthropic | None,
    sessionmaker: async_sessionmaker[AsyncSession],
    directory: Directory,
    slots: LiveSlots,
) -> TriageResponse:
    if client is None:
        return _not_live("no_api_key", sample)
    # A run that cannot be counted does not happen: without the database nothing is live.
    try:
        async with sessionmaker() as session:
            reason = await reached_limit(session, settings, ip_hash, per_visitor=True)
    except SQLAlchemyError as error:
        log_database_error(error)
        reason = "store_unavailable"
    if reason:
        return _not_live(reason, sample)
    try:
        async with live_slot(slots):
            try:
                # Read again with the slot held: runs that finished meanwhile are now
                # counted, so the caps can be passed only by the runs still in flight.
                async with sessionmaker() as session:
                    reason = await reached_limit(session, settings, ip_hash, per_visitor=True)
                if reason:
                    return _not_live(reason, sample)
                run_id = await reserve(
                    sessionmaker,
                    inquiry,
                    model=settings.anthropic_model,
                    sample_id=sample.id if sample else None,
                    ip_hash=ip_hash,
                )
            except SQLAlchemyError as error:
                log_database_error(error)
                return _not_live("store_unavailable", sample)
            outcome = await run_triage(
                client, inquiry, model=settings.anthropic_model, directory=directory
            )
            try:
                async with sessionmaker() as session:
                    await apply_record(session, run_id, outcome)
                    await session.commit()
            except SQLAlchemyError as error:
                # The reservation stays. A run not recorded is not returned as if it were.
                log_database_error(error)
                raise HTTPException(status_code=500, detail="Internal Server Error") from None
    except NotLive as refusal:
        return _not_live(refusal.reason, sample)
    if sample and outcome.error_code in _CALL_FAILURES:
        return _not_live("live_run_failed", sample, run_id)
    return TriageResponse(
        mode="live",
        reason="live",
        status=outcome.status,
        error_code=outcome.error_code,
        result=outcome.result,
        customer_known=outcome.customer_id is not None,
        tool_calls=_tool_calls(outcome),
        model=outcome.model,
        usage=outcome.usage,
        cost_usd=f"{outcome.cost_usd:.6f}",
        latency_ms=outcome.latency_ms,
        run_id=run_id,
    )
