"""Removes uploads that have been kept long enough, and files no run knows about."""

import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import cast
from uuid import UUID

from sqlalchemy import ColumnElement, Engine, func, select, update
from sqlalchemy.orm import Session

from ai_desk.documents.files import MediaType, file_path
from ai_desk.models import ExtractionRun

logger = logging.getLogger(__name__)

# A file without a row may be one whose row is about to be written.
ORPHAN_AGE_SECONDS = 3600
# Only names this service gives. Anything else in the directory is left alone, so that a
# wrong UPLOAD_DIR cannot cost somebody their files.
_ID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_OWN_NAME = re.compile(rf"(?:{_ID}\.(?:png|jpg|pdf)|\.{_ID}\.tmp)")


class PurgeError(RuntimeError):
    """The purge could not do its work, and says why."""


class UnsafeUploadDir(PurgeError):
    pass


@dataclass(frozen=True)
class PurgeResult:
    expired: int = 0
    orphans: int = 0
    # Due for deletion, but no longer in the directory: stamped all the same.
    gone: int = 0


def _remove(path: Path) -> bool:
    try:
        # Removes a link itself, never what it points at.
        path.unlink(missing_ok=True)
    except OSError as error:
        logger.warning("An upload could not be removed: %s", type(error).__name__)
        return False
    return True


def purge(engine: Engine, upload_dir: Path, *, older_than: timedelta) -> PurgeResult:
    if upload_dir.is_symlink():
        raise UnsafeUploadDir("UPLOAD_DIR is a symbolic link: nothing was deleted")
    kept = (
        ExtractionRun.file_id.is_not(None),
        ExtractionRun.file_deleted_at.is_(None),
    )
    uploads = select(ExtractionRun.file_id, ExtractionRun.media_type).where(*kept)
    if not upload_dir.is_dir():
        with Session(engine) as session:
            if session.execute(uploads.limit(1)).first():
                raise PurgeError("UPLOAD_DIR does not exist, but uploads are kept in it")
        return PurgeResult()
    directory = upload_dir.resolve()

    def paths(session: Session, *also: ColumnElement[bool]) -> dict[UUID, Path]:
        return {
            file_id: file_path(directory, file_id, cast(MediaType, media_type))
            for file_id, media_type in session.execute(uploads.where(*also))
            if file_id is not None
        }

    expired = gone = orphans = 0
    with Session(engine) as session:
        due = paths(session, ExtractionRun.created_at < func.now() - older_than)
        # A wrong path must not mark files as deleted that are still somewhere.
        if due and not any(os.path.lexists(path) for path in paths(session).values()):
            raise PurgeError("UPLOAD_DIR holds none of the uploads that are kept")
        for file_id, path in due.items():
            present = os.path.lexists(path)
            # Stamped before it is removed: whatever fails from here leaves a file without a
            # run, which the sweep below finds again, and never a run without its file.
            session.execute(
                update(ExtractionRun)
                .where(ExtractionRun.file_id == file_id)
                .values(file_deleted_at=func.now())
            )
            session.commit()
            if present:
                _remove(path)
                expired += 1
            else:
                gone += 1
        known = {path.name for path in paths(session).values()}
    stale_before = time.time() - ORPHAN_AGE_SECONDS
    with os.scandir(directory) as entries:
        for entry in entries:
            if (
                _OWN_NAME.fullmatch(entry.name)
                and entry.name not in known
                and entry.is_file(follow_symlinks=False)
                and entry.stat(follow_symlinks=False).st_mtime < stale_before
                and _remove(Path(entry.path))
            ):
                orphans += 1
    return PurgeResult(expired=expired, orphans=orphans, gone=gone)
