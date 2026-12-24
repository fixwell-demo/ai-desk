from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, delete, func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ai_desk.models import ApprovalItem, Base, TriageRun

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
        assert not inspect(engine).has_table("approval_items")
        command.upgrade(config, "head")
        assert inspect(engine).has_table("triage_runs")
        assert inspect(engine).has_table("approval_items")
    finally:
        engine.dispose()


@pytest.mark.integration
def test_downgrading_approval_items_keeps_triage_runs(database_url: str) -> None:
    config = Config(ALEMBIC_INI)
    engine = create_engine(database_url)
    try:
        command.upgrade(config, "0002")
        # Committed, because the migrations run on connections of their own.
        with Session(engine) as session:
            run_id = _saved_run_id(session)
            session.commit()
        try:
            command.downgrade(config, "0001")
            assert not inspect(engine).has_table("approval_items")
            columns = [column["name"] for column in inspect(engine).get_columns("triage_runs")]
            assert "source_event_id" not in columns
            with engine.connect() as connection:
                kept = select(func.count()).select_from(TriageRun.__table__)
                assert connection.execute(kept.where(TriageRun.id == run_id)).scalar_one() == 1
            command.upgrade(config, "0002")
            assert inspect(engine).has_table("approval_items")
        finally:
            with Session(engine) as session:
                session.execute(delete(TriageRun).where(TriageRun.id == run_id))
                session.commit()
    finally:
        command.upgrade(config, "head")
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
