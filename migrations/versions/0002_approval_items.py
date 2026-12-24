"""approval items

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-24

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("triage_runs", sa.Column("source_event_id", sa.Uuid(), nullable=True))
    op.create_unique_constraint(
        op.f("uq_triage_runs_source_event_id"), "triage_runs", ["source_event_id"]
    )
    op.create_table(
        "approval_items",
        sa.Column("id", sa.Uuid(), server_default=sa.func.gen_random_uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("triage_run_id", sa.Uuid(), nullable=True),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_event_id", sa.Uuid(), nullable=True),
        sa.Column("inquiry", postgresql.JSONB(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.Column("draft_reply", sa.Text(), nullable=False),
        sa.Column("sender_verified", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "injection_markers",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("status", sa.Text(), server_default=sa.text("'pending'"), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_by", sa.Text(), nullable=True),
        sa.Column("decision_note", sa.Text(), nullable=True),
        sa.Column("final_reply", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "source IN ('automation', 'ops-app', 'seed')",
            name=op.f("ck_approval_items_source_valid"),
        ),
        sa.CheckConstraint(
            "(source = 'seed') = (triage_run_id IS NULL)",
            name=op.f("ck_approval_items_seed_iff_no_triage_run"),
        ),
        sa.CheckConstraint(
            "(source = 'seed') = (source_event_id IS NULL)",
            name=op.f("ck_approval_items_seed_iff_no_source_event"),
        ),
        sa.CheckConstraint(
            "length(draft_reply) > 0", name=op.f("ck_approval_items_draft_reply_not_empty")
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')",
            name=op.f("ck_approval_items_status_valid"),
        ),
        sa.CheckConstraint(
            "(status = 'pending') = (decided_at IS NULL)",
            name=op.f("ck_approval_items_pending_iff_undecided"),
        ),
        sa.CheckConstraint(
            "(decided_at IS NULL) = (decided_by IS NULL)",
            name=op.f("ck_approval_items_decided_at_and_by_together"),
        ),
        sa.CheckConstraint(
            "(status = 'approved') = (final_reply IS NOT NULL)",
            name=op.f("ck_approval_items_final_reply_iff_approved"),
        ),
        sa.ForeignKeyConstraint(
            ["triage_run_id"],
            ["triage_runs.id"],
            name=op.f("fk_approval_items_triage_run_id_triage_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_approval_items")),
        sa.UniqueConstraint("triage_run_id", name=op.f("uq_approval_items_triage_run_id")),
        sa.UniqueConstraint("source_event_id", name=op.f("uq_approval_items_source_event_id")),
    )
    # The queue lists the items of one status in the order they arrived.
    op.create_index(
        "ix_approval_items_status_created_at", "approval_items", ["status", "created_at"]
    )


def downgrade() -> None:
    # Dropping the table also drops its indexes and constraints.
    op.drop_table("approval_items")
    # The unique constraint goes with its column.
    op.drop_column("triage_runs", "source_event_id")
