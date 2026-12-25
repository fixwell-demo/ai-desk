"""The login the running application gets in production, asked of PostgreSQL itself."""

# The statements are assembled from the constants of this file; nothing outside reaches them.
# ruff: noqa: S608

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from claude_replay import ReplayTransport, replay_client
from conftest import (
    ALEMBIC_INI,
    FIXWELL_TOKEN,
    ClientFactory,
    role_url,
)
from documents_support import cassette, make_png
from psycopg import errors
from runs_support import SKILLS
from signed import SECRETS, event, signed_get, signed_post
from sqlalchemy import Engine, create_engine, make_url, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from ai_desk.approvals.seed import seed as seed_approvals
from ai_desk.dbroles.__main__ import main
from ai_desk.dbroles.app_role import ensure_app_role
from ai_desk.replay import ReplayTransport as InteractionTransport
from ai_desk.triage.samples import load_samples

pytestmark = pytest.mark.integration

# Roles belong to the whole cluster: not the name a development setup uses.
ROLE = "ai_desk_app_test"
PASSWORD = "test-only-app-password"  # noqa: S105
TABLES = (
    "approval_items",
    "customers",
    "extraction_runs",
    "jobs",
    "tenants",
    "triage_runs",
)
DML = {"SELECT", "INSERT", "UPDATE", "DELETE"}


def app_url(database_url: str, password: str = PASSWORD) -> str:
    return role_url(database_url, ROLE, password)


def drop_role(engine: Engine, name: str = ROLE) -> None:
    with engine.begin() as connection:
        if connection.scalar(text("SELECT 1 FROM pg_roles WHERE rolname = :n"), {"n": name}):
            connection.execute(text(f"DROP OWNED BY {name}"))
            connection.execute(text(f"DROP ROLE {name}"))


@pytest.fixture
def admin(tenants_engine: Engine, runs_engine: Engine) -> Iterator[Engine]:
    seed_approvals(tenants_engine, reset=True)
    drop_role(tenants_engine)
    yield tenants_engine
    drop_role(tenants_engine)


@pytest.fixture
def url(admin: Engine, database_url: str) -> str:
    ensure_app_role(admin, app_url(database_url))
    return app_url(database_url)


@pytest.fixture
def login(url: str) -> Iterator[Engine]:
    engine = create_engine(url, poolclass=NullPool)
    yield engine
    engine.dispose()


def refused(engine: Engine, sql: str, error: type[psycopg.Error]) -> None:
    autocommit = engine.execution_options(isolation_level="AUTOCOMMIT")
    with autocommit.connect() as connection, pytest.raises(DBAPIError) as raised:
        connection.exec_driver_sql(sql, execution_options={"no_parameters": True})
    assert type(raised.value.orig) is error, raised.value.orig


def privileges(admin: Engine, role: str = ROLE) -> dict[str, set[str]]:
    """Effective privileges, PUBLIC's included, on every relation outside the catalogs."""
    query = text("""
        SELECT n.nspname || '.' || c.relname AS name, p.privilege
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        CROSS JOIN unnest(ARRAY[
            'SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER', 'MAINTAIN'
        ]) AS p(privilege)
        WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND c.relkind IN ('r', 'v', 'm', 'f', 'p')
          AND has_table_privilege(:role, c.oid, p.privilege)
    """)
    found: dict[str, set[str]] = {}
    with admin.connect() as connection:
        for row in connection.execute(query, {"role": role}):
            found.setdefault(row.name, set()).add(row.privilege)
    return found


# 1. What it has


def test_rows_of_the_application_tables_and_nothing_else(admin: Engine, url: str) -> None:
    assert privileges(admin) == {f"public.{table}": DML for table in TABLES}


def test_database_and_schemas(admin: Engine, url: str) -> None:
    with admin.connect() as connection:
        database = [
            name
            for name in ("CONNECT", "CREATE", "TEMPORARY")
            if connection.scalar(
                text("SELECT has_database_privilege(:r, current_database(), :p)"),
                {"r": ROLE, "p": name},
            )
        ]
        schemas = connection.execute(
            text("""
                SELECT nspname, privilege FROM pg_namespace
                CROSS JOIN unnest(ARRAY['USAGE', 'CREATE']) AS p(privilege)
                WHERE nspname IN ('public', 'mcp') AND has_schema_privilege(:r, oid, privilege)
            """),
            {"r": ROLE},
        ).all()
        sequences = connection.scalar(text("SELECT count(*) FROM pg_class WHERE relkind = 'S'"))

    assert database == ["CONNECT"]
    assert [tuple(row) for row in schemas] == [("public", "USAGE")]
    # Ids are UUIDs or given: there is no sequence to grant.
    assert sequences == 0


def test_it_is_an_ordinary_login(admin: Engine, url: str) -> None:
    with admin.connect() as connection:
        role = connection.execute(
            text("""
                SELECT rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, rolreplication,
                    rolbypassrls, rolconnlimit,
                    (SELECT count(*) FROM pg_auth_members m WHERE m.member = r.oid) AS memberships
                FROM pg_roles r WHERE rolname = :r
            """),
            {"r": ROLE},
        ).one()
        verifier = connection.scalar(
            text("SELECT rolpassword FROM pg_authid WHERE rolname = :r"), {"r": ROLE}
        )

    assert tuple(role) == (True, False, False, False, False, False, 20, 0)
    assert str(verifier).startswith("SCRAM-SHA-256$")


@pytest.mark.parametrize(
    ("statement", "error"),
    [
        ("CREATE TABLE public.mine (id int)", errors.InsufficientPrivilege),
        ("CREATE TEMPORARY TABLE mine (id int)", errors.InsufficientPrivilege),
        ("CREATE SCHEMA mine", errors.InsufficientPrivilege),
        ("DROP TABLE triage_runs", errors.InsufficientPrivilege),
        ("TRUNCATE triage_runs CASCADE", errors.InsufficientPrivilege),
        ("ALTER TABLE triage_runs ADD COLUMN extra int", errors.InsufficientPrivilege),
        ("SELECT * FROM mcp.customers", errors.InsufficientPrivilege),
        ("SELECT * FROM alembic_version", errors.InsufficientPrivilege),
        ("UPDATE alembic_version SET version_num = 'x'", errors.InsufficientPrivilege),
        ("COPY tenants TO PROGRAM 'cat'", errors.InsufficientPrivilege),
        ("CREATE ROLE ai_desk_app_test_other", errors.InsufficientPrivilege),
        ("CREATE DATABASE ai_desk_app_test_other", errors.InsufficientPrivilege),
        # A large object would make the login an owner, which the command then refuses.
        ("SELECT lo_create(0)", errors.InsufficientPrivilege),
        ("SELECT lo_creat(-1)", errors.InsufficientPrivilege),
        ("SELECT lo_from_bytea(0, 'x')", errors.InsufficientPrivilege),
    ],
)
def test_the_login_is_refused(login: Engine, statement: str, error: type[psycopg.Error]) -> None:
    refused(login, statement, error)


# 2. Running the command again


def test_after_trying_for_a_large_object_it_is_still_accepted(
    admin: Engine, url: str, login: Engine
) -> None:
    refused(login, "SELECT lo_create(0)", errors.InsufficientPrivilege)

    assert ensure_app_role(admin, url) == ROLE


def test_again_changes_nothing(admin: Engine, url: str) -> None:
    before = privileges(admin)

    assert ensure_app_role(admin, url) == ROLE
    assert privileges(admin) == before


def test_again_sets_the_new_password(admin: Engine, database_url: str, url: str) -> None:
    other = app_url(database_url, "test-only-another-password")

    ensure_app_role(admin, other)

    engine = create_engine(other, poolclass=NullPool)
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT current_user")) == ROLE
    engine.dispose()


def test_again_covers_a_table_added_since(admin: Engine, url: str) -> None:
    with admin.begin() as connection:
        connection.execute(text("CREATE TABLE public.added_later (id int)"))
    try:
        ensure_app_role(admin, url)

        assert privileges(admin)["public.added_later"] == DML
    finally:
        with admin.begin() as connection:
            connection.execute(text("DROP TABLE public.added_later"))


def test_again_takes_back_what_is_extra_on_those_tables(admin: Engine, url: str) -> None:
    with admin.begin() as connection:
        connection.execute(text(f"GRANT TRUNCATE, TRIGGER ON tenants TO {ROLE} WITH GRANT OPTION"))
        connection.execute(text(f"GRANT REFERENCES (id) ON jobs TO {ROLE}"))

    ensure_app_role(admin, url)

    assert privileges(admin)["public.tenants"] == DML
    with admin.connect() as connection:
        assert not connection.scalar(
            text("SELECT has_column_privilege(:r, 'jobs', 'id', 'REFERENCES')"), {"r": ROLE}
        )


# 3. What it refuses


def exists(admin: Engine, name: str) -> bool:
    with admin.connect() as connection:
        query = text("SELECT 1 FROM pg_roles WHERE rolname = :n")
        return connection.scalar(query, {"n": name}) is not None


@pytest.mark.parametrize(
    ("name", "password"),
    [
        ("Bad-Name", PASSWORD),
        ("pg_app", PASSWORD),
        ("ai_desk_mcp_ro", PASSWORD),
        ('x"; DROP ROLE ai_desk; --', PASSWORD),
        (ROLE, ""),
    ],
)
def test_a_url_that_names_no_acceptable_role(
    admin: Engine, database_url: str, name: str, password: str
) -> None:
    url = make_url(database_url).set(username=name, password=password)

    with pytest.raises(ValueError, match="DATABASE_URL") as raised:
        ensure_app_role(admin, url.render_as_string(hide_password=False))

    assert PASSWORD not in str(raised.value)


def test_the_role_of_the_admin(admin: Engine, database_url: str) -> None:
    with pytest.raises(ValueError, match="is the user running this command"):
        ensure_app_role(admin, database_url)


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        (["ALTER ROLE {role} CREATEDB"], "special attributes"),
        (["GRANT pg_read_all_data TO {role}"], "member of another role"),
        (["CREATE SCHEMA app_test_owned AUTHORIZATION {role}"], "owns objects"),
        (["GRANT SELECT ON mcp.customers TO {role}"], "other privileges"),
        (["GRANT SELECT ON alembic_version TO {role}"], "other privileges"),
        (["GRANT CREATE ON SCHEMA public TO {role}"], "other privileges"),
        (["GRANT TEMPORARY ON DATABASE {database} TO {role}"], "other privileges"),
        (["GRANT CONNECT ON DATABASE postgres TO {role}"], "other privileges"),
    ],
)
def test_a_role_that_has_something_else(
    admin: Engine, database_url: str, setup: list[str], reason: str
) -> None:
    database = make_url(database_url).database
    with admin.begin() as connection:
        connection.execute(text(f"CREATE ROLE {ROLE}"))
        for statement in setup:
            connection.execute(text(statement.format(role=ROLE, database=database)))
    try:
        with pytest.raises(ValueError, match=reason):
            ensure_app_role(admin, app_url(database_url))
        with admin.connect() as connection:
            query = text("SELECT rolcanlogin FROM pg_roles WHERE rolname = :r")
            assert connection.scalar(query, {"r": ROLE}) is False
    finally:
        with admin.begin() as connection:
            connection.execute(text("DROP SCHEMA IF EXISTS app_test_owned"))


def test_the_command_refuses_one_role_for_both(
    monkeypatch: pytest.MonkeyPatch, database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    command.upgrade(Config(ALEMBIC_INI), "head")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("ADMIN_DATABASE_URL", database_url)

    with pytest.raises(SystemExit) as raised:
        main(["ensure-app-role"])

    assert raised.value.code == 2
    error = capsys.readouterr().err
    assert "different roles" in error
    assert str(make_url(database_url).password) not in error


def test_the_command_makes_the_role(
    monkeypatch: pytest.MonkeyPatch,
    admin: Engine,
    database_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATABASE_URL", app_url(database_url))
    monkeypatch.setenv("ADMIN_DATABASE_URL", database_url)

    main(["ensure-app-role"])

    assert capsys.readouterr().out == f"Application role {ROLE} is ready.\n"
    assert exists(admin, ROLE)


def test_the_command_needs_the_admin_url(
    monkeypatch: pytest.MonkeyPatch, database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ADMIN_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", database_url)

    with pytest.raises(SystemExit):
        main(["ensure-app-role"])

    assert "ADMIN_DATABASE_URL is not set" in capsys.readouterr().err


# 4. The application, connected as the role


def test_every_database_path_of_the_application(
    make_client: ClientFactory, url: str, mcp_db_url: str
) -> None:
    routine = ReplayTransport("routine_quote")
    routine.interactions = routine.interactions * 2
    extraction = InteractionTransport(cassette("extraction_ok"))
    triage = make_client(
        database_url=url,
        claude_client=replay_client(routine),
        hmac_secrets=SECRETS,
        mcp_db_readonly_url=mcp_db_url,
        mcp_token_fixwell=FIXWELL_TOKEN,
    )
    reader = make_client(database_url=url, claude_client=replay_client(extraction))
    replay = make_client(database_url=url)

    assert triage.get("/readyz").json() == {"status": "ok", "database": "ok"}

    inquiry = {"channel": "form", "subject": "Quote", "body": "Could you quote a clean?"}
    live = triage.post("/api/triage", json={"inquiry": inquiry})
    assert live.json()["mode"] == "live", live.text
    sample = next(iter(load_samples()))
    stored = replay.post("/api/triage", json={"sample_id": sample})
    assert stored.json()["mode"] == "replay", stored.text

    created = signed_post(triage, "/api/v1/triage", event(), by="automation")
    assert created.status_code == 201, created.text
    item_id = created.json()["approval_id"]
    listed = signed_get(triage, "/api/v1/approvals")
    assert item_id in [item["id"] for item in listed.json()["items"]], listed.text
    assert signed_get(triage, f"/api/v1/approvals/{item_id}").status_code == 200
    decision = {"item_id": item_id, "decision": "approve", "decided_by": "Rosa Quill"}
    decided = signed_post(triage, "/api/v1/approvals/decisions", decision)
    assert decided.json()["status"] == "approved", decided.text

    uploaded = reader.post("/api/extract", files={"file": ("a.png", make_png(), "image/png")})
    assert uploaded.json()["mode"] == "live", uploaded.text
    assert uploaded.json()["status"] == "ok", uploaded.text
    served = reader.get(uploaded.json()["document"]["url"])
    assert served.content == make_png()

    for path in ("/approvals", "/evals", "/mcp-demo", "/extract", "/triage"):
        assert triage.get(path).status_code == 200, path

    call: dict[str, Any] = {"tenant": "fixwell", "tool": "jobs_summary", "arguments": {}}
    answered = triage.post("/api/mcp-demo/call", json=call)
    assert answered.json()["is_error"] is False, answered.text
    assert triage.post("/api/mcp-demo/proof").status_code == 200

    for skill in SKILLS:
        runs = triage.get("/demo/runs", params={"skill": skill})
        assert runs.status_code == 200, runs.text
        # The live runs above, read back.
        assert bool(runs.json()["runs"]) == (skill != "voice-ai-receptionist"), skill

    assert routine.violations == extraction.violations == []
