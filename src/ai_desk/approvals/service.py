"""Triage for signed callers, and the queue of the replies it drafts."""

import logging
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime
from uuid import UUID, uuid4

from anthropic import AsyncAnthropic
from fastapi import HTTPException
from sqlalchemy import func, select, tuple_, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_desk.approvals.schemas import (
    Decision,
    InquiryCreated,
    IntakeResponse,
    ItemStatus,
    has_visible_text,
)
from ai_desk.config import Settings
from ai_desk.models import ApprovalItem, TriageRun
from ai_desk.signing import ClientName
from ai_desk.triage.agent import TriageOutcome, run_triage
from ai_desk.triage.directory import Directory
from ai_desk.triage.limits import LiveSlots
from ai_desk.triage.markers import find_markers
from ai_desk.triage.schemas import Inquiry
from ai_desk.triage.service import (
    NotLive,
    apply_record,
    live_slot,
    log_database_error,
    reached_limit,
    reserve,
)

logger = logging.getLogger(__name__)

# Failures of the answer, not of the call: asking again would be paying again for much the
# same. Any other failed run lets its event be delivered again.
_FINAL: frozenset[str] = frozenset(
    {"refusal", "max_tokens", "invalid_output", "schema_failed", "too_many_turns"}
)

# NUL and lone surrogates, which Postgres cannot store.
_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")


class LiveUnavailable(Exception):
    """No live run now, and nothing was stored: the caller may deliver again later."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class TriageFailed(Exception):
    """The run was stored and gave no draft."""

    def __init__(self, error_code: str) -> None:
        super().__init__(error_code)
        self.error_code = error_code


def _clean(text: str) -> str:
    return _UNSTORABLE.sub("", text).strip()


@asynccontextmanager
async def _event_lock(
    sessionmaker: async_sessionmaker[AsyncSession], event_id: UUID
) -> AsyncGenerator[AsyncSession]:
    """The session in which this delivery is the only one of its event being triaged, or
    `NotLive` when it is not.

    A database lock, so that it holds across server processes. It lasts as long as the
    session's transaction, so nothing may be committed in it. It keeps a connection for the
    whole run: take a live slot first, which bounds how many are kept.
    """
    key = func.hashtextextended(str(event_id), 0)
    async with sessionmaker() as session:
        if not (await session.execute(select(func.pg_try_advisory_xact_lock(key)))).scalar_one():
            raise NotLive("busy")
        yield session


async def _answered(session: AsyncSession, event_id: UUID) -> IntakeResponse | None:
    """The answer this event already has: its item, or `TriageFailed` for a final failure."""
    item = await session.scalars(
        select(ApprovalItem).where(ApprovalItem.source_event_id == event_id)
    )
    if existing := item.one_or_none():
        return IntakeResponse.of(existing)
    error_code = await session.scalars(
        select(TriageRun.error_code).where(TriageRun.source_event_id == event_id)
    )
    if (code := error_code.one_or_none()) in _FINAL:
        raise TriageFailed(str(code))
    return None


def _new_item(
    event: InquiryCreated, source: ClientName, run_id: UUID, outcome: TriageOutcome, draft: str
) -> ApprovalItem:
    assert outcome.result is not None  # noqa: S101 - the caller has checked
    data = event.data
    result = outcome.result.model_dump(exclude={"draft_reply"})
    result["summary"] = _clean(result["summary"])
    result["customer_on_file"] = outcome.customer_id is not None
    return ApprovalItem(
        id=uuid4(),
        triage_run_id=run_id,
        source=source,
        source_event_id=event.id,
        inquiry={"channel": "form"}
        | data.model_dump(
            mode="json",
            include={
                "name",
                "email",
                "phone",
                "service",
                "message",
                "postcode",
                "preferred_date",
            },
        ),
        result=result,
        draft_reply=draft,
        sender_verified=False,
        injection_markers=find_markers(data.message),
    )


async def _store(
    sessionmaker: async_sessionmaker[AsyncSession],
    event: InquiryCreated,
    source: ClientName,
    run_id: UUID,
    outcome: TriageOutcome,
) -> IntakeResponse:
    """Records the run and queues its draft in one transaction."""
    draft = _clean(outcome.result.draft_reply) if outcome.result else ""
    if outcome.result and not has_visible_text(draft):  # nothing a person could approve
        outcome = outcome.model_copy(
            update={"status": "error", "result": None, "error_code": "invalid_output"}
        )
    item = _new_item(event, source, run_id, outcome, draft) if outcome.result else None
    try:
        async with sessionmaker() as session:
            await apply_record(session, run_id, outcome)
            if item is None and outcome.error_code not in _FINAL:
                await session.execute(
                    update(TriageRun).where(TriageRun.id == run_id).values(source_event_id=None)
                )
            if item is not None:
                session.add(item)
            await session.commit()
    except SQLAlchemyError as error:
        # Paid for and not stored: not a "try later" that claims nothing happened.
        log_database_error(error)
        raise HTTPException(status_code=500, detail="Internal Server Error") from None
    if item is None:
        raise TriageFailed(outcome.error_code or "invalid_output")
    return IntakeResponse.of(item)


async def intake(
    event: InquiryCreated,
    *,
    source: ClientName,
    ip_hash: str,
    settings: Settings,
    client: AsyncAnthropic | None,
    sessionmaker: async_sessionmaker[AsyncSession],
    directory: Directory,
    slots: LiveSlots,
) -> tuple[bool, IntakeResponse]:
    """The answer for an event, and whether this call is the one that queued it."""
    data = event.data
    inquiry = Inquiry(
        channel="form",
        subject=f"Website form: {data.service}",
        body=data.message,
        customer_email=data.email,
    )
    try:
        # First, so that a redelivery is answered even when nothing can run.
        async with sessionmaker() as session:
            if existing := await _answered(session, event.id):
                return False, existing
        if client is None:
            raise LiveUnavailable("no_api_key")
        # The slot before the lock: the lock holds a connection for the whole run, and the
        # run needs a second one.
        async with live_slot(slots), _event_lock(sessionmaker, event.id) as locked:
            # Again under the lock: another delivery may have finished meanwhile.
            if existing := await _answered(locked, event.id):
                return False, existing
            if reason := await reached_limit(locked, settings, ip_hash, per_visitor=False):
                raise NotLive(reason)
            run_id = await reserve(
                sessionmaker,
                inquiry,
                model=settings.anthropic_model,
                sample_id=None,
                ip_hash=ip_hash,
                source_event_id=event.id,
            )
            outcome = await run_triage(
                client, inquiry, model=settings.anthropic_model, directory=directory
            )
            return True, await _store(sessionmaker, event, source, run_id, outcome)
    except NotLive as refusal:
        raise LiveUnavailable(refusal.reason) from None
    except IntegrityError:
        # The unique event id on the run, should two deliveries ever get past the lock.
        raise LiveUnavailable("busy") from None
    except SQLAlchemyError as error:
        log_database_error(error)
        raise LiveUnavailable("store_unavailable") from None


async def list_items(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    status: ItemStatus | None = None,
    after: tuple[datetime, UUID] | None = None,
    limit: int,
) -> list[ApprovalItem]:
    """Newest first. `after` is the time and id of the last item of the page before."""
    statement = (
        select(ApprovalItem)
        .order_by(ApprovalItem.created_at.desc(), ApprovalItem.id.desc())
        .limit(limit)
    )
    if status is not None:
        statement = statement.where(ApprovalItem.status == status)
    if after is not None:
        # Both, as one row: several items can share a time.
        statement = statement.where(tuple_(ApprovalItem.created_at, ApprovalItem.id) < after)
    async with sessionmaker() as session:
        return list(await session.scalars(statement))


async def get_item(
    sessionmaker: async_sessionmaker[AsyncSession], item_id: UUID
) -> ApprovalItem | None:
    async with sessionmaker() as session:
        return await session.get(ApprovalItem, item_id)


async def decide(
    sessionmaker: async_sessionmaker[AsyncSession], decision: Decision
) -> tuple[bool, ApprovalItem | None]:
    """Records a decision on a pending item. Returns whether it did, and the item as it is now."""
    approved = decision.decision == "approve"
    final_reply = None
    if approved:
        final_reply = decision.final_reply or ApprovalItem.draft_reply
    # One statement: of two decisions at once, only one finds the item still pending.
    statement = (
        update(ApprovalItem)
        .where(ApprovalItem.id == decision.item_id, ApprovalItem.status == "pending")
        .values(
            status="approved" if approved else "rejected",
            decided_at=func.now(),
            decided_by=decision.decided_by,
            decision_note=decision.note,
            final_reply=final_reply,
        )
        .returning(ApprovalItem)
        .execution_options(synchronize_session=False)
    )
    async with sessionmaker() as session:
        if item := (await session.scalars(statement)).one_or_none():
            await session.commit()
            return True, item
        return False, await session.get(ApprovalItem, decision.item_id)
