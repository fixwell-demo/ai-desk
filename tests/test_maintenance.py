"""The nightly reset: what it puts back, what it removes and what it must keep."""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, func, select, update
from sqlalchemy.orm import Session

from ai_desk.approvals.seed import EXAMPLES
from ai_desk.approvals.seed import seed as seed_approvals
from ai_desk.config import get_settings
from ai_desk.maintenance.__main__ import main
from ai_desk.maintenance.reset import ResetError, reset
from ai_desk.models import ApprovalItem, Customer, ExtractionRun, Tenant, TriageRun

pytestmark = pytest.mark.integration

OLD = timedelta(days=31)
# Older than the reset's grace for files being written.
SETTLED = timedelta(hours=1)
RECENT = timedelta(days=29)


@pytest.fixture
def engine(runs_engine: Engine, tenants_engine: Engine) -> Engine:
    seed_approvals(runs_engine, reset=True)
    return runs_engine


@pytest.fixture
def uploads(tmp_path: Path) -> Path:
    directory = tmp_path / "uploads"
    directory.mkdir()
    return directory


def make_file(path: Path, age: timedelta, content: bytes = b"made up") -> Path:
    path.write_bytes(content)
    written = (datetime.now(UTC) - age).timestamp()
    os.utime(path, (written, written))
    return path


def add_triage(engine: Engine, age: timedelta, status: str = "error") -> UUID:
    run = TriageRun(
        created_at=datetime.now(UTC) - age,
        inquiry={"body": "made up"},
        status=status,
        model="claude-haiku-5-5",
        latency_ms=1,
        ip_hash="0" * 64,
    )
    with Session(engine) as session:
        session.add(run)
        session.commit()
        return run.id


def add_extraction(
    engine: Engine, age: timedelta, status: str = "error", directory: Path | None = None
) -> tuple[UUID, Path | None]:
    """A run; with a directory, one with a stored upload."""
    file_id = uuid4() if directory else None
    path = directory / f"{file_id}.png" if directory else None
    if path:
        make_file(path, age)
    run = ExtractionRun(
        created_at=datetime.now(UTC) - age,
        file_id=file_id,
        media_type="image/png",
        size_bytes=7,
        pages=1,
        status=status,
        model="claude-haiku-5-5",
        latency_ms=1,
        ip_hash="0" * 64,
    )
    with Session(engine) as session:
        session.add(run)
        session.commit()
        return run.id, path


def add_item(engine: Engine) -> None:
    run_id = add_triage(engine, timedelta(minutes=5))
    with Session(engine) as session:
        session.add(
            ApprovalItem(
                triage_run_id=run_id,
                source="automation",
                source_event_id=uuid4(),
                inquiry={},
                result={},
                draft_reply="A draft.",
            )
        )
        session.commit()


def ids(engine: Engine, table: type[TriageRun] | type[ExtractionRun]) -> set[UUID]:
    with Session(engine) as session:
        return set(session.scalars(select(table.id)))


def stamped(engine: Engine, run_id: UUID) -> bool:
    with Session(engine) as session:
        return session.get_one(ExtractionRun, run_id).file_deleted_at is not None


def test_uploads_are_removed_and_their_rows_stamped(engine: Engine, uploads: Path) -> None:
    run_id, path = add_extraction(engine, SETTLED, directory=uploads)
    orphan = uploads / f"{uuid4()}.pdf"
    half_written = uploads / f".{uuid4()}.tmp"
    foreign = uploads / "notes.txt"
    for file in (orphan, half_written, foreign):
        make_file(file, SETTLED, b"x")

    done = reset(engine, uploads)

    assert path and not path.exists()
    assert stamped(engine, run_id)
    assert ids(engine, ExtractionRun) == {run_id}
    assert [entry.name for entry in uploads.iterdir()] == ["notes.txt"]
    assert done.uploads == 3


def test_a_file_just_written_is_left_for_the_next_night(engine: Engine, uploads: Path) -> None:
    # An upload being stored: its file is there, its row may not be yet.
    fresh = make_file(uploads / f"{uuid4()}.png", timedelta(minutes=9))
    half_written = make_file(uploads / f".{uuid4()}.tmp", timedelta())
    old = make_file(uploads / f"{uuid4()}.png", timedelta(minutes=11))
    run_id, kept = add_extraction(engine, timedelta(minutes=1), directory=uploads)

    done = reset(engine, uploads)

    assert kept and kept.exists()
    assert not stamped(engine, run_id)
    assert fresh.exists() and half_written.exists()
    assert not old.exists()
    assert done.uploads == 1


def test_queue_and_companies_are_the_fixtures_again(engine: Engine, uploads: Path) -> None:
    add_item(engine)
    with Session(engine) as session:
        session.execute(
            update(ApprovalItem)
            .where(ApprovalItem.status == "pending")
            .values(
                status="rejected", decided_at=func.now(), decided_by="A visitor", final_reply=None
            )
        )
        session.execute(update(Tenant).values(name="Renamed"))
        session.execute(update(Customer).values(name="Renamed"))
        session.commit()

    done = reset(engine, uploads)

    with Session(engine) as session:
        items = list(session.scalars(select(ApprovalItem)))
        names = set(session.scalars(select(Tenant.name)))
        renamed = session.scalar(
            select(func.count()).select_from(Customer).where(Customer.name == "Renamed")
        )
    assert {item.source for item in items} == {"seed"}
    assert len(items) == len(EXAMPLES)
    assert "A visitor" not in {item.decided_by for item in items}
    assert names == {"Fixwell Home Services", "Harbourside Lettings"}
    assert renamed == 0
    assert done.items == 1


def test_only_old_runs_are_deleted(engine: Engine, uploads: Path) -> None:
    add_triage(engine, OLD)
    add_extraction(engine, OLD)
    add_extraction(engine, OLD, directory=uploads)
    recent = add_triage(engine, RECENT)
    recent_extraction, _ = add_extraction(engine, RECENT)

    done = reset(engine, uploads)

    assert ids(engine, TriageRun) == {recent}
    assert ids(engine, ExtractionRun) == {recent_extraction}
    assert done.runs == 3
    assert list(uploads.iterdir()) == []


def test_a_run_in_flight_is_left_alone(engine: Engine, uploads: Path) -> None:
    triage = add_triage(engine, timedelta(hours=23), "pending")
    run_id, path = add_extraction(engine, timedelta(hours=23), "pending", directory=uploads)
    add_triage(engine, timedelta(hours=25), "pending")

    reset(engine, uploads, keep_days=0)

    assert ids(engine, TriageRun) == {triage}
    assert ids(engine, ExtractionRun) == {run_id}
    assert path and path.exists()
    assert not stamped(engine, run_id)


def test_a_second_reset_finds_nothing_to_do(engine: Engine, uploads: Path) -> None:
    add_item(engine)
    add_triage(engine, OLD)
    add_extraction(engine, RECENT, directory=uploads)
    reset(engine, uploads)
    kept = ids(engine, TriageRun), ids(engine, ExtractionRun)

    done = reset(engine, uploads)

    assert (done.uploads, done.items, done.runs) == (0, 0, 0)
    assert (ids(engine, TriageRun), ids(engine, ExtractionRun)) == kept
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(ApprovalItem)) == len(EXAMPLES)


@pytest.mark.parametrize("state", ["missing", "read_only", "link"])
def test_without_a_usable_upload_directory_nothing_is_done(
    engine: Engine, uploads: Path, tmp_path: Path, state: str
) -> None:
    old = add_triage(engine, OLD)
    directory = uploads
    if state == "missing":
        directory = tmp_path / "nowhere"
    elif state == "link":
        directory = tmp_path / "link"
        directory.symlink_to(uploads)
    else:
        uploads.chmod(0o500)

    try:
        with pytest.raises(ResetError, match="UPLOAD_DIR"):
            reset(engine, directory)
    finally:
        uploads.chmod(0o700)

    assert ids(engine, TriageRun) == {old}


def test_the_command_prints_one_line(
    monkeypatch: pytest.MonkeyPatch,
    engine: Engine,
    uploads: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("UPLOAD_DIR", str(uploads))
    get_settings.cache_clear()
    add_triage(engine, timedelta(days=3))

    main(["reset", "--keep-days", "2"])

    assert capsys.readouterr().out == (
        "Reset: 0 uploads removed, 0 approval items deleted, 1 old runs deleted, "
        "examples and both companies restored.\n"
    )
    get_settings.cache_clear()


def test_the_command_fails_without_the_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "nowhere"))
    get_settings.cache_clear()

    with pytest.raises(SystemExit) as raised:
        main(["reset"])

    assert raised.value.code == 1
    assert "Not reset" in capsys.readouterr().err
    get_settings.cache_clear()
