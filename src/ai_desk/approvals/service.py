"""Triage for signed callers, and the queue of the replies it drafts."""

import logging
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime
from uuid import UUID, uuid4

from anthropic import AsyncAnthropic
from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_desk.approvals.schemas import Decision, InquiryCreated, IntakeResponse, ItemStatus
from ai_desk.config import Settings
from ai_desk.models import ApprovalItem
from ai_desk.signing import ClientName
from ai_desk.triage.agent import TriageOutcome, run_triage
from ai_desk.triage.directory import Directory
from ai_desk.triage.limits import LiveSlots
from ai_desk.triage.markers import find_markers
from ai_desk.triage.schemas import Inquiry
from ai_desk.triage.service import NotLive, apply_record, log_database_error, reserved_run

logger = logging.getLogger(__name__)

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
) -> AsyncGenerator[bool]:
    """Whether this delivery is the only one of its event now being triaged.

    A database lock, so that it holds across server processes. It lasts as long as the
    transaction, which closing the session ends.
    """
    key = func.hashtextextended(str(event_id), 0)
    async with sessionmaker() as session:
        yield (await session.execute(select(func.pg_try_advisory_xact_lock(key)))).scalar_one()


async def _by_event(
    sessionmaker: async_sessionmaker[AsyncSession], event_id: UUID
) -> ApprovalItem | None:
    async with sessionmaker() as session:
        statement = select(ApprovalItem).where(ApprovalItem.source_event_id == event_id)
        return (await session.scalars(statement)).one_or_none()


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
    if outcome.result and not draft:  # nothing a person could approve
        outcome = outcome.model_copy(
            update={"status": "error", "result": None, "error_code": "invalid_output"}
        )
    item = _new_item(event, source, run_id, outcome, draft) if outcome.result else None
    try:
        async with sessionmaker() as session:
            await apply_record(session, run_id, outcome)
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
        if existing := await _by_event(sessionmaker, event.id):
            return False, IntakeResponse.of(existing)
        if client is None:
            raise LiveUnavailable("no_api_key")
        async with _event_lock(sessionmaker, event.id) as locked:
            if not locked:
                raise LiveUnavailable("busy")
            # Again under the lock: another delivery may have finished meanwhile.
            if existing := await _by_event(sessionmaker, event.id):
                return False, IntakeResponse.of(existing)
            async with reserved_run(
                inquiry,
                sample_id=None,
                ip_hash=ip_hash,
                per_visitor=False,
                settings=settings,
                sessionmaker=sessionmaker,
                slots=slots,
            ) as run_id:
                outcome = await run_triage(
                    client, inquiry, model=settings.anthropic_model, directory=directory
                )
                return True, await _store(sessionmaker, event, source, run_id, outcome)
    except NotLive as refusal:
        raise LiveUnavailable(refusal.reason) from None
    except SQLAlchemyError as error:
        log_database_error(error)
        raise LiveUnavailable("store_unavailable") from None


async def list_items(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    status: ItemStatus | None = None,
    before: datetime | None = None,
    limit: int,
) -> list[ApprovalItem]:
    """Newest first."""
    statement = (
        select(ApprovalItem)
        .order_by(ApprovalItem.created_at.desc(), ApprovalItem.id.desc())
        .limit(limit)
    )
    if status is not None:
        statement = statement.where(ApprovalItem.status == status)
    if before is not None:
        statement = statement.where(ApprovalItem.created_at < before)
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
