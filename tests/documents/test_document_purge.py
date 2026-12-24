import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from ai_desk.documents import __main__ as cli
from ai_desk.documents.purge import PurgeError, UnsafeUploadDir, purge
from ai_desk.models import ExtractionRun

pytestmark = pytest.mark.integration

DAY = timedelta(hours=24)


def add_upload(engine: Engine, directory: Path, *, age: timedelta, **values: Any) -> Path:
    file_id = uuid4()
    with Session(engine) as session:
        session.add(
            ExtractionRun(
                file_id=file_id,
                created_at=datetime.now(UTC) - age,
                status="error",
                media_type="image/png",
                size_bytes=3,
                pages=1,
                model="claude-haiku-5-5",
                latency_ms=1,
                ip_hash="0" * 64,
                **values,
            )
        )
        session.commit()
    path = directory / f"{file_id}.png"
    path.write_bytes(b"png")
    return path


def deleted(engine: Engine, path: Path) -> bool:
    with Session(engine) as session:
        row = session.scalars(
            select(ExtractionRun).where(ExtractionRun.file_id == UUID(path.stem))
        ).one()
    return row.file_deleted_at is not None


def age_file(path: Path, age: timedelta) -> None:
    then = time.time() - age.total_seconds()
    os.utime(path, (then, then))


@pytest.fixture
def directory(tmp_path: Path) -> Path:
    path = tmp_path / "uploads"
    path.mkdir()
    return path


def test_old_files_go_and_new_ones_stay(runs_engine: Engine, directory: Path) -> None:
    old = add_upload(runs_engine, directory, age=timedelta(hours=25))
    new = add_upload(runs_engine, directory, age=timedelta(hours=23))

    result = purge(runs_engine, directory, older_than=DAY)

    assert (result.expired, result.orphans) == (1, 0)
    assert not old.exists() and deleted(runs_engine, old)
    assert new.exists() and not deleted(runs_engine, new)
    again = purge(runs_engine, directory, older_than=DAY)
    assert (again.expired, again.orphans) == (0, 0)


def test_an_upload_still_kept_is_not_an_orphan(runs_engine: Engine, directory: Path) -> None:
    # Older than an orphan may be, younger than the retention: only its row protects it.
    kept = add_upload(runs_engine, directory, age=timedelta(hours=2))
    age_file(kept, timedelta(hours=2))

    result = purge(runs_engine, directory, older_than=timedelta(hours=12))

    assert (result.expired, result.orphans) == (0, 0)
    assert kept.exists() and not deleted(runs_engine, kept)


def test_a_due_file_that_is_not_there_is_not_stamped(runs_engine: Engine, directory: Path) -> None:
    gone = add_upload(runs_engine, directory, age=timedelta(days=3))
    there = add_upload(runs_engine, directory, age=timedelta(days=3))
    orphan = directory / f"{uuid4()}.png"
    orphan.write_bytes(b"x")
    age_file(orphan, timedelta(hours=2))
    gone.unlink()

    result = purge(runs_engine, directory, older_than=DAY)

    assert (result.expired, result.missing) == (1, 1)
    assert deleted(runs_engine, there) and not deleted(runs_engine, gone)


def test_the_wrong_directory_changes_nothing(
    runs_engine: Engine, directory: Path, tmp_path: Path
) -> None:
    old = add_upload(runs_engine, directory, age=timedelta(days=3))
    other = tmp_path / "other"
    other.mkdir()
    orphan = other / f"{uuid4()}.png"
    orphan.write_bytes(b"x")
    age_file(orphan, timedelta(hours=2))

    result = purge(runs_engine, other, older_than=DAY)

    assert (result.expired, result.orphans, result.missing) == (0, 0, 1)
    assert orphan.exists() and old.exists() and not deleted(runs_engine, old)


def test_orphans(runs_engine: Engine, directory: Path) -> None:
    old_orphan = directory / f"{uuid4()}.jpg"
    old_temporary = directory / f".{uuid4()}.tmp"
    new_orphan = directory / f"{uuid4()}.pdf"
    foreign = directory / "notes.txt"
    for path in (old_orphan, old_temporary, new_orphan, foreign):
        path.write_bytes(b"x")
    for path in (old_orphan, old_temporary, foreign):
        age_file(path, timedelta(hours=2))

    result = purge(runs_engine, directory, older_than=DAY)

    assert result.orphans == 2
    assert sorted(directory.iterdir()) == sorted([new_orphan, foreign])


def test_links_are_not_followed(runs_engine: Engine, directory: Path, tmp_path: Path) -> None:
    outside = tmp_path / "keep"
    outside.write_bytes(b"keep")
    link = directory / f"{uuid4()}.png"
    link.symlink_to(outside)
    age_file(outside, timedelta(days=2))

    purge(runs_engine, directory, older_than=DAY)

    assert outside.read_bytes() == b"keep"


def test_refuses_a_directory_that_is_a_link(
    runs_engine: Engine, directory: Path, tmp_path: Path
) -> None:
    old = add_upload(runs_engine, directory, age=timedelta(days=3))
    link = tmp_path / "link"
    link.symlink_to(directory, target_is_directory=True)

    with pytest.raises(UnsafeUploadDir):
        purge(runs_engine, link, older_than=DAY)

    assert old.exists() and not deleted(runs_engine, old)


@pytest.mark.parametrize("age", [timedelta(minutes=1), timedelta(days=3)])
def test_a_missing_directory_with_kept_uploads_is_an_error(
    runs_engine: Engine, directory: Path, tmp_path: Path, age: timedelta
) -> None:
    old = add_upload(runs_engine, directory, age=age)

    with pytest.raises(PurgeError, match="does not exist"):
        purge(runs_engine, tmp_path / "not-there", older_than=DAY)

    assert not deleted(runs_engine, old)


def test_a_missing_directory_with_nothing_kept_is_fine(runs_engine: Engine, tmp_path: Path) -> None:
    result = purge(runs_engine, tmp_path / "not-there", older_than=DAY)

    assert (result.expired, result.orphans, result.missing) == (0, 0, 0)


def test_command(
    runs_engine: Engine,
    directory: Path,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old = add_upload(runs_engine, directory, age=timedelta(hours=3))
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("UPLOAD_DIR", str(directory))
    cli.get_settings.cache_clear()

    cli.main(["purge", "--older-than-hours", "2"])

    cli.get_settings.cache_clear()
    assert not old.exists()
    assert "1 expired" in capsys.readouterr().out


@pytest.fixture
def command_environment(
    database_url: str, directory: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("UPLOAD_DIR", str(directory))
    cli.get_settings.cache_clear()
    yield
    cli.get_settings.cache_clear()


@pytest.mark.parametrize(("hours", "kept"), [(13, False), (11, True)])
def test_the_command_keeps_twelve_hours_by_default(
    runs_engine: Engine, directory: Path, command_environment: None, hours: int, kept: bool
) -> None:
    path = add_upload(runs_engine, directory, age=timedelta(hours=hours))

    cli.main(["purge"])

    assert path.exists() is kept


def test_the_command_fails_loudly_on_missing_files(
    runs_engine: Engine,
    directory: Path,
    command_environment: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    add_upload(runs_engine, directory, age=timedelta(days=2)).unlink()

    with pytest.raises(SystemExit) as stopped:
        cli.main(["purge"])

    assert stopped.value.code == 1
    assert "UPLOAD_DIR" in capsys.readouterr().err


def test_the_command_fails_loudly_without_the_directory(
    runs_engine: Engine,
    directory: Path,
    command_environment: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    add_upload(runs_engine, directory, age=timedelta(days=2)).unlink()
    directory.rmdir()

    with pytest.raises(SystemExit) as stopped:
        cli.main(["purge"])

    assert stopped.value.code == 1
    assert "does not exist" in capsys.readouterr().err
