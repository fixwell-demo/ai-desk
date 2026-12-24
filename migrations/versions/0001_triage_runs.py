"""triage runs

Revision ID: 0001
Revises:
Create Date: 2026-12-24

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "triage_runs",
        sa.Column("id", sa.Uuid(), server_default=sa.func.gen_random_uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("sample_id", sa.Text(), nullable=True),
        sa.Column("inquiry", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column(
            "tool_calls",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "cache_read_input_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "cache_creation_input_tokens",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("cost_usd", sa.Numeric(12, 6), server_default=sa.text("0"), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("ip_hash", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'ok', 'refused', 'error')",
            name=op.f("ck_triage_runs_status_valid"),
        ),
        sa.CheckConstraint(
            "(status = 'ok') = (result IS NOT NULL)",
            name=op.f("ck_triage_runs_result_iff_ok"),
        ),
        sa.CheckConstraint(
            "input_tokens >= 0", name=op.f("ck_triage_runs_input_tokens_non_negative")
        ),
        sa.CheckConstraint(
            "output_tokens >= 0", name=op.f("ck_triage_runs_output_tokens_non_negative")
        ),
        sa.CheckConstraint(
            "cache_read_input_tokens >= 0",
            name=op.f("ck_triage_runs_cache_read_input_tokens_non_negative"),
        ),
        sa.CheckConstraint(
            "cache_creation_input_tokens >= 0",
            name=op.f("ck_triage_runs_cache_creation_input_tokens_non_negative"),
        ),
        sa.CheckConstraint("cost_usd >= 0", name=op.f("ck_triage_runs_cost_usd_non_negative")),
        sa.CheckConstraint("latency_ms >= 0", name=op.f("ck_triage_runs_latency_ms_non_negative")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_triage_runs")),
    )
    # Daily spend sums by time; the rate limit counts one visitor's rows within a window.
    op.create_index(op.f("ix_triage_runs_created_at"), "triage_runs", ["created_at"])
    op.create_index("ix_triage_runs_ip_hash_created_at", "triage_runs", ["ip_hash", "created_at"])


def downgrade() -> None:
    # Dropping the table also drops its indexes and constraints.
    op.drop_table("triage_runs")
