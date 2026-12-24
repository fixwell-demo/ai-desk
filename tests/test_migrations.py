from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Engine, create_engine, delete, func, inspect, make_url, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from ai_desk.config import get_settings
from ai_desk.models import (
    ApprovalItem,
    Base,
    Customer,
    ExtractionRun,
    Job,
    Tenant,
    TriageRun,
)
from ai_desk.tenants.login_role import ensure_login_role

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


@pytest.fixture
def migrated_url(database_url: str) -> str:
    command.upgrade(Config(ALEMBIC_INI), "head")
    return database_url


@pytest.fixture
def session(migrated_url: str) -> Iterator[Session]:
    engine = create_engine(migrated_url)
    # Everything is rolled back, so reruns see the same database.
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
            yield session
        transaction.rollback()
    engine.dispose()


def _run(**overrides: Any) -> TriageRun:
    values: dict[str, Any] = {
        "inquiry": {"message": "The kitchen tap is leaking."},
        "status": "error",
        "model": "test-model",
        "latency_ms": 12,
        "ip_hash": "0" * 64,
    }
    return TriageRun(**(values | overrides))


def _item(triage_run_id: UUID | None, **overrides: Any) -> ApprovalItem:
    values: dict[str, Any] = {
        "triage_run_id": triage_run_id,
        "source": "automation",
        "inquiry": {"message": "The kitchen tap is leaking."},
        "result": {"category": "plumbing"},
        "draft_reply": "Thank you, we can send a plumber.",
    }
    values |= overrides
    if values["source"] != "seed":
        values.setdefault("source_event_id", uuid4())
    return ApprovalItem(**values)


def _extraction(**overrides: Any) -> ExtractionRun:
    values: dict[str, Any] = {
        "status": "error",
        "media_type": "image/png",
        "size_bytes": 1024,
        "pages": 1,
        "model": "test-model",
        "latency_ms": 12,
        "ip_hash": "0" * 64,
    }
    return ExtractionRun(**(values | overrides))


def _customer(session: Session) -> Customer:
    """A customer of a tenant of their own."""
    tag = uuid4().hex
    tenant = Tenant(id=uuid4(), slug=tag, name="Test Tenant")
    session.add(tenant)
    session.flush()
    customer = Customer(
        id=f"cus_{tag}",
        tenant_id=tenant.id,
        name="Test Person",
        email="test.person@example.com",
        phone="555-0100",
        address="1 Test Street, Northbay",
        town="Northbay",
    )
    session.add(customer)
    session.flush()
    return customer


def _job(customer: Customer, **overrides: Any) -> Job:
    values: dict[str, Any] = {
        "id": f"job_{uuid4().hex}",
        "tenant_id": customer.tenant_id,
        "customer_id": customer.id,
        "category": "plumbing",
        "status": "scheduled",
        "scheduled_for": date(2027, 1, 5),
        "description": "Replace a tap",
    }
    return Job(**(values | overrides))


def _public_may_make_temp_tables(engine: Engine) -> bool:
    query = text("SELECT has_database_privilege('public', current_database(), 'TEMPORARY')")
    with engine.connect() as connection:
        return connection.execute(query).scalar_one()


def _saved_run_id(session: Session) -> UUID:
    run = _run(status="ok", result={"category": "plumbing"})
    session.add(run)
    session.flush()
    return run.id


def _decision(*fields: str) -> dict[str, Any]:
    values: dict[str, Any] = {
        "decided_at": datetime.now(UTC),
        "decided_by": "staff@example.com",
        "final_reply": "Thank you, a plumber will call you.",
    }
    return {field: values[field] for field in fields}


TABLES = (
    "triage_runs",
    "approval_items",
    "tenants",
    "customers",
    "jobs",
    "extraction_runs",
)


@pytest.mark.integration
def test_alembic_upgrade_head_is_clean(database_url: str) -> None:
    command.upgrade(Config(ALEMBIC_INI), "head")


@pytest.mark.integration
def test_alembic_downgrade_and_upgrade_again(database_url: str) -> None:
    config = Config(ALEMBIC_INI)
    engine = create_engine(database_url)
    try:
        command.upgrade(config, "head")
        command.downgrade(config, "base")
        for table in TABLES:
            assert not inspect(engine).has_table(table)
        assert "mcp" not in inspect(engine).get_schema_names()
        command.upgrade(config, "head")
        for table in TABLES:
            assert inspect(engine).has_table(table)
        assert sorted(inspect(engine).get_view_names(schema="mcp")) == ["customers", "jobs"]
    finally:
        engine.dispose()


@pytest.mark.integration
def test_downgrading_the_read_surface_keeps_runs_and_items(database_url: str) -> None:
    config = Config(ALEMBIC_INI)
    engine = create_engine(database_url)
    try:
        command.upgrade(config, "head")
        assert not _public_may_make_temp_tables(engine)
        # Committed, because the migrations run on connections of their own.
        with Session(engine) as session:
            run_id = _saved_run_id(session)
            session.add(_item(run_id))
            session.commit()
        try:
            command.downgrade(config, "0002")
            for table in ("tenants", "customers", "jobs"):
                assert not inspect(engine).has_table(table)
            assert "mcp" not in inspect(engine).get_schema_names()
            assert _public_may_make_temp_tables(engine)
            # The role is the whole cluster's, so it stays.
            with engine.connect() as connection:
                role = text("SELECT count(*) FROM pg_roles WHERE rolname = 'ai_desk_mcp_ro'")
                assert connection.execute(role).scalar_one() == 1
            command.upgrade(config, "head")
            assert not _public_may_make_temp_tables(engine)
            with Session(engine) as session:
                assert session.get(TriageRun, run_id) is not None
                items = select(func.count()).select_from(ApprovalItem)
                assert session.scalar(items.where(ApprovalItem.triage_run_id == run_id)) == 1
        finally:
            with Session(engine) as session:
                session.execute(delete(TriageRun).where(TriageRun.id == run_id))
                session.commit()
    finally:
        command.upgrade(config, "head")
        engine.dispose()


@pytest.mark.integration
def test_downgrading_extraction_runs_keeps_the_other_tables(database_url: str) -> None:
    config = Config(ALEMBIC_INI)
    engine = create_engine(database_url)
    try:
        command.upgrade(config, "head")
        # Committed, because the migrations run on connections of their own.
        with Session(engine) as session:
            run_id = _saved_run_id(session)
            session.add(_item(run_id))
            session.commit()
        try:
            command.downgrade(config, "0003")
            assert not inspect(engine).has_table("extraction_runs")
            for table in TABLES:
                if table != "extraction_runs":
                    assert inspect(engine).has_table(table)
            assert sorted(inspect(engine).get_view_names(schema="mcp")) == ["customers", "jobs"]
            command.upgrade(config, "head")
            assert inspect(engine).has_table("extraction_runs")
            with Session(engine) as session:
                assert session.get(TriageRun, run_id) is not None
                items = select(func.count()).select_from(ApprovalItem)
                assert session.scalar(items.where(ApprovalItem.triage_run_id == run_id)) == 1
        finally:
            with Session(engine) as session:
                session.execute(delete(TriageRun).where(TriageRun.id == run_id))
                session.commit()
    finally:
        command.upgrade(config, "head")
        engine.dispose()


LARGE_OBJECT_MAKERS = ("lo_create(oid)", "lo_creat(integer)", "lo_from_bytea(oid, bytea)")


def _public_may_execute(engine: Engine) -> list[bool]:
    query = text("SELECT has_function_privilege('public', :function, 'EXECUTE')")
    with engine.connect() as connection:
        return [
            bool(connection.scalar(query, {"function": f"pg_catalog.{name}"}))
            for name in LARGE_OBJECT_MAKERS
        ]


@pytest.mark.integration
def test_large_objects_are_not_for_everyone_until_downgraded(database_url: str) -> None:
    config = Config(ALEMBIC_INI)
    engine = create_engine(database_url)
    try:
        command.upgrade(config, "head")
        assert _public_may_execute(engine) == [False, False, False]
        command.downgrade(config, "0004")
        assert _public_may_execute(engine) == [True, True, True]
        command.upgrade(config, "head")
        assert _public_may_execute(engine) == [False, False, False]
    finally:
        command.upgrade(config, "head")
        engine.dispose()


MIGRATOR = "ai_desk_migrator_test"
PASSWORD = "test-only-migrator-password"  # noqa: S105


def _execute(url: str, *statements: str) -> None:
    """Each on its own, as the user of the URL."""
    engine = create_engine(url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as connection:
            for statement in statements:
                connection.exec_driver_sql(statement, execution_options={"no_parameters": True})
    finally:
        engine.dispose()


def _url(
    database_url: str,
    *,
    database: str | None = None,
    username: str | None = None,
    password: str | None = None,
) -> str:
    """The URL with what is given changed; None keeps what is there."""
    changed = make_url(database_url).set(database=database, username=username, password=password)
    return changed.render_as_string(hide_password=False)


@contextmanager
def _new_database(database_url: str, owner: str | None = None) -> Iterator[str]:
    """An empty database of the same cluster; its URL is the superuser's."""
    name = f"ai_desk_second_{uuid4().hex[:12]}"
    _execute(database_url, f"CREATE DATABASE {name}" + (f" OWNER {owner}" if owner else ""))
    try:
        yield _url(database_url, database=name)
    finally:
        _execute(database_url, f"DROP DATABASE {name} WITH (FORCE)")


@contextmanager
def _migrator(database_url: str, attributes: str = "") -> Iterator[None]:
    """A migrating user that is no superuser. Databases it owns must be gone before this ends."""
    _execute(database_url, f"CREATE ROLE {MIGRATOR} LOGIN PASSWORD '{PASSWORD}' {attributes}")
    try:
        yield
    finally:
        _execute(database_url, f"DROP ROLE {MIGRATOR}")


def _upgrade(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Migrates another database than the one of the environment."""
    # The settings are cached, and migrations/env.py reads the URL from them.
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    try:
        command.upgrade(Config(ALEMBIC_INI), "head")
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def _assert_upgraded(url: str) -> None:
    engine = create_engine(url, poolclass=NullPool)
    try:
        assert sorted(inspect(engine).get_view_names(schema="mcp")) == ["customers", "jobs"]
        assert not _public_may_make_temp_tables(engine)
    finally:
        engine.dispose()


def _assert_nothing_was_made(url: str) -> None:
    engine = create_engine(url, poolclass=NullPool)
    try:
        assert inspect(engine).get_table_names() == []
        assert "mcp" not in inspect(engine).get_schema_names()
    finally:
        engine.dispose()


def _privileges_of_everyone(url: str) -> tuple[bool, bool, bool]:
    query = text(
        "SELECT has_database_privilege('public', current_database(), 'TEMPORARY'), "
        "has_database_privilege('public', current_database(), 'CREATE'), "
        "has_schema_privilege('public', 'public', 'CREATE')"
    )
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.connect() as connection:
            temporary, database, schema = connection.execute(query).one()
            return temporary, database, schema
    finally:
        engine.dispose()


@pytest.mark.integration
def test_upgrading_a_second_database_of_a_cluster_that_has_the_role(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    command.upgrade(Config(ALEMBIC_INI), "head")

    with _new_database(database_url) as url:
        _upgrade(url, monkeypatch)

        _assert_upgraded(url)


@pytest.mark.integration
def test_everyone_loses_what_an_adjusted_server_had_given(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _new_database(database_url) as url:
        name = make_url(url).database
        _execute(
            url,
            f"GRANT CREATE ON DATABASE {name} TO PUBLIC",
            "GRANT CREATE ON SCHEMA public TO PUBLIC",
        )
        assert _privileges_of_everyone(url) == (True, True, True)

        _upgrade(url, monkeypatch)

        assert _privileges_of_everyone(url) == (False, False, False)


@pytest.mark.integration
def test_a_user_who_may_not_revoke_is_told_so(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    command.upgrade(Config(ALEMBIC_INI), "head")

    # May make everything the migration makes, but does not own the database.
    with _migrator(database_url), _new_database(database_url) as url:
        name = make_url(url).database
        _execute(
            url,
            f"GRANT CREATE ON DATABASE {name} TO {MIGRATOR}",
            f"GRANT CREATE, USAGE ON SCHEMA public TO {MIGRATOR}",
        )
        try:
            as_migrator = _url(url, username=MIGRATOR, password=PASSWORD)
            refusal = "TEMPORARY on database .*must run as the database owner"
            with pytest.raises(DBAPIError, match=refusal):
                _upgrade(as_migrator, monkeypatch)
            _assert_nothing_was_made(url)
        finally:
            _execute(url, f"DROP OWNED BY {MIGRATOR}")


@contextmanager
def _group_role_absent(database_url: str) -> Iterator[None]:
    """The cluster as it is before its first migration, as far as the migration can tell.

    The role is renamed, not dropped: its grants and members are kept by id, so whatever uses
    it goes on working. A role made meanwhile is removed, and the old one gets its name back.
    """
    _execute(database_url, "ALTER ROLE ai_desk_mcp_ro RENAME TO ai_desk_mcp_ro_parked")
    try:
        yield
    finally:
        _execute(
            database_url,
            "DROP ROLE IF EXISTS ai_desk_mcp_ro",
            "ALTER ROLE ai_desk_mcp_ro_parked RENAME TO ai_desk_mcp_ro",
        )


@pytest.mark.integration
def test_a_user_who_may_not_create_the_role_is_told_what_is_needed(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    command.upgrade(Config(ALEMBIC_INI), "head")

    with (
        _migrator(database_url),
        _group_role_absent(database_url),
        _new_database(database_url, owner=MIGRATOR) as url,
    ):
        refusal = (
            "create role ai_desk_mcp_ro NOLOGIN beforehand, "
            "or run migrations as a role with CREATEROLE"
        )
        with pytest.raises(DBAPIError, match=refusal):
            _upgrade(_url(url, username=MIGRATOR, password=PASSWORD), monkeypatch)
        _assert_nothing_was_made(url)


@pytest.mark.integration
def test_an_owner_with_createrole_needs_no_superuser(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    command.upgrade(Config(ALEMBIC_INI), "head")
    login, password = "ai_desk_owned_test", "test-only-owned-password"

    with _migrator(database_url, "CREATEROLE"), _group_role_absent(database_url):
        try:
            with _new_database(database_url, owner=MIGRATOR) as url:
                as_migrator = _url(url, username=MIGRATOR, password=PASSWORD)
                _upgrade(as_migrator, monkeypatch)
                _assert_upgraded(url)

                engine = create_engine(as_migrator, poolclass=NullPool)
                as_login = _url(url, username=login, password=password)
                try:
                    ensure_login_role(engine, as_login)
                    # And again, now that there is a role to look at first.
                    ensure_login_role(engine, as_login)
                finally:
                    engine.dispose()
                _execute(as_login, "SELECT * FROM mcp.jobs")
        finally:
            _execute(database_url, f"DROP ROLE IF EXISTS {login}")


@pytest.mark.integration
def test_a_user_who_may_not_grant_the_role_is_told_what_is_needed(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    command.upgrade(Config(ALEMBIC_INI), "head")

    with (
        _migrator(database_url, "CREATEROLE"),
        _new_database(database_url, owner=MIGRATOR) as url,
    ):
        as_migrator = _url(url, username=MIGRATOR, password=PASSWORD)
        _upgrade(as_migrator, monkeypatch)
        engine = create_engine(as_migrator, poolclass=NullPool)
        try:
            refusal = "may not grant membership in ai_desk_mcp_ro.*ADMIN OPTION"
            with pytest.raises(ValueError, match=refusal):
                ensure_login_role(engine, _url(url, username="ai_desk_never_made_test"))
        finally:
            engine.dispose()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("spoil", "restore"),
    [
        ("ALTER ROLE ai_desk_mcp_ro LOGIN", "ALTER ROLE ai_desk_mcp_ro NOLOGIN"),
        ("ALTER ROLE ai_desk_mcp_ro CREATEROLE", "ALTER ROLE ai_desk_mcp_ro NOCREATEROLE"),
        (
            "GRANT pg_read_all_data TO ai_desk_mcp_ro",
            "REVOKE pg_read_all_data FROM ai_desk_mcp_ro",
        ),
    ],
)
def test_a_group_role_with_rights_of_its_own_stops_the_migration(
    database_url: str, monkeypatch: pytest.MonkeyPatch, spoil: str, restore: str
) -> None:
    command.upgrade(Config(ALEMBIC_INI), "head")

    with _new_database(database_url) as url:
        # The group role is the cluster's own, shared with any other database: put back at once.
        _execute(database_url, spoil)
        try:
            with pytest.raises(DBAPIError, match="remove that before migrating"):
                _upgrade(url, monkeypatch)
        finally:
            _execute(database_url, restore)
        _assert_nothing_was_made(url)


@pytest.mark.integration
def test_models_match_migrated_schema(migrated_url: str) -> None:
    engine = create_engine(migrated_url)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(
                connection,
                opts={
                    "compare_server_default": True,
                    # CHECK constraints are opt-in and compared by name only.
                    "autogenerate_plugins": [
                        "alembic.autogenerate.*",
                        "alembic.ext.checkconstraint_byname",
                    ],
                },
            )
            assert compare_metadata(context, Base.metadata) == []
    finally:
        engine.dispose()


@pytest.mark.integration
def test_ok_run_gets_server_defaults(session: Session) -> None:
    run = _run(status="ok", result={"category": "plumbing"})
    session.add(run)
    session.flush()
    session.refresh(run)

    assert isinstance(run.id, UUID)
    assert isinstance(run.created_at, datetime)
    assert run.created_at.tzinfo is not None
    assert run.tool_calls == []
    assert run.input_tokens == 0
    assert run.output_tokens == 0
    assert run.cache_read_input_tokens == 0
    assert run.cache_creation_input_tokens == 0
    assert run.cost_usd == Decimal(0)
    assert run.result == {"category": "plumbing"}


@pytest.mark.integration
def test_error_run_without_result_is_accepted(session: Session) -> None:
    # An explicit None must be stored as SQL NULL, not as the JSON value `null`.
    run = _run(status="error", error_code="timeout", result=None)
    session.add(run)
    session.flush()
    session.refresh(run)

    assert run.result is None
    assert run.sample_id is None
    assert run.error_code == "timeout"
    assert run.tool_calls == []


@pytest.mark.integration
@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"status": "ok"}, "result_iff_ok"),
        ({"status": "error", "result": {"category": "plumbing"}}, "result_iff_ok"),
        ({"status": "bogus"}, "status_valid"),
        ({"input_tokens": -1}, "input_tokens_non_negative"),
        ({"output_tokens": -1}, "output_tokens_non_negative"),
        ({"cache_read_input_tokens": -1}, "cache_read_input_tokens_non_negative"),
        ({"cache_creation_input_tokens": -1}, "cache_creation_input_tokens_non_negative"),
        ({"cost_usd": Decimal("-0.000001")}, "cost_usd_non_negative"),
        ({"latency_ms": -1}, "latency_ms_non_negative"),
    ],
)
def test_constraint_rejects_row(
    session: Session, overrides: dict[str, Any], constraint: str
) -> None:
    session.add(_run(**overrides))
    with pytest.raises(IntegrityError, match=f"ck_triage_runs_{constraint}"):
        session.flush()


@pytest.mark.integration
def test_pending_run_without_result_is_accepted(session: Session) -> None:
    session.add(_run(status="pending", cost_usd=Decimal("0.010496")))
    session.flush()


@pytest.mark.integration
def test_pending_run_may_not_have_a_result(session: Session) -> None:
    session.add(_run(status="pending", result={"category": "plumbing"}))

    with pytest.raises(IntegrityError, match="ck_triage_runs_result_iff_ok"):
        session.flush()


@pytest.mark.integration
def test_pending_item_gets_server_defaults(session: Session) -> None:
    item = _item(_saved_run_id(session))
    session.add(item)
    session.flush()
    session.refresh(item)

    assert isinstance(item.id, UUID)
    assert item.created_at.tzinfo is not None
    assert item.status == "pending"
    assert item.sender_verified is False
    assert item.injection_markers == []
    assert item.source_event_id is not None
    assert item.decided_at is None
    assert item.decided_by is None
    assert item.decision_note is None
    assert item.final_reply is None


@pytest.mark.integration
@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "approved", **_decision("decided_at", "decided_by", "final_reply")},
        {
            "status": "rejected",
            "decision_note": "Wrong trade.",
            **_decision("decided_at", "decided_by"),
        },
        {"source": "ops-app"},
    ],
)
def test_valid_item_is_accepted(session: Session, overrides: dict[str, Any]) -> None:
    session.add(_item(_saved_run_id(session), **overrides))
    session.flush()


@pytest.mark.integration
def test_seed_items_need_no_triage_run(session: Session) -> None:
    # Two of them: the unique run id must not treat NULLs as equal.
    session.add(_item(None, source="seed"))
    session.add(_item(None, source="seed"))
    session.flush()


@pytest.mark.integration
def test_seed_item_may_not_have_a_triage_run(session: Session) -> None:
    session.add(_item(_saved_run_id(session), source="seed"))
    with pytest.raises(IntegrityError, match="ck_approval_items_seed_iff_no_triage_run"):
        session.flush()


@pytest.mark.integration
@pytest.mark.parametrize("source", ["automation", "ops-app"])
def test_live_item_needs_a_triage_run(session: Session, source: str) -> None:
    session.add(_item(None, source=source))
    with pytest.raises(IntegrityError, match="ck_approval_items_seed_iff_no_triage_run"):
        session.flush()


# PostgreSQL checks constraints in name order, so the first broken one is reported.
@pytest.mark.integration
@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"status": "approved"}, "final_reply_iff_approved"),
        ({"status": "approved", **_decision("final_reply")}, "pending_iff_undecided"),
        ({"status": "approved", **_decision("decided_at")}, "decided_at_and_by_together"),
        ({"status": "approved", **_decision("decided_by")}, "decided_at_and_by_together"),
        (
            {"status": "approved", **_decision("decided_at", "decided_by")},
            "final_reply_iff_approved",
        ),
        (
            {"status": "approved", **_decision("decided_at", "final_reply")},
            "decided_at_and_by_together",
        ),
        (
            {"status": "approved", **_decision("decided_by", "final_reply")},
            "decided_at_and_by_together",
        ),
        (_decision("decided_at"), "decided_at_and_by_together"),
        (_decision("decided_at", "decided_by"), "pending_iff_undecided"),
        ({"status": "rejected"}, "pending_iff_undecided"),
        (
            {"status": "rejected", **_decision("decided_at", "decided_by", "final_reply")},
            "final_reply_iff_approved",
        ),
        ({"draft_reply": ""}, "draft_reply_not_empty"),
        ({"status": "bogus", **_decision("decided_at", "decided_by")}, "status_valid"),
        ({"source": "bogus"}, "source_valid"),
    ],
)
def test_constraint_rejects_item(
    session: Session, overrides: dict[str, Any], constraint: str
) -> None:
    session.add(_item(_saved_run_id(session), **overrides))
    with pytest.raises(IntegrityError, match=f"ck_approval_items_{constraint}"):
        session.flush()


@pytest.mark.integration
def test_item_needs_an_existing_triage_run(session: Session) -> None:
    session.add(_item(uuid4()))
    with pytest.raises(IntegrityError, match="fk_approval_items_triage_run_id_triage_runs"):
        session.flush()


@pytest.mark.integration
def test_triage_run_has_at_most_one_item(session: Session) -> None:
    run_id = _saved_run_id(session)
    session.add(_item(run_id))
    session.flush()

    session.add(_item(run_id))
    with pytest.raises(IntegrityError, match="uq_approval_items_triage_run_id"):
        session.flush()


@pytest.mark.integration
def test_source_event_creates_at_most_one_item(session: Session) -> None:
    event_id = uuid4()
    session.add(_item(_saved_run_id(session), source_event_id=event_id))
    session.flush()

    session.add(_item(_saved_run_id(session), source_event_id=event_id))
    with pytest.raises(IntegrityError, match="uq_approval_items_source_event_id"):
        session.flush()


@pytest.mark.integration
@pytest.mark.parametrize("source", ["automation", "ops-app"])
def test_submitted_item_needs_its_event_id(session: Session, source: str) -> None:
    session.add(_item(_saved_run_id(session), source=source, source_event_id=None))
    with pytest.raises(IntegrityError, match="ck_approval_items_seed_iff_no_source_event"):
        session.flush()


@pytest.mark.integration
def test_seed_item_may_not_have_an_event_id(session: Session) -> None:
    session.add(_item(None, source="seed", source_event_id=uuid4()))
    with pytest.raises(IntegrityError, match="ck_approval_items_seed_iff_no_source_event"):
        session.flush()


@pytest.mark.integration
def test_one_run_per_event_id(session: Session) -> None:
    event_id = uuid4()
    # Runs without one, as the public page makes them, do not collide.
    session.add_all([_run(), _run(), _run(source_event_id=event_id)])
    session.flush()

    session.add(_run(source_event_id=event_id))
    with pytest.raises(IntegrityError, match="uq_triage_runs_source_event_id"):
        session.flush()


@pytest.mark.integration
def test_deleting_a_triage_run_deletes_its_item(session: Session) -> None:
    run = _run(status="ok", result={"category": "plumbing"})
    session.add(run)
    session.flush()
    item = _item(run.id)
    session.add(item)
    session.flush()
    item_id = item.id

    session.delete(run)
    session.flush()

    # Counted in the database: the session still holds the object it inserted.
    query = select(func.count()).select_from(ApprovalItem).where(ApprovalItem.id == item_id)
    assert session.scalar(query) == 0


@pytest.mark.integration
def test_a_job_of_a_customer_is_accepted(session: Session) -> None:
    customer = _customer(session)
    session.add(_job(customer))
    session.flush()

    session.refresh(customer)
    assert customer.created_at.tzinfo is not None


@pytest.mark.integration
def test_a_job_may_not_point_at_another_tenants_customer(session: Session) -> None:
    ours, theirs = _customer(session), _customer(session)

    session.add(_job(ours, customer_id=theirs.id))
    with pytest.raises(IntegrityError, match="fk_jobs_tenant_id_customers"):
        session.flush()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [({"category": "roofing"}, "category_valid"), ({"status": "cancelled"}, "status_valid")],
)
def test_constraint_rejects_job(
    session: Session, overrides: dict[str, Any], constraint: str
) -> None:
    session.add(_job(_customer(session), **overrides))
    with pytest.raises(IntegrityError, match=f"ck_jobs_{constraint}"):
        session.flush()


@pytest.mark.integration
def test_deleting_a_tenant_removes_its_customers_and_jobs(session: Session) -> None:
    customer, other = _customer(session), _customer(session)
    session.add_all([_job(customer), _job(other)])
    session.flush()
    gone, kept = customer.tenant_id, other.tenant_id

    session.execute(delete(Tenant).where(Tenant.id == gone))

    for model in (Customer, Job):
        count = select(func.count()).select_from(model)
        assert session.scalar(count.where(model.tenant_id == gone)) == 0
        assert session.scalar(count.where(model.tenant_id == kept)) == 1


@pytest.mark.integration
def test_pending_extraction_gets_server_defaults(session: Session) -> None:
    run = _extraction(status="pending", cost_usd=None)
    session.add(run)
    session.flush()
    session.refresh(run)

    assert isinstance(run.id, UUID)
    assert run.created_at.tzinfo is not None
    assert run.checks == []
    assert run.result is None
    assert run.sample_id is None
    assert run.file_id is None
    assert run.file_deleted_at is None
    assert run.error_code is None
    assert run.input_tokens == 0
    assert run.output_tokens == 0
    assert run.cache_read_input_tokens == 0
    assert run.cache_creation_input_tokens == 0
    assert run.cost_usd == Decimal(0)


@pytest.mark.integration
@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "ok", "result": {"total": "12.50"}, "sample_id": "invoice-1"},
        {"status": "refused"},
        {"media_type": "image/jpeg"},
        {"media_type": "application/pdf", "pages": 5},
        {"size_bytes": 0},
        # A purged upload keeps its id.
        {"file_id": uuid4(), "file_deleted_at": datetime.now(UTC)},
    ],
)
def test_valid_extraction_is_accepted(session: Session, overrides: dict[str, Any]) -> None:
    session.add(_extraction(**overrides))
    session.flush()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"status": "ok"}, "result_iff_ok"),
        ({"status": "error", "result": {"total": "12.50"}}, "result_iff_ok"),
        ({"status": "pending", "result": {"total": "12.50"}}, "result_iff_ok"),
        ({"status": "bogus"}, "status_valid"),
        ({"media_type": "image/gif"}, "media_type_valid"),
        ({"pages": 0}, "pages_in_range"),
        ({"pages": 6}, "pages_in_range"),
        ({"size_bytes": -1}, "size_bytes_non_negative"),
        ({"input_tokens": -1}, "input_tokens_non_negative"),
        ({"output_tokens": -1}, "output_tokens_non_negative"),
        ({"cache_read_input_tokens": -1}, "cache_read_input_tokens_non_negative"),
        ({"cache_creation_input_tokens": -1}, "cache_creation_input_tokens_non_negative"),
        ({"cost_usd": Decimal("-0.000001")}, "cost_usd_non_negative"),
        ({"latency_ms": -1}, "latency_ms_non_negative"),
        ({"file_deleted_at": datetime.now(UTC)}, "file_deleted_at_needs_file_id"),
    ],
)
def test_constraint_rejects_extraction(
    session: Session, overrides: dict[str, Any], constraint: str
) -> None:
    session.add(_extraction(**overrides))
    with pytest.raises(IntegrityError, match=f"ck_extraction_runs_{constraint}"):
        session.flush()


@pytest.mark.integration
def test_one_extraction_per_stored_file(session: Session) -> None:
    file_id = uuid4()
    # Samples store no file: their NULLs do not collide.
    session.add_all([_extraction(), _extraction(), _extraction(file_id=file_id)])
    session.flush()

    session.add(_extraction(file_id=file_id))
    with pytest.raises(IntegrityError, match="uq_extraction_runs_file_id"):
        session.flush()
