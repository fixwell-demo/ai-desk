from collections.abc import Iterator
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ai_desk.models import Base, TriageRun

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
        assert not inspect(engine).has_table("triage_runs")
        command.upgrade(config, "head")
        assert inspect(engine).has_table("triage_runs")
    finally:
        engine.dispose()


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
