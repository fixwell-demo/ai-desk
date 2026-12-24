"""Decides between a live extraction and a stored one, and records what a live one cost."""

import asyncio
import logging
import re
from datetime import UTC, date, datetime
from typing import cast
from uuid import UUID

from anthropic import AsyncAnthropic
from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import case, func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_desk.config import Settings
from ai_desk.documents.checks import Check, run_checks
from ai_desk.documents.extract import (
    ExtractionOutcome,
    extraction_reservation_usd,
    run_extraction,
)
from ai_desk.documents.files import (
    Document,
    MediaType,
    file_path,
    inspect_file,
    save_file,
)
from ai_desk.documents.samples import DocumentSample
from ai_desk.documents.schemas import DocumentExtraction
from ai_desk.models import ExtractionRun
from ai_desk.triage.limits import LiveSlots
from ai_desk.triage.masking import mask_text
from ai_desk.triage.pricing import TokenUsage
from ai_desk.triage.samples import RunSource
from ai_desk.triage.service import Mode, NotLive, Reason, live_slot, reached_limit

logger = logging.getLogger(__name__)

# NUL and lone surrogates: Postgres cannot store them.
_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")
# Free text, where contact details can stand. Numbers and references are left as they are.
_MASKED = ("vendor_name", "customer_name", "notes", "description", "unreadable")


class DocumentInfo(BaseModel):
    url: str
    media_type: MediaType
    pages: int
    size_bytes: int


class ExtractResponse(BaseModel):
    mode: Mode
    reason: Reason
    stored_run_source: RunSource | None = None
    stored_run_recorded_on: date | None = None
    status: str | None = None
    error_code: str | None = None
    document: DocumentInfo | None = None
    result: DocumentExtraction | None = None
    checks: list[Check] = []
    model: str | None = None
    usage: TokenUsage | None = None
    cost_usd: str | None = None
    latency_ms: int | None = None
    run_id: UUID | None = None


class Extractor:
    """The parts of the app an extraction needs, for one visitor's request."""

    def __init__(
        self,
        *,
        ip_hash: str,
        settings: Settings,
        client: AsyncAnthropic | None,
        sessionmaker: async_sessionmaker[AsyncSession],
        slots: LiveSlots,
    ) -> None:
        self.ip_hash = ip_hash
        self.settings = settings
        self.client = client
        self.sessionmaker = sessionmaker
        self.slots = slots

    async def refusal(self) -> Reason | None:
        """Why no live run can be made now, as far as can be told without a slot."""
        if self.client is None:
            return "no_api_key"
        return await self._reached_limit()

    async def _reached_limit(self) -> Reason | None:
        try:
            async with self.sessionmaker() as session:
                return await reached_limit(session, self.settings, self.ip_hash, per_visitor=True)
        except SQLAlchemyError as error:
            _log_failure("database", error)
            return "store_unavailable"

    async def sample(self, sample: DocumentSample) -> ExtractResponse:
        reason = await self.refusal()
        if reason:
            return _not_live(reason, sample)
        return await self._live(sample=sample)

    async def upload(self, data: bytes) -> ExtractResponse:
        """Raises `RejectedFile`. Ask `refusal` before even reading the upload."""
        return await self._live(data=data)

    async def _live(
        self, *, sample: DocumentSample | None = None, data: bytes = b""
    ) -> ExtractResponse:
        try:
            async with live_slot(self.slots):
                # Read again with the slot held: runs that finished meanwhile are now
                # counted, so the caps can be passed only by the runs still in flight.
                reason = await self._reached_limit()
                if reason:
                    return _not_live(reason, sample)
                return await self._run(sample, data)
        except NotLive as refusal:
            return _not_live(refusal.reason, sample)

    async def _run(self, sample: DocumentSample | None, data: bytes) -> ExtractResponse:
        # Inside a slot, so that no more PDFs are parsed at once than runs are in flight.
        if sample:
            content = await asyncio.to_thread(sample.path.read_bytes)
            document = Document(content, sample.media_type, sample.pages)
        else:
            document = await asyncio.to_thread(inspect_file, data)
        file_id: UUID | None = None
        if sample is None:
            try:
                file_id = await asyncio.to_thread(save_file, self.settings.upload_dir, document)
            except OSError as error:
                _log_failure("upload storage", error)
                return _not_live("store_unavailable", sample)
        try:
            run_id = await self._reserve(document, sample, file_id)
        except SQLAlchemyError as error:
            _log_failure("database", error)
            # A commit can fail after the row was written: only a file that surely has no
            # row is removed here. The purge sees to any other.
            if file_id is not None and await self._has_no_row(file_id):
                self._remove(file_id, document.media_type)
            return _not_live("store_unavailable", sample)

        # A slot is only taken with a client.
        client = cast(AsyncAnthropic, self.client)
        outcome = await run_extraction(client, document, model=self.settings.anthropic_model)
        today = datetime.now(UTC).date()
        checks = run_checks(outcome.result, today=today) if outcome.result else []
        try:
            # A file the model was never shown is not kept. Stamped first: should removing it
            # then fail, the purge finds it as a file without a run.
            await self._record(run_id, outcome, checks, discard=not outcome.sent)
        except SQLAlchemyError as error:
            # The reservation stays. A run not recorded is not returned as if it were.
            _log_failure("database", error)
            raise HTTPException(status_code=500, detail="Internal Server Error") from None

        if file_id is not None and not outcome.sent:
            self._remove(file_id, document.media_type)

        if sample and outcome.error_code in ("api_error", "rate_limited", "timeout"):
            return _not_live("live_run_failed", sample, run_id)
        url = f"/sample-documents/{sample.id}" if sample else f"/documents/{file_id}"
        shown = DocumentInfo(
            url=url,
            media_type=document.media_type,
            pages=document.pages,
            size_bytes=len(document.data),
        )
        return ExtractResponse(
            mode="live",
            reason="live",
            status=outcome.status,
            error_code=outcome.error_code,
            document=shown if sample or outcome.sent else None,
            result=outcome.result,
            checks=checks,
            model=outcome.model,
            usage=outcome.usage,
            cost_usd=f"{outcome.cost_usd:.6f}",
            latency_ms=outcome.latency_ms,
            run_id=run_id,
        )

    async def _reserve(
        self, document: Document, sample: DocumentSample | None, file_id: UUID | None
    ) -> UUID:
        """Counts the run at its worst before anything is spent on it."""
        model = self.settings.anthropic_model
        run = ExtractionRun(
            status="pending",
            sample_id=sample.id if sample else None,
            file_id=file_id,
            media_type=document.media_type,
            size_bytes=len(document.data),
            pages=document.pages,
            model=model,
            cost_usd=extraction_reservation_usd(model, document.pages),
            latency_ms=0,
            ip_hash=self.ip_hash,
        )
        async with self.sessionmaker() as session:
            session.add(run)
            await session.commit()
        return run.id

    async def _has_no_row(self, file_id: UUID) -> bool:
        statement = select(ExtractionRun.id).where(ExtractionRun.file_id == file_id)
        try:
            async with self.sessionmaker() as session:
                return await session.scalar(statement) is None
        except SQLAlchemyError as error:
            _log_failure("database", error)
            return False

    def _remove(self, file_id: UUID, media_type: MediaType) -> None:
        try:
            file_path(self.settings.upload_dir, file_id, media_type).unlink(missing_ok=True)
        except OSError as error:
            _log_failure("upload removal", error)

    async def _record(
        self, run_id: UUID, outcome: ExtractionOutcome, checks: list[Check], *, discard: bool
    ) -> None:
        statement = (
            update(ExtractionRun)
            .where(ExtractionRun.id == run_id)
            .values(
                status=outcome.status,
                error_code=outcome.error_code,
                result=_storable(outcome.result.model_dump(mode="json"))
                if outcome.result
                else None,
                checks=[check.model_dump() for check in checks],
                input_tokens=outcome.usage.input_tokens,
                output_tokens=outcome.usage.output_tokens,
                cache_read_input_tokens=outcome.usage.cache_read_input_tokens,
                cache_creation_input_tokens=outcome.usage.cache_creation_input_tokens,
                cost_usd=outcome.cost_usd,
                latency_ms=outcome.latency_ms,
            )
            .returning(ExtractionRun.id)
        )
        if discard:
            # Only a row with a file can carry the stamp; a sample's has none.
            stamp = case((ExtractionRun.file_id.is_not(None), func.now()))
            statement = statement.values(file_deleted_at=stamp)
        async with self.sessionmaker() as session:
            (await session.execute(statement)).scalar_one()
            await session.commit()


def _storable(value: object, field: str = "") -> object:
    """As stored: without what Postgres refuses, and with contact details masked."""
    if isinstance(value, str):
        text = _UNSTORABLE.sub("", value)
        return mask_text(text) if field in _MASKED else text
    if isinstance(value, list):
        return [_storable(item, field) for item in cast(list[object], value)]
    if isinstance(value, dict):
        items = cast(dict[str, object], value).items()
        return {key: _storable(item, key) for key, item in items}
    return value


def _not_live(
    reason: Reason, sample: DocumentSample | None, run_id: UUID | None = None
) -> ExtractResponse:
    # A stored run answers only for its own sample: for an upload it would mislead.
    if sample is None:
        return ExtractResponse(mode="unavailable", reason=reason)
    stored = sample.stored_run
    return ExtractResponse(
        mode="replay",
        reason=reason,
        stored_run_source=stored.source,
        stored_run_recorded_on=stored.recorded_on,
        status="ok",
        document=DocumentInfo(
            url=f"/sample-documents/{sample.id}",
            media_type=sample.media_type,
            pages=sample.pages,
            size_bytes=sample.path.stat().st_size,
        ),
        result=stored.result,
        checks=run_checks(stored.result, today=datetime.now(UTC).date()),
        model=stored.model,
        usage=stored.usage,
        cost_usd=None if stored.cost_usd is None else f"{stored.cost_usd:.6f}",
        latency_ms=stored.latency_ms,
        run_id=run_id,
    )


async def stored_media_type(
    sessionmaker: async_sessionmaker[AsyncSession], file_id: UUID
) -> MediaType | None:
    """The type of an upload that is still kept, from its row."""
    statement = select(ExtractionRun.media_type).where(
        ExtractionRun.file_id == file_id, ExtractionRun.file_deleted_at.is_(None)
    )
    async with sessionmaker() as session:
        return cast("MediaType | None", await session.scalar(statement))


def _log_failure(what: str, error: Exception) -> None:
    # Only the type: messages can quote a row, a connection or a path.
    logger.error("Extraction %s failed: %s", what, type(error).__name__)
