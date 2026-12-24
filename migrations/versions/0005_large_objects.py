"""large objects are not for every login

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-24

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# PostgreSQL lets everyone make a large object. A login that has made one owns it, and the
# commands that keep the app's and the MCP server's logins refuse a role that owns something:
# every later deploy would fail. Nothing here stores large objects.
#
# Only a superuser may revoke on the catalog's functions; anyone else is warned and nothing
# changes. In production the migrations run as one.
LARGE_OBJECT_MAKERS = "lo_create(oid), lo_creat(integer), lo_from_bytea(oid, bytea)"


def upgrade() -> None:
    op.execute(f"REVOKE EXECUTE ON FUNCTION {LARGE_OBJECT_MAKERS} FROM PUBLIC")


def downgrade() -> None:
    op.execute(f"GRANT EXECUTE ON FUNCTION {LARGE_OBJECT_MAKERS} TO PUBLIC")
