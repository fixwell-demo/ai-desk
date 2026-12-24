"""tenants, customers, jobs and the read-only views of the MCP server

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-24

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Roles belong to the cluster, not to a database: another database may have made this one,
# also while this migration runs. One that was there already is not taken on trust, since
# whatever it may do, the login of the MCP server may do.
CREATE_GROUP_ROLE = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'ai_desk_mcp_ro') THEN
        BEGIN
            CREATE ROLE ai_desk_mcp_ro NOLOGIN;
        EXCEPTION
            WHEN insufficient_privilege THEN
                RAISE EXCEPTION USING
                    ERRCODE = 'insufficient_privilege',
                    MESSAGE = 'role ai_desk_mcp_ro does not exist and this user may not '
                        'create it: create role ai_desk_mcp_ro NOLOGIN beforehand, or run '
                        'migrations as a role with CREATEROLE';
            WHEN duplicate_object OR unique_violation THEN
                NULL;
        END;
    END IF;
    IF EXISTS (
        SELECT FROM pg_catalog.pg_roles AS r
        WHERE r.rolname = 'ai_desk_mcp_ro' AND (
            r.rolcanlogin OR r.rolsuper OR r.rolcreaterole OR r.rolcreatedb
            OR r.rolreplication OR r.rolbypassrls
            OR EXISTS (SELECT FROM pg_catalog.pg_auth_members AS m WHERE m.member = r.oid)
        )
    ) THEN
        RAISE EXCEPTION 'role ai_desk_mcp_ro can log in, has special attributes or is a '
            'member of another role: remove that before migrating';
    END IF;
END
$$
"""

# A REVOKE by a user who may not revoke only warns, so what is left is looked at.
CHECK_REVOKED = """
DO $$
BEGIN
    IF has_database_privilege('public', current_database(), 'TEMPORARY') THEN
        RAISE EXCEPTION 'PUBLIC still has TEMPORARY on database %: the migration must run as '
            'the database owner', current_database();
    END IF;
    IF has_database_privilege('public', current_database(), 'CREATE') THEN
        RAISE EXCEPTION 'PUBLIC still has CREATE on database %: the migration must run as '
            'the database owner', current_database();
    END IF;
    IF has_schema_privilege('public', 'public', 'CREATE') THEN
        RAISE EXCEPTION 'PUBLIC still has CREATE on schema public: the migration must run as '
            'the database owner';
    END IF;
END
$$
"""

# The database has whatever name the deployment gave it, so the statement is built in SQL.
ON_THIS_DATABASE = """
DO $$
BEGIN
    EXECUTE format('{statement}', current_database());
END
$$
"""

# The tenant of the transaction. NULL, which matches no row, when `app.tenant_id` is unset,
# empty or not a UUID: the CASE keeps the cast away from anything that would make it fail.
# Compared as uuid, not as text, so that the tenant indexes can be used.
TENANT = """CASE
        WHEN pg_catalog.pg_input_is_valid(current_setting('app.tenant_id', true), 'uuid')
        THEN current_setting('app.tenant_id', true)::uuid
    END"""

# security_barrier: no condition of the caller's is evaluated on a row before the tenant
# filter has passed it. Not security_invoker: the views read with their owner's rights, so
# the reader needs none on the tables.
# S608: the only thing put into these statements is the constant above.
CUSTOMERS_VIEW = f"""
CREATE VIEW mcp.customers WITH (security_barrier = true) AS
SELECT
    c.id,
    c.name,
    -- A short value would be shown whole, or nearly: then nothing of it is.
    CASE WHEN length(substring(c.email FROM '^(.*)@')) >= 3 THEN left(c.email, 1) ELSE '' END
        || '***' || coalesce(substring(c.email FROM '@[^@]*$'), '') AS email_masked,
    CASE
        WHEN length(regexp_replace(c.phone, '[^0-9]', '', 'g')) >= 7
        THEN '***-**' || right(regexp_replace(c.phone, '[^0-9]', '', 'g'), 2)
        ELSE '***'
    END AS phone_masked,
    c.town,
    (
        SELECT count(*) FROM public.jobs AS j
        WHERE j.tenant_id = c.tenant_id AND j.customer_id = c.id AND j.status <> 'done'
    ) AS open_jobs
FROM public.customers AS c
WHERE c.tenant_id = {TENANT}
"""  # noqa: S608

JOBS_VIEW = f"""
CREATE VIEW mcp.jobs WITH (security_barrier = true) AS
SELECT j.id, j.customer_id, j.category, j.status, j.scheduled_for, j.description
FROM public.jobs AS j
WHERE j.tenant_id = {TENANT}
"""  # noqa: S608


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tenants")),
        sa.UniqueConstraint("slug", name=op.f("uq_tenants_slug")),
    )
    op.create_table(
        "customers",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("phone", sa.Text(), nullable=False),
        sa.Column("address", sa.Text(), nullable=False),
        sa.Column("town", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_customers_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customers")),
        sa.UniqueConstraint("tenant_id", "id", name=op.f("uq_customers_tenant_id")),
    )
    op.create_index(op.f("ix_customers_tenant_id"), "customers", ["tenant_id"])
    op.create_table(
        "jobs",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("scheduled_for", sa.Date(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "category IN ('plumbing', 'electrical', 'cleaning', 'appliance_repair')",
            name=op.f("ck_jobs_category_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('scheduled', 'in_progress', 'done')",
            name=op.f("ck_jobs_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_jobs_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name=op.f("fk_jobs_tenant_id_customers"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_jobs")),
    )
    op.create_index("ix_jobs_tenant_id_status", "jobs", ["tenant_id", "status"])

    op.execute("CREATE SCHEMA mcp")
    op.execute(CUSTOMERS_VIEW)
    op.execute(JOBS_VIEW)

    # PostgreSQL lets everyone make temporary tables in a database. CREATE on the database
    # and on `public` is not given by default since version 15, but an upgraded or adjusted
    # server may still do so.
    op.execute(
        ON_THIS_DATABASE.format(statement="REVOKE TEMPORARY, CREATE ON DATABASE %I FROM PUBLIC")
    )
    op.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    op.execute(CHECK_REVOKED)

    # All the role gets. The login that the MCP server uses is a member of it and is made
    # outside the migrations (`python -m ai_desk.tenants ensure-login-role`): it has a password.
    op.execute(CREATE_GROUP_ROLE)
    op.execute("GRANT USAGE ON SCHEMA mcp TO ai_desk_mcp_ro")
    op.execute("GRANT SELECT ON mcp.customers, mcp.jobs TO ai_desk_mcp_ro")


def downgrade() -> None:
    # The grants on the views and the schema go with them.
    op.execute("DROP VIEW mcp.jobs, mcp.customers")
    op.execute("DROP SCHEMA mcp")
    op.drop_table("jobs")
    op.drop_table("customers")
    op.drop_table("tenants")
    # PostgreSQL's default. CREATE is not one, so it stays revoked.
    op.execute(ON_THIS_DATABASE.format(statement="GRANT TEMPORARY ON DATABASE %I TO PUBLIC"))
    # ai_desk_mcp_ro stays: it belongs to the cluster, and another database may be using it.
