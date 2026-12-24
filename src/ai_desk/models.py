from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    Numeric,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Predictable names let later migrations alter or drop constraints by name.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TriageRun(Base):
    """One live triage of a customer inquiry: run log, spend counter and rate limit.

    A row is written as `pending`, holding the most the run could cost, before Claude is
    called, and then updated. One that stays pending keeps that cost.
    """

    __tablename__ = "triage_runs"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'ok', 'refused', 'error')", name="status_valid"),
        CheckConstraint("(status = 'ok') = (result IS NOT NULL)", name="result_iff_ok"),
        CheckConstraint("input_tokens >= 0", name="input_tokens_non_negative"),
        CheckConstraint("output_tokens >= 0", name="output_tokens_non_negative"),
        CheckConstraint(
            "cache_read_input_tokens >= 0", name="cache_read_input_tokens_non_negative"
        ),
        CheckConstraint(
            "cache_creation_input_tokens >= 0", name="cache_creation_input_tokens_non_negative"
        ),
        CheckConstraint("cost_usd >= 0", name="cost_usd_non_negative"),
        CheckConstraint("latency_ms >= 0", name="latency_ms_non_negative"),
        Index("ix_triage_runs_ip_hash_created_at", "ip_hash", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, server_default=func.gen_random_uuid())
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    sample_id: Mapped[str | None] = mapped_column(Text)
    # The event a signed submission came from: one run of an event at a time, and a final
    # failure is remembered. Cleared when the event may run again.
    source_event_id: Mapped[UUID | None] = mapped_column(Uuid, unique=True)
    # none_as_null: otherwise Python None is stored as JSON `null`, which is not SQL NULL.
    inquiry: Mapped[dict[str, Any]] = mapped_column(JSONB(none_as_null=True))
    status: Mapped[str] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    tool_calls: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB(none_as_null=True), server_default=text("'[]'::jsonb")
    )
    model: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    cache_read_input_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    cache_creation_input_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), server_default=text("0"))
    latency_ms: Mapped[int] = mapped_column(Integer)
    # Hex digest only; a raw address is never stored.
    ip_hash: Mapped[str] = mapped_column(Text)


class ExtractionRun(Base):
    """One extraction of a scanned document: run log, spend counter and rate limit.

    A row is written as `pending`, holding the most the run could cost, before Claude is
    called, and then updated. One that stays pending keeps that cost.
    """

    __tablename__ = "extraction_runs"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'ok', 'refused', 'error')", name="status_valid"),
        CheckConstraint("(status = 'ok') = (result IS NOT NULL)", name="result_iff_ok"),
        CheckConstraint(
            "media_type IN ('image/png', 'image/jpeg', 'application/pdf')", name="media_type_valid"
        ),
        CheckConstraint("size_bytes >= 0", name="size_bytes_non_negative"),
        CheckConstraint("pages BETWEEN 1 AND 5", name="pages_in_range"),
        CheckConstraint(
            "file_deleted_at IS NULL OR file_id IS NOT NULL", name="file_deleted_at_needs_file_id"
        ),
        CheckConstraint("input_tokens >= 0", name="input_tokens_non_negative"),
        CheckConstraint("output_tokens >= 0", name="output_tokens_non_negative"),
        CheckConstraint(
            "cache_read_input_tokens >= 0", name="cache_read_input_tokens_non_negative"
        ),
        CheckConstraint(
            "cache_creation_input_tokens >= 0", name="cache_creation_input_tokens_non_negative"
        ),
        CheckConstraint("cost_usd >= 0", name="cost_usd_non_negative"),
        CheckConstraint("latency_ms >= 0", name="latency_ms_non_negative"),
        Index("ix_extraction_runs_ip_hash_created_at", "ip_hash", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, server_default=func.gen_random_uuid())
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    status: Mapped[str] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    sample_id: Mapped[str | None] = mapped_column(Text)
    # The stored upload; a sample has none. Kept after the file is purged, which is why the
    # database does not require exactly one of this and `sample_id`.
    file_id: Mapped[UUID | None] = mapped_column(Uuid, unique=True)
    file_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    media_type: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(Integer)
    pages: Mapped[int] = mapped_column(Integer)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    checks: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB(none_as_null=True), server_default=text("'[]'::jsonb")
    )
    model: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    cache_read_input_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    cache_creation_input_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), server_default=text("0"))
    latency_ms: Mapped[int] = mapped_column(Integer)
    # Hex digest only; a raw address is never stored.
    ip_hash: Mapped[str] = mapped_column(Text)


class ApprovalItem(Base):
    """A drafted reply waiting for a member of staff, and then their decision on it.

    Nothing is sent from here: the row only records the draft and the decision.
    """

    __tablename__ = "approval_items"
    __table_args__ = (
        CheckConstraint("source IN ('automation', 'ops-app', 'seed')", name="source_valid"),
        # Seeded examples were never triaged; everything else comes out of a run.
        CheckConstraint(
            "(source = 'seed') = (triage_run_id IS NULL)", name="seed_iff_no_triage_run"
        ),
        CheckConstraint(
            "(source = 'seed') = (source_event_id IS NULL)", name="seed_iff_no_source_event"
        ),
        CheckConstraint("length(draft_reply) > 0", name="draft_reply_not_empty"),
        CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="status_valid"),
        CheckConstraint(
            "(status = 'pending') = (decided_at IS NULL)", name="pending_iff_undecided"
        ),
        CheckConstraint(
            "(decided_at IS NULL) = (decided_by IS NULL)", name="decided_at_and_by_together"
        ),
        CheckConstraint(
            "(status = 'approved') = (final_reply IS NOT NULL)", name="final_reply_iff_approved"
        ),
        Index("ix_approval_items_status_created_at", "status", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, server_default=func.gen_random_uuid())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    triage_run_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("triage_runs.id", ondelete="CASCADE"), unique=True
    )
    source: Mapped[str] = mapped_column(Text)
    # Idempotency key: a redelivered event must not queue a second reply.
    source_event_id: Mapped[UUID | None] = mapped_column(Uuid, unique=True)
    inquiry: Mapped[dict[str, Any]] = mapped_column(JSONB(none_as_null=True))
    result: Mapped[dict[str, Any]] = mapped_column(JSONB(none_as_null=True))
    draft_reply: Mapped[str] = mapped_column(Text)
    sender_verified: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    injection_markers: Mapped[list[str]] = mapped_column(
        JSONB(none_as_null=True), server_default=text("'[]'::jsonb")
    )
    status: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[str | None] = mapped_column(Text)
    decision_note: Mapped[str | None] = mapped_column(Text)
    # Kept beside the draft: what was approved may differ from what was drafted.
    final_reply: Mapped[str | None] = mapped_column(Text)


class Tenant(Base):
    """A company whose customers and jobs the MCP server may show to that company only."""

    __tablename__ = "tenants"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    slug: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = (
        # What a job's foreign key points at, so that it cannot name another tenant's customer.
        UniqueConstraint("tenant_id", "id"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(Text)
    email: Mapped[str] = mapped_column(Text)
    phone: Mapped[str] = mapped_column(Text)
    address: Mapped[str] = mapped_column(Text)
    # Kept apart from the address: the views show it, and never read the address.
    town: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        CheckConstraint(
            "category IN ('plumbing', 'electrical', 'cleaning', 'appliance_repair')",
            name="category_valid",
        ),
        CheckConstraint("status IN ('scheduled', 'in_progress', 'done')", name="status_valid"),
        Index("ix_jobs_tenant_id_status", "tenant_id", "status"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("tenants.id", ondelete="CASCADE"))
    customer_id: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    scheduled_for: Mapped[date] = mapped_column(Date)
    description: Mapped[str] = mapped_column(Text)
