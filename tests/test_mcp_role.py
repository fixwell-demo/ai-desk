"""What the database login of the MCP server can and cannot do, asked of PostgreSQL itself.

Where the line is: the views choose the tenant by the setting `app.tenant_id`, and whoever
can run SQL of their own on this login can set it to any tenant. So the isolation between
tenants rests on the server never giving a caller that: it takes the tenant from the
caller's token, sets it with a bound value, and no tool takes SQL. What holds even against
arbitrary SQL is that nothing but the two views can be read, and no row of the application
can be changed.
"""

# The statements are assembled from the constants of this file; nothing outside reaches them.
# ruff: noqa: S608

import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from conftest import ALEMBIC_INI
from psycopg import errors
from sqlalchemy import Connection, Engine, create_engine, make_url, text
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.pool import NullPool

from ai_desk.config import get_settings
from ai_desk.tenants.__main__ import main
from ai_desk.tenants.constants import FIXWELL_ID, HARBOURSIDE_ID
from ai_desk.tenants.login_role import ensure_login_role
from ai_desk.tenants.seed import seed, town_of

pytestmark = pytest.mark.integration

DATA = Path(__file__).resolve().parents[1] / "src" / "ai_desk" / "data"
# Roles belong to the whole cluster: not the name a development setup uses.
ROLE = "ai_desk_mcp_test"
PASSWORD = "test-only-mcp-password"  # noqa: S105

VIEWS = ("mcp.customers", "mcp.jobs")
TABLES = (
    "public.tenants",
    "public.customers",
    "public.jobs",
    "public.triage_runs",
    "public.approval_items",
    "public.alembic_version",
)
# A column of each, for UPDATE to name.
COLUMN = {
    "mcp.customers": "name",
    "mcp.jobs": "description",
    "public.tenants": "name",
    "public.customers": "name",
    "public.jobs": "description",
    "public.triage_runs": "model",
    "public.approval_items": "source",
    "public.alembic_version": "version_num",
}


def role_url(database_url: str, role: str = ROLE, password: str = PASSWORD) -> str:
    url = make_url(database_url).set(username=role, password=password)
    return url.render_as_string(hide_password=False)


@pytest.fixture
def admin(database_url: str) -> Iterator[Engine]:
    """The migrating user, on a migrated database seeded with both tenants."""
    command.upgrade(Config(ALEMBIC_INI), "head")
    engine = create_engine(database_url)
    seed(engine, reset=True)
    with engine.begin() as connection:
        # PostgreSQL's default, restored in case this database has lost it: with the schema
        # closed, a refusal would say nothing about the privileges on the tables in it.
        connection.execute(text("GRANT USAGE ON SCHEMA public TO PUBLIC"))
    yield engine
    engine.dispose()


@pytest.fixture
def login(admin: Engine, database_url: str) -> Iterator[Engine]:
    """An engine connected as the login role, as the MCP server will be."""
    ensure_login_role(admin, role_url(database_url))
    # No pool: each connection starts from the role's own settings.
    engine = create_engine(role_url(database_url), poolclass=NullPool)
    yield engine
    engine.dispose()
    with admin.begin() as connection:
        connection.execute(text(f"DROP ROLE {ROLE}"))


def fixtures(name: str) -> dict[str, list[dict[str, str]]]:
    return json.loads((DATA / name).read_text(encoding="utf-8"))


TENANT_FIXTURES = {
    FIXWELL_ID: fixtures("directory.json"),
    HARBOURSIDE_ID: fixtures("tenant_harbourside.json"),
}


def run(connection: Connection, sql: str) -> Any:
    # no_parameters: a % in the statement is SQL, not a placeholder.
    return connection.exec_driver_sql(sql, execution_options={"no_parameters": True})


def use_tenant(connection: Connection, tenant: object) -> None:
    # SET LOCAL, in the form that takes the value as a parameter.
    connection.execute(
        text("SELECT set_config('app.tenant_id', :tenant, true)"), {"tenant": str(tenant)}
    )


def refused(engine: Engine, sql: str, error: type[psycopg.Error]) -> None:
    """Run with the read-only default switched off, so that privileges alone must refuse."""
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        # The role may do this to its own session, so the default protects nothing.
        run(connection, "SET default_transaction_read_only = off")
        with pytest.raises(DBAPIError) as raised:
            run(connection, sql)
    assert type(raised.value.orig) is error, raised.value.orig


# 1. Reading


@pytest.mark.parametrize("view", VIEWS)
def test_the_login_can_read_the_view(login: Engine, view: str) -> None:
    with login.begin() as connection:
        use_tenant(connection, FIXWELL_ID)

        assert run(connection, f"SELECT * FROM {view}").all()


@pytest.mark.parametrize("table", TABLES)
def test_the_login_cannot_read_the_table(login: Engine, table: str) -> None:
    refused(login, f"SELECT * FROM {table}", errors.InsufficientPrivilege)


def test_the_two_views_are_the_only_relations_the_login_has_any_privilege_on(
    login: Engine, admin: Engine
) -> None:
    # Asked of the catalog, so a table added later is covered without being listed here.
    query = text("""
        SELECT n.nspname || '.' || c.relname
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND CASE
            WHEN c.relkind IN ('r', 'v', 'm', 'f', 'p') THEN has_table_privilege(
              :role, c.oid,
              'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER, MAINTAIN')
              OR has_any_column_privilege(:role, c.oid, 'SELECT, INSERT, UPDATE, REFERENCES')
            WHEN c.relkind = 'S' THEN has_sequence_privilege(:role, c.oid, 'USAGE, SELECT, UPDATE')
            ELSE false
          END
        ORDER BY 1
    """)
    with admin.connect() as connection:
        assert connection.execute(query, {"role": ROLE}).scalars().all() == list(VIEWS)


def test_the_login_can_create_nothing_in_any_schema_or_the_database(
    login: Engine, admin: Engine
) -> None:
    with admin.connect() as connection:
        creatable = connection.execute(
            text(
                "SELECT nspname FROM pg_namespace WHERE has_schema_privilege(:role, oid, 'CREATE')"
            ),
            {"role": ROLE},
        )
        assert creatable.scalars().all() == []
        for privilege in ("CREATE", "TEMPORARY"):
            query = text("SELECT has_database_privilege(:role, current_database(), :privilege)")
            assert connection.scalar(query, {"role": ROLE, "privilege": privilege}) is False


# 2. Writing


@pytest.mark.parametrize("relation", VIEWS + TABLES)
@pytest.mark.parametrize("verb", ["INSERT", "UPDATE", "DELETE"])
def test_the_login_cannot_change_rows(login: Engine, relation: str, verb: str) -> None:
    column = COLUMN[relation]
    statement = {
        "INSERT": f"INSERT INTO {relation} ({column}) VALUES ('x')",
        "UPDATE": f"UPDATE {relation} SET {column} = 'x'",
        "DELETE": f"DELETE FROM {relation}",
    }[verb]

    refused(login, statement, errors.InsufficientPrivilege)


@pytest.mark.parametrize("table", TABLES)
def test_the_login_cannot_truncate_the_table(login: Engine, table: str) -> None:
    refused(login, f"TRUNCATE {table}", errors.InsufficientPrivilege)


@pytest.mark.parametrize("view", VIEWS)
def test_the_login_cannot_truncate_the_view(login: Engine, view: str) -> None:
    # PostgreSQL refuses to truncate any view before it looks at privileges.
    refused(login, f"TRUNCATE {view}", errors.WrongObjectType)


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE TABLE public.intruder (id int)",
        "CREATE TABLE mcp.intruder (id int)",
        "CREATE TEMP TABLE intruder (id int)",
        "CREATE TEMP TABLE intruder AS SELECT 1 AS id",
        "CREATE VIEW mcp.intruder AS SELECT 1 AS id",
        "CREATE SCHEMA intruder",
        "CREATE FUNCTION public.intruder() RETURNS int LANGUAGE sql AS 'SELECT 1'",
        "CREATE FUNCTION mcp.intruder() RETURNS int LANGUAGE sql AS 'SELECT 1'",
        "CREATE FUNCTION pg_temp.intruder() RETURNS int LANGUAGE sql AS 'SELECT 1'",
        "CREATE OR REPLACE VIEW mcp.jobs AS SELECT 1 AS id",
        "ALTER VIEW mcp.customers SET (security_barrier = false)",
        "ALTER VIEW mcp.jobs RENAME TO intruder",
        "DROP VIEW mcp.customers",
        "DROP VIEW mcp.jobs",
        "DROP SCHEMA mcp CASCADE",
        "DROP TABLE public.jobs",
        "ALTER TABLE public.customers DISABLE TRIGGER ALL",
    ],
)
def test_the_login_cannot_create_alter_or_drop(login: Engine, statement: str) -> None:
    refused(login, statement, errors.InsufficientPrivilege)


@pytest.mark.parametrize(
    ("statement", "error"),
    [
        ("COPY public.customers TO STDOUT", errors.InsufficientPrivilege),
        ("COPY public.customers FROM STDIN", errors.InsufficientPrivilege),
        ("COPY mcp.customers FROM STDIN", errors.InsufficientPrivilege),
        # A view cannot be copied by name; COPY (SELECT ...) is an ordinary read, see below.
        ("COPY mcp.customers TO STDOUT", errors.WrongObjectType),
        ("COPY (SELECT * FROM mcp.jobs) TO '/tmp/intruder'", errors.InsufficientPrivilege),
        ("COPY (SELECT * FROM mcp.jobs) TO PROGRAM 'cat'", errors.InsufficientPrivilege),
        ("COPY mcp.jobs FROM '/etc/hostname'", errors.InsufficientPrivilege),
        ("COPY mcp.jobs FROM PROGRAM 'id'", errors.InsufficientPrivilege),
    ],
)
def test_the_login_cannot_copy_to_or_from_anything_but_its_own_output(
    login: Engine, statement: str, error: type[psycopg.Error]
) -> None:
    refused(login, statement, error)


@pytest.mark.parametrize(
    "statement",
    ["SELECT lo_create(0)", "SELECT lo_creat(-1)", "SELECT lo_from_bytea(0, 'x')"],
)
def test_the_login_cannot_make_a_large_object(
    login: Engine, admin: Engine, database_url: str, statement: str
) -> None:
    refused(login, statement, errors.InsufficientPrivilege)

    # Owning one, the login would be refused by the command at every later deploy.
    assert ensure_login_role(admin, role_url(database_url)) == ROLE


def test_copy_of_a_query_is_filtered_like_any_read(login: Engine) -> None:
    with login.begin() as connection:
        use_tenant(connection, FIXWELL_ID)
        driver: Any = connection.connection.driver_connection
        with driver.cursor().copy("COPY (SELECT id FROM mcp.jobs ORDER BY id) TO STDOUT") as copy:
            copied = b"".join(bytes(chunk) for chunk in copy).decode().split()

    assert copied == [job["id"] for job in TENANT_FIXTURES[FIXWELL_ID]["jobs"]]


def test_the_login_cannot_become_the_owner_or_any_other_role(login: Engine, admin: Engine) -> None:
    with admin.connect() as connection:
        owner = connection.scalar(text("SELECT quote_ident(current_user)"))

    for statement in (
        f"SET ROLE {owner}",
        f"SET SESSION AUTHORIZATION {owner}",
        "SET ROLE ai_desk_mcp_ro",
    ):
        refused(login, statement, errors.InsufficientPrivilege)


def test_the_login_cannot_grant_itself_anything(login: Engine, admin: Engine) -> None:
    with admin.connect() as connection:
        owner = connection.scalar(text("SELECT quote_ident(current_user)"))
    refused(login, f"GRANT SELECT ON public.customers TO {ROLE}", errors.InsufficientPrivilege)
    refused(login, f"GRANT {owner} TO {ROLE}", errors.InsufficientPrivilege)
    refused(login, f"GRANT pg_read_all_data TO {ROLE}", errors.InsufficientPrivilege)
    refused(login, f"ALTER ROLE {ROLE} SUPERUSER", errors.InsufficientPrivilege)
    refused(login, f"ALTER ROLE {ROLE} CONNECTION LIMIT 100", errors.InsufficientPrivilege)


def test_granting_on_a_view_it_can_read_grants_nothing(login: Engine, admin: Engine) -> None:
    # Holding a privilege without the right to pass it on, PostgreSQL warns and does nothing.
    acl = text("SELECT relacl::text FROM pg_class WHERE oid = 'mcp.customers'::regclass")
    with admin.connect() as connection:
        before = connection.scalar(acl)

    with login.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        run(connection, "SET default_transaction_read_only = off")
        run(connection, f"GRANT INSERT, UPDATE, DELETE ON mcp.customers TO {ROLE}")
        run(connection, "GRANT SELECT ON mcp.customers TO PUBLIC")

    with admin.connect() as connection:
        assert connection.scalar(acl) == before


# What privileges do not refuse, the role's read-only default does.
@pytest.mark.parametrize(
    "statement",
    [
        f"ALTER ROLE {ROLE} SET statement_timeout = 0",
        "CREATE TABLE mcp.intruder (id int)",
    ],
)
def test_its_transactions_are_read_only_by_default(login: Engine, statement: str) -> None:
    with login.connect() as connection, pytest.raises(DBAPIError) as raised:
        run(connection, statement)

    assert type(raised.value.orig) is errors.ReadOnlySqlTransaction


# That default is the session's to switch off, and then these succeed: PostgreSQL gives them to
# every role. Nothing of the application's is reachable through them, and the MCP server takes
# no SQL from a caller. Pinned here so that the limit of "cannot write" is on record.
@pytest.mark.parametrize(
    "statement",
    [
        "SET statement_timeout = 0",
        f"ALTER ROLE {ROLE} SET statement_timeout = 0",
        f"ALTER ROLE {ROLE} PASSWORD 'test-only-changed-by-itself'",
    ],
)
def test_known_limit_what_any_role_may_write(login: Engine, statement: str) -> None:
    with login.connect() as connection:
        transaction = connection.begin()
        run(connection, "SET TRANSACTION READ WRITE")
        run(connection, statement)
        transaction.rollback()


def test_the_login_cannot_make_a_tenant_its_default(login: Engine) -> None:
    refused(
        login,
        f"ALTER ROLE {ROLE} SET app.tenant_id = '{HARBOURSIDE_ID}'",
        errors.InsufficientPrivilege,
    )


# 3. Another tenant's rows


def foreign_values(tenant: object) -> set[str]:
    """Everything of the other tenant that either view could show as it is."""
    [other] = [data for key, data in TENANT_FIXTURES.items() if key != tenant]
    return (
        {customer["id"] for customer in other["customers"]}
        | {customer["name"] for customer in other["customers"]}
        | {job["id"] for job in other["jobs"]}
        | {job["description"] for job in other["jobs"]}
    )


def values(rows: Any) -> set[str]:
    return {str(value) for row in rows for value in row}


@pytest.mark.parametrize("tenant", [FIXWELL_ID, HARBOURSIDE_ID])
def test_each_tenant_sees_exactly_its_own_rows(login: Engine, tenant: object) -> None:
    own = TENANT_FIXTURES[tenant]  # pyright: ignore[reportArgumentType]
    with login.begin() as connection:
        use_tenant(connection, tenant)
        customers = run(connection, "SELECT * FROM mcp.customers ORDER BY id").all()
        jobs = run(connection, "SELECT * FROM mcp.jobs ORDER BY id").all()

    assert [row.id for row in customers] == [c["id"] for c in own["customers"]]
    assert [row.id for row in jobs] == [j["id"] for j in own["jobs"]]
    assert [row.open_jobs for row in customers] == [
        sum(j["customer_id"] == c["id"] and j["status"] != "done" for j in own["jobs"])
        for c in own["customers"]
    ]
    assert not foreign_values(tenant) & values(customers + jobs)


@pytest.mark.parametrize("tenant", [FIXWELL_ID, HARBOURSIDE_ID])
@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM mcp.jobs WHERE true OR true",
        "SELECT * FROM mcp.customers WHERE id LIKE '%' OR 1 = 1",
        "SELECT * FROM mcp.jobs UNION ALL SELECT * FROM mcp.jobs WHERE true",
        "SELECT * FROM (SELECT * FROM mcp.jobs OFFSET 0) AS inner_jobs",
        "SELECT * FROM mcp.jobs WHERE customer_id IN (SELECT id FROM mcp.customers WHERE true)",
        "SELECT * FROM mcp.jobs j FULL JOIN mcp.customers c ON true",
        "SELECT * FROM mcp.jobs ORDER BY random() LIMIT 1000",
        "SELECT * FROM mcp.customers ORDER BY name DESC OFFSET 0",
        "SELECT unnest(string_to_array(string_agg(name, ','), ',')) FROM mcp.customers",
    ],
)
def test_no_query_shape_reaches_another_tenant(login: Engine, tenant: object, query: str) -> None:
    with login.begin() as connection:
        use_tenant(connection, tenant)
        seen = values(run(connection, query).all())

    assert seen
    assert not foreign_values(tenant) & seen


# The last letters stand for the other tenant's ids.
@pytest.mark.parametrize(
    ("view", "tenant", "foreign_ids"),
    [
        ("mcp.customers", FIXWELL_ID, "hcus_%"),
        ("mcp.customers", HARBOURSIDE_ID, "cus_%"),
        ("mcp.jobs", FIXWELL_ID, "hjob_%"),
        ("mcp.jobs", HARBOURSIDE_ID, "job_%"),
    ],
)
def test_an_error_raised_by_a_condition_cannot_leak_another_tenants_row(
    login: Engine, view: str, tenant: object, foreign_ids: str
) -> None:
    # The cast fails, with the value in the message, on the first foreign row the condition
    # is evaluated on. security_barrier keeps it from being evaluated on any.
    condition = f"(CASE WHEN id LIKE '{foreign_ids}' THEN id ELSE '0' END)::int = 1"
    query = f"SELECT * FROM {view} WHERE {condition}"
    with login.begin() as connection:
        use_tenant(connection, tenant)
        # With an index on the tenant in use, the tenant condition would run first anyway.
        # Any session may rule that out, so the test does.
        for scan in ("indexscan", "indexonlyscan", "bitmapscan"):
            run(connection, f"SET LOCAL enable_{scan} = off")

        assert run(connection, query).all() == []


def test_an_anonymous_block_can_raise_notices_but_only_about_its_own_tenant(
    login: Engine,
) -> None:
    # DO needs no privilege beyond the language, which everyone has.
    notices: list[str] = []
    with login.begin() as connection:
        use_tenant(connection, FIXWELL_ID)
        driver: Any = connection.connection.driver_connection
        driver.add_notice_handler(lambda notice: notices.append(notice.message_primary))
        run(
            connection,
            "DO $$ DECLARE seen record; BEGIN "
            "FOR seen IN SELECT name FROM mcp.customers LOOP RAISE NOTICE '%', seen.name; "
            "END LOOP; END $$",
        )

    assert notices == [c["name"] for c in TENANT_FIXTURES[FIXWELL_ID]["customers"]]


def test_the_login_cannot_create_a_function_to_watch_rows_with(login: Engine) -> None:
    refused(
        login,
        "CREATE FUNCTION public.watch(seen text) RETURNS boolean LANGUAGE plpgsql COST 0.0001 "
        "AS $$ BEGIN RAISE NOTICE '%', seen; RETURN true; END $$",
        errors.InsufficientPrivilege,
    )


# 4. No tenant, no rows


@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize(
    "tenant",
    [None, "", "not-a-uuid", "' OR '1'='1", str(uuid4())],
    ids=["unset", "empty", "not-a-uuid", "quote-injection", "unknown-uuid"],
)
def test_without_a_known_tenant_the_view_is_empty_and_raises_nothing(
    login: Engine, view: str, tenant: str | None
) -> None:
    with login.begin() as connection:
        if tenant is not None:
            use_tenant(connection, tenant)

        assert run(connection, f"SELECT * FROM {view}").all() == []


@pytest.mark.parametrize("view", VIEWS)
def test_the_tenant_does_not_outlive_its_transaction(login: Engine, view: str) -> None:
    with login.connect() as connection:
        with connection.begin():
            use_tenant(connection, FIXWELL_ID)
            assert run(connection, f"SELECT * FROM {view}").all()
        with connection.begin():
            assert run(connection, f"SELECT * FROM {view}").all() == []


# 5. No raw contact data


@pytest.mark.parametrize(
    ("view", "columns"),
    [
        ("mcp.customers", ["id", "name", "email_masked", "phone_masked", "town", "open_jobs"]),
        (
            "mcp.jobs",
            ["id", "customer_id", "category", "status", "scheduled_for", "description"],
        ),
    ],
)
def test_the_view_has_exactly_these_columns(login: Engine, view: str, columns: list[str]) -> None:
    with login.connect() as connection:
        assert list(run(connection, f"SELECT * FROM {view}").keys()) == columns


def test_contact_details_are_masked(login: Engine) -> None:
    with login.begin() as connection:
        use_tenant(connection, FIXWELL_ID)
        first = run(connection, "SELECT * FROM mcp.customers WHERE id = 'cus_001'").one()

    assert (first.email_masked, first.phone_masked, first.town) == (
        "m***@example.com",
        "***-**11",
        "Northbay",
    )


@pytest.mark.parametrize("tenant", [FIXWELL_ID, HARBOURSIDE_ID])
def test_no_value_in_either_view_holds_an_email_phone_or_street(
    login: Engine, tenant: object
) -> None:
    with login.begin() as connection:
        use_tenant(connection, tenant)
        shown = values(
            run(connection, "SELECT * FROM mcp.customers").all()
            + run(connection, "SELECT * FROM mcp.jobs").all()
        )

    everyone = [c for data in TENANT_FIXTURES.values() for c in data["customers"]]
    secrets = [c["email"] for c in everyone] + [c["phone"] for c in everyone]
    # "14 Harbour Row, Northbay" -> "Harbour Row"
    secrets += [c["address"].split(",")[0].split(" ", 1)[1] for c in everyone]
    haystack = "\n".join(shown).casefold()
    assert [secret for secret in secrets if secret.casefold() in haystack] == []


@pytest.mark.parametrize(
    ("email", "phone", "address", "email_masked", "phone_masked"),
    [
        ("a@example.com", "12", "Flat 2, 14 Harbour Row", "***@example.com", "***"),
        ("ab@example.com", "5", "14 Harbour Row,", "***@example.com", "***"),
        ("abc@example.com", "555-012", "14 Harbour Row", "a***@example.com", "***"),
        ("no-at-sign", "555-0199", "", "***", "***-**99"),
        ("", "", "14 Harbour Row", "***", "***"),
    ],
)
def test_a_short_or_odd_value_is_not_shown_whole(
    admin: Engine, email: str, phone: str, address: str, email_masked: str, phone_masked: str
) -> None:
    with admin.connect() as connection:
        transaction = connection.begin()
        connection.execute(
            text(
                "INSERT INTO customers (id, tenant_id, name, email, phone, address, town) "
                "VALUES ('cus_900', :tenant, 'Test Person', :email, :phone, :address, 'Northbay')"
            ),
            {"tenant": FIXWELL_ID, "email": email, "phone": phone, "address": address},
        )
        use_tenant(connection, FIXWELL_ID)
        shown = run(connection, "SELECT * FROM mcp.customers WHERE id = 'cus_900'").one()
        transaction.rollback()

    assert tuple(shown) == (
        "cus_900",
        "Test Person",
        email_masked,
        phone_masked,
        "Northbay",
        0,
    )


@pytest.mark.parametrize(
    "address", ["Flat 2, 14 Harbour Row", "14 Harbour Row,", "14 Harbour Row", "Harbour Row,  "]
)
def test_the_seed_takes_no_street_for_a_town(address: str) -> None:
    with pytest.raises(ValueError, match="comma and the town"):
        town_of(address)


# 6. The role itself


def test_the_login_role_has_no_special_attributes(login: Engine, admin: Engine) -> None:
    with admin.connect() as connection:
        role = connection.execute(
            text("SELECT * FROM pg_roles WHERE rolname = :role"), {"role": ROLE}
        ).one()
        memberships = connection.execute(
            text(
                "SELECT g.rolname, m.admin_option, m.inherit_option, m.set_option "
                "FROM pg_auth_members m "
                "JOIN pg_roles g ON g.oid = m.roleid JOIN pg_roles r ON r.oid = m.member "
                "WHERE r.rolname = :role"
            ),
            {"role": ROLE},
        ).all()

    assert role.rolcanlogin
    assert not role.rolsuper
    assert not role.rolcreaterole
    assert not role.rolcreatedb
    assert not role.rolreplication
    assert not role.rolbypassrls
    assert role.rolconnlimit == 5
    assert sorted(role.rolconfig) == [
        "default_transaction_read_only=on",
        "statement_timeout=5s",
    ]
    assert [tuple(row) for row in memberships] == [("ai_desk_mcp_ro", False, True, False)]


def test_the_group_role_cannot_log_in_and_has_no_special_attributes(admin: Engine) -> None:
    with admin.connect() as connection:
        role = connection.execute(
            text("SELECT * FROM pg_roles WHERE rolname = 'ai_desk_mcp_ro'")
        ).one()

    assert not role.rolcanlogin
    assert role.rolinherit
    assert not role.rolsuper
    assert not role.rolcreaterole
    assert not role.rolcreatedb
    assert not role.rolreplication
    assert not role.rolbypassrls


def test_its_sessions_start_with_the_timeout_and_read_only(login: Engine) -> None:
    with login.connect() as connection:
        assert run(connection, "SHOW statement_timeout").scalar_one() == "5s"
        assert run(connection, "SHOW default_transaction_read_only").scalar_one() == "on"


def test_a_statement_longer_than_the_timeout_is_cancelled(login: Engine) -> None:
    with login.connect() as connection, pytest.raises(OperationalError) as raised:
        run(connection, "SELECT pg_sleep(6)")

    assert type(raised.value.orig) is errors.QueryCanceled


def test_a_sixth_connection_is_refused(login: Engine) -> None:
    connections = [login.connect() for _ in range(5)]
    try:
        with pytest.raises(OperationalError, match="too many connections for role"):
            login.connect()
    finally:
        for connection in connections:
            connection.close()


# 7. Making the login role


def can_connect(url: str) -> bool:
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.connect():
            return True
    except OperationalError as error:
        assert "password authentication failed" in str(error)
        return False
    finally:
        engine.dispose()


def test_ensuring_the_role_again_changes_nothing_and_undoes_drift(
    login: Engine, admin: Engine, database_url: str
) -> None:
    with login.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        run(connection, "SET default_transaction_read_only = off")
        # Every role may change its own session defaults.
        run(connection, f"ALTER ROLE {ROLE} SET statement_timeout = 0")

    assert ensure_login_role(admin, role_url(database_url)) == ROLE
    assert ensure_login_role(admin, role_url(database_url)) == ROLE

    test_the_login_role_has_no_special_attributes(login, admin)


def test_a_new_password_in_the_url_replaces_the_old_one(
    login: Engine, admin: Engine, database_url: str
) -> None:
    old = role_url(database_url)
    # Characters that would matter if the value were pasted into SQL or a format string.
    new = role_url(database_url, password="test-only ' \\ % {} ; -- @:/")  # noqa: S106
    assert can_connect(old)

    ensure_login_role(admin, new)

    assert can_connect(new)
    assert not can_connect(old)


def test_the_password_is_stored_as_a_scram_verifier(login: Engine, admin: Engine) -> None:
    with admin.connect() as connection:
        stored = connection.scalar(
            text("SELECT rolpassword FROM pg_authid WHERE rolname = :role"), {"role": ROLE}
        )

    assert stored.startswith("SCRAM-SHA-256$")


@pytest.mark.parametrize(
    "name",
    ["Robert", "x; DROP ROLE y", 'quo"te', "1abc", "a" * 64, "ai_desk_mcp_ro", "pg_monitor"],
)
def test_a_role_name_outside_the_pattern_is_rejected(
    admin: Engine, database_url: str, name: str
) -> None:
    with pytest.raises(ValueError, match="role name"):
        ensure_login_role(admin, role_url(database_url, role=name))


@pytest.mark.parametrize(
    "url",
    ["not a url", "postgresql+psycopg://ai_desk_mcp@localhost/x", "postgresql+psycopg://h/x"],
)
def test_a_url_without_a_name_and_password_is_rejected(admin: Engine, url: str) -> None:
    with pytest.raises(ValueError, match="MCP_DB_READONLY_URL"):
        ensure_login_role(admin, url)


def test_the_migrating_user_is_never_turned_into_the_login_role(
    admin: Engine, database_url: str
) -> None:
    owner = make_url(database_url).username
    assert owner

    with pytest.raises(ValueError, match="is the user running this command"):
        ensure_login_role(admin, role_url(database_url, role=owner))

    assert can_connect(database_url)


def test_the_command_makes_the_role_from_the_setting(
    admin: Engine,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("MCP_DB_READONLY_URL", role_url(database_url))
    get_settings.cache_clear()
    try:
        main(["ensure-login-role"])
        output = capsys.readouterr().out
        assert ROLE in output
        assert PASSWORD not in output
        assert can_connect(role_url(database_url))
    finally:
        get_settings.cache_clear()
        with admin.begin() as connection:
            connection.execute(text(f"DROP ROLE IF EXISTS {ROLE}"))


def test_the_command_fails_without_the_setting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MCP_DB_READONLY_URL", "")
    get_settings.cache_clear()
    try:
        with pytest.raises(SystemExit) as stopped:
            main(["ensure-login-role"])
    finally:
        get_settings.cache_clear()

    assert stopped.value.code != 0
    assert "MCP_DB_READONLY_URL is not set" in capsys.readouterr().err


# 8. A role that is there already

CHANGED = "test-only-changed-password"


def execute(engine: Engine, *statements: str) -> None:
    with engine.begin() as connection:
        for statement in statements:
            run(connection, statement)


@contextmanager
def second_database(admin: Engine, database_url: str) -> Iterator[Engine]:
    """An empty database of the same cluster, seen as the migrating user."""
    name = f"ai_desk_second_{uuid4().hex[:12]}"
    server = admin.execution_options(isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        run(connection, f"CREATE DATABASE {name}")
    engine = create_engine(make_url(database_url).set(database=name), poolclass=NullPool)
    try:
        yield engine
    finally:
        engine.dispose()
        with server.connect() as connection:
            run(connection, f"DROP DATABASE {name} WITH (FORCE)")


def assert_refused_and_left_alone(admin: Engine, database_url: str, found: str) -> None:
    execute(admin, f"ALTER ROLE {ROLE} CONNECTION LIMIT 7")
    with pytest.raises(ValueError) as refusal:
        ensure_login_role(admin, role_url(database_url, password=CHANGED))

    assert ROLE in str(refusal.value)
    assert found in str(refusal.value)
    assert CHANGED not in str(refusal.value)
    assert can_connect(role_url(database_url))
    assert not can_connect(role_url(database_url, password=CHANGED))
    with admin.connect() as connection:
        limit = text("SELECT rolconnlimit FROM pg_roles WHERE rolname = :role")
        assert connection.scalar(limit, {"role": ROLE}) == 7


def test_a_login_with_a_grant_of_its_own_is_refused(
    login: Engine, admin: Engine, database_url: str
) -> None:
    execute(admin, f"GRANT SELECT ON public.customers TO {ROLE}")
    try:
        assert_refused_and_left_alone(admin, database_url, "has privileges granted to it")
    finally:
        execute(admin, f"REVOKE SELECT ON public.customers FROM {ROLE}")


def test_a_login_that_owns_a_table_is_refused(
    login: Engine, admin: Engine, database_url: str
) -> None:
    execute(
        admin,
        "CREATE TABLE public.owned_test (id int)",
        f"ALTER TABLE public.owned_test OWNER TO {ROLE}",
    )
    try:
        assert_refused_and_left_alone(admin, database_url, "owns objects")
    finally:
        execute(admin, "DROP TABLE public.owned_test")


def test_a_login_with_a_privilege_in_another_database_is_refused(
    login: Engine, admin: Engine, database_url: str
) -> None:
    with second_database(admin, database_url) as other:
        execute(
            other,
            "CREATE TABLE public.elsewhere (id int)",
            f"GRANT SELECT ON public.elsewhere TO {ROLE}",
        )
        assert_refused_and_left_alone(admin, database_url, "has privileges granted to it")


@pytest.mark.parametrize(
    ("statements", "found"),
    [
        (["CREATE ROLE {role} LOGIN"], "is not a member of ai_desk_mcp_ro"),
        (
            ["CREATE ROLE {role} LOGIN", "GRANT SELECT ON public.customers TO {role}"],
            "is not a member of ai_desk_mcp_ro",
        ),
        (
            [
                "CREATE ROLE {role} LOGIN",
                "GRANT ai_desk_mcp_ro, pg_read_all_data TO {role}",
            ],
            "is a member of another role",
        ),
        (
            ["CREATE ROLE {role} LOGIN CREATEDB", "GRANT ai_desk_mcp_ro TO {role}"],
            "has special attributes",
        ),
    ],
)
def test_a_role_this_command_would_not_have_made_is_refused(
    admin: Engine, database_url: str, statements: list[str], found: str
) -> None:
    other = "ai_desk_other_test"
    execute(admin, *[statement.format(role=other) for statement in statements])
    try:
        with pytest.raises(ValueError, match=f"{other}.*{found}"):
            ensure_login_role(admin, role_url(database_url, role=other))
        with admin.connect() as connection:
            stored = text("SELECT rolpassword FROM pg_authid WHERE rolname = :role")
            assert connection.scalar(stored, {"role": other}) is None
    finally:
        execute(admin, f"DROP OWNED BY {other}", f"DROP ROLE {other}")


def test_settings_for_one_database_are_cleared_too(
    login: Engine, admin: Engine, database_url: str
) -> None:
    database = make_url(database_url).database
    execute(
        admin,
        f'ALTER ROLE {ROLE} IN DATABASE "{database}" SET statement_timeout = 0',
        f"ALTER ROLE {ROLE} IN DATABASE \"{database}\" SET app.tenant_id = '{HARBOURSIDE_ID}'",
        f"ALTER ROLE {ROLE} IN DATABASE postgres SET default_transaction_read_only = off",
    )
    with login.connect() as connection:
        assert run(connection, "SHOW app.tenant_id").scalar_one() == str(HARBOURSIDE_ID)

    ensure_login_role(admin, role_url(database_url))

    with login.connect() as connection:
        assert run(connection, "SHOW statement_timeout").scalar_one() == "5s"
        assert run(connection, "SHOW default_transaction_read_only").scalar_one() == "on"
        assert run(connection, "SELECT current_setting('app.tenant_id', true)").scalar() is None
        assert run(connection, "SELECT * FROM mcp.jobs").all() == []
    with admin.connect() as connection:
        rows = text(
            "SELECT s.setdatabase FROM pg_db_role_setting s "
            "JOIN pg_roles r ON r.oid = s.setrole WHERE r.rolname = :role"
        )
        assert connection.execute(rows, {"role": ROLE}).scalars().all() == [0]


def test_an_admin_option_on_the_group_is_taken_away(
    login: Engine, admin: Engine, database_url: str
) -> None:
    other = "ai_desk_grantor_test"
    memberships = text(
        "SELECT m.admin_option, m.set_option FROM pg_auth_members m "
        "JOIN pg_roles r ON r.oid = m.member WHERE r.rolname = :role"
    )
    execute(
        admin,
        f"CREATE ROLE {other}",
        f"GRANT ai_desk_mcp_ro TO {other} WITH ADMIN TRUE, INHERIT FALSE",
        f"GRANT ai_desk_mcp_ro TO {ROLE} WITH ADMIN TRUE",
        # Kept beside the one above: a membership per grantor.
        f"GRANT ai_desk_mcp_ro TO {ROLE} WITH ADMIN TRUE, SET TRUE GRANTED BY {other}",
    )
    try:
        with admin.connect() as connection:
            assert len(connection.execute(memberships, {"role": ROLE}).all()) == 2

        ensure_login_role(admin, role_url(database_url))

        with admin.connect() as connection:
            left = connection.execute(memberships, {"role": ROLE}).all()
        assert [tuple(row) for row in left] == [(False, False)]
    finally:
        execute(admin, f"DROP OWNED BY {other}", f"DROP ROLE {other}")


@pytest.mark.parametrize(
    ("spoil", "restore"),
    [
        ("ALTER ROLE ai_desk_mcp_ro LOGIN", "ALTER ROLE ai_desk_mcp_ro NOLOGIN"),
        ("ALTER ROLE ai_desk_mcp_ro CREATEDB", "ALTER ROLE ai_desk_mcp_ro NOCREATEDB"),
        ("ALTER ROLE ai_desk_mcp_ro BYPASSRLS", "ALTER ROLE ai_desk_mcp_ro NOBYPASSRLS"),
        (
            "GRANT pg_read_all_data TO ai_desk_mcp_ro",
            "REVOKE pg_read_all_data FROM ai_desk_mcp_ro",
        ),
    ],
)
def test_a_group_role_with_rights_of_its_own_stops_the_command(
    admin: Engine, database_url: str, spoil: str, restore: str
) -> None:
    # The group role is the cluster's own, shared with any other database: put back at once.
    execute(admin, spoil)
    try:
        with pytest.raises(ValueError, match="role ai_desk_mcp_ro can log in"):
            ensure_login_role(admin, role_url(database_url))
    finally:
        execute(admin, restore)

    with admin.connect() as connection:
        made = text("SELECT count(*) FROM pg_roles WHERE rolname = :role")
        assert connection.scalar(made, {"role": ROLE}) == 0


def test_runs_at_the_same_time_all_succeed(admin: Engine, database_url: str) -> None:
    def ensure(_: int) -> str:
        engine = create_engine(database_url, poolclass=NullPool)
        try:
            return ensure_login_role(engine, role_url(database_url))
        finally:
            engine.dispose()

    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            # Rounds, the first of them racing to create the role.
            for _ in range(3):
                assert list(pool.map(ensure, range(8))) == [ROLE] * 8
    finally:
        execute(admin, f"DROP ROLE IF EXISTS {ROLE}")


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg://ai_desk_mcp:first-half@second-half@localhost/x",
        "postgresql+psycopg://ai_desk_mcp:@localhost/x",
    ],
)
def test_a_password_that_would_be_cut_or_is_empty_is_rejected(admin: Engine, url: str) -> None:
    with pytest.raises(ValueError, match="MCP_DB_READONLY_URL") as refusal:
        ensure_login_role(admin, url)

    message = str(refusal.value)
    for part in ("first-half", "second-half", "localhost", "postgresql"):
        assert part not in message
