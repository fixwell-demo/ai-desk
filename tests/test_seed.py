from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from ai_desk.approvals.__main__ import main
from ai_desk.approvals.seed import seed
from ai_desk.models import ApprovalItem, TriageRun
from ai_desk.triage.samples import load_samples

pytestmark = pytest.mark.integration


def snapshot(engine: Engine) -> list[dict[str, object]]:
    with Session(engine) as session:
        return [
            {column.key: getattr(item, column.key) for column in ApprovalItem.__table__.columns}
            for item in session.scalars(select(ApprovalItem).order_by(ApprovalItem.id))
        ]


def test_seed_is_idempotent(runs_engine: Engine) -> None:
    assert seed(runs_engine) == 8
    first = snapshot(runs_engine)

    assert seed(runs_engine) == 0

    assert snapshot(runs_engine) == first
    assert len(first) == 8


def test_the_seeded_queue(runs_engine: Engine) -> None:
    seed(runs_engine)

    rows = snapshot(runs_engine)

    statuses = [row["status"] for row in rows]
    assert [statuses.count(s) for s in ("pending", "approved", "rejected")] == [5, 2, 1]
    approved = [row for row in rows if row["status"] == "approved"]
    assert sum(row["final_reply"] != row["draft_reply"] for row in approved) == 1
    [rejected] = [row for row in rows if row["status"] == "rejected"]
    assert rejected["decision_note"]
    assert {row["source"] for row in rows} == {"seed"}
    assert any(row["injection_markers"] for row in rows)
    drafts = {row["draft_reply"] for row in rows}
    assert drafts == {s.stored_run.result.draft_reply for s in load_samples().values()}
    with Session(runs_engine) as session:
        assert session.scalars(select(TriageRun)).all() == []


def test_the_command(runs_engine: Engine, database_url: str, capsys: pytest.CaptureFixture[str]):
    main(["seed"])

    assert "8" in capsys.readouterr().out
    assert len(snapshot(runs_engine)) == 8


def test_reset_restores_the_examples(runs_engine: Engine, database_url: str) -> None:
    seed(runs_engine)
    with Session(runs_engine) as session:
        for item in session.scalars(select(ApprovalItem).where(ApprovalItem.status == "pending")):
            item.status, item.decided_by = "rejected", "A Visitor"
            item.decided_at, item.decision_note = datetime.now(UTC), "scribble"
        run = TriageRun(
            inquiry={}, status="error", model="claude-haiku-5-5", latency_ms=1, ip_hash="0" * 64
        )
        session.add(run)
        session.flush()
        submitted = ApprovalItem(
            source="automation",
            triage_run_id=run.id,
            source_event_id=uuid4(),
            inquiry={"message": "Kept."},
            result={},
            draft_reply="Kept.",
        )
        session.add(submitted)
        session.commit()
        submitted_id = submitted.id

    main(["seed", "--reset"])

    rows = snapshot(runs_engine)
    examples = [row for row in rows if row["source"] == "seed"]
    statuses = [row["status"] for row in examples]
    assert [statuses.count(s) for s in ("pending", "approved", "rejected")] == [5, 2, 1]
    assert "scribble" not in str(examples)
    assert [row["id"] for row in rows if row["source"] != "seed"] == [submitted_id]
