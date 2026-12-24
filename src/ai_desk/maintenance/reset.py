"""Puts the demo content back, and keeps what the caps and the run log are counted from."""

import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from sqlalchemy import ColumnElement, CursorResult, Engine, and_, delete, func, select, update
from sqlalchemy.orm import Session

from ai_desk.approvals.seed import seed as seed_approvals
from ai_desk.documents.files import EXTENSIONS
from ai_desk.models import ApprovalItem, ExtractionRun, TriageRun
from ai_desk.tenants.seed import seed as seed_tenants

logger = logging.getLogger(__name__)

# The daily budget and the hourly limit per visitor are counted from the runs, and the run
# log shows them: only old ones go.
DEFAULT_KEEP_DAYS = 30
# A younger pending run may still be in flight.
IN_FLIGHT = timedelta(days=1)
# An upload's file is written before its row is committed, so one this young may have no row
# yet. It is never removed, nor is the run of an upload that young stamped as removed: the
# next night takes both.
JUST_WRITTEN = timedelta(minutes=10)
# Only names the app gives to what it stores. Anything else is left alone, so that a wrong
# UPLOAD_DIR cannot cost somebody their files.
_ID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_SUFFIXES = "|".join(re.escape(suffix) for suffix in EXTENSIONS.values())
_OWN_NAME = re.compile(rf"(?:(?P<id>{_ID})(?:{_SUFFIXES})|\.{_ID}\.tmp)")


class ResetError(RuntimeError):
    """The reset could not do its work, and says why."""


@dataclass(frozen=True)
class ResetResult:
    uploads: int
    items: int
    runs: int


def _in_flight(table: type[TriageRun] | type[ExtractionRun]) -> ColumnElement[bool]:
    return and_(table.status == "pending", table.created_at > func.now() - IN_FLIGHT)


def _check_directory(directory: Path) -> None:
    if directory.is_symlink() or not directory.is_dir():
        raise ResetError("UPLOAD_DIR is not a directory")
    if not os.access(directory, os.R_OK | os.W_OK | os.X_OK):
        raise ResetError("UPLOAD_DIR is not writable")


def _remove_uploads(engine: Engine, directory: Path) -> int:
    with Session(engine) as session:
        # Stamped before removal: a failure then leaves a file without a kept run, never a
        # run that points at a missing file.
        session.execute(
            update(ExtractionRun)
            .where(
                ExtractionRun.file_id.is_not(None),
                ExtractionRun.file_deleted_at.is_(None),
                ~_in_flight(ExtractionRun),
                ExtractionRun.created_at <= func.now() - JUST_WRITTEN,
            )
            .values(file_deleted_at=func.now())
        )
        session.commit()
        kept = set(
            session.scalars(
                select(ExtractionRun.file_id).where(
                    ExtractionRun.file_id.is_not(None), _in_flight(ExtractionRun)
                )
            )
        )
    removed = failed = 0
    written_before = time.time() - JUST_WRITTEN.total_seconds()
    with os.scandir(directory) as entries:
        for entry in entries:
            name = _OWN_NAME.fullmatch(entry.name)
            if not name or (name["id"] and UUID(name["id"]) in kept):
                continue
            try:
                if entry.stat(follow_symlinks=False).st_mtime > written_before:
                    continue
                # Removes a link itself, never what it points at.
                Path(entry.path).unlink(missing_ok=True)
                removed += 1
            except OSError as error:
                logger.warning("An upload could not be removed: %s", type(error).__name__)
                failed += 1
    if failed:
        raise ResetError(f"{failed} uploads in UPLOAD_DIR could not be removed")
    return removed


def _deleted(session: Session, statement: Any) -> int:
    return cast("CursorResult[Any]", session.execute(statement)).rowcount


def reset(engine: Engine, upload_dir: Path, *, keep_days: int = DEFAULT_KEEP_DAYS) -> ResetResult:
    """`engine` connects as an admin of the database. Raises `ResetError`."""
    _check_directory(upload_dir)
    uploads = _remove_uploads(engine, upload_dir)
    with Session(engine) as session:
        items = _deleted(session, delete(ApprovalItem).where(ApprovalItem.source != "seed"))
        session.commit()
    seed_approvals(engine, reset=True)
    seed_tenants(engine, reset=True)
    runs = 0
    with Session(engine) as session:
        for table in (TriageRun, ExtractionRun):
            old = table.created_at < func.now() - timedelta(days=keep_days)
            runs += _deleted(session, delete(table).where(old, ~_in_flight(table)))
        session.commit()
    return ResetResult(uploads=uploads, items=items, runs=runs)
