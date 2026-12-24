"""Removes uploads that have been kept long enough, and files no run knows about."""

import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import cast

from sqlalchemy import Engine, func, select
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


class UnsafeUploadDir(RuntimeError):
    pass


@dataclass(frozen=True)
class PurgeResult:
    expired: int = 0
    orphans: int = 0


def purge(engine: Engine, upload_dir: Path, *, older_than: timedelta) -> PurgeResult:
    if upload_dir.is_symlink():
        raise UnsafeUploadDir("UPLOAD_DIR is a symbolic link: nothing was deleted")
    if not upload_dir.is_dir():
        # A wrong path must not mark files as deleted that are still somewhere.
        return PurgeResult()
    directory = upload_dir.resolve()
    expired = orphans = 0
    with Session(engine) as session:
        kept = (
            ExtractionRun.file_id.is_not(None),
            ExtractionRun.file_deleted_at.is_(None),
        )
        old = ExtractionRun.created_at < func.now() - older_than
        for run in session.scalars(select(ExtractionRun).where(*kept, old)):
            assert run.file_id is not None  # noqa: S101 - the query says so
            media_type = cast(MediaType, run.media_type)
            # Removes a link itself, never what it points at.
            file_path(directory, run.file_id, media_type).unlink(missing_ok=True)
            run.file_deleted_at = func.now()
            expired += 1
        session.commit()
        known = {
            file_path(directory, file_id, cast(MediaType, media_type)).name
            for file_id, media_type in session.execute(
                select(ExtractionRun.file_id, ExtractionRun.media_type).where(*kept)
            )
            if file_id is not None
        }
    stale_before = time.time() - ORPHAN_AGE_SECONDS
    with os.scandir(directory) as entries:
        for entry in entries:
            if (
                _OWN_NAME.fullmatch(entry.name)
                and entry.name not in known
                and entry.is_file(follow_symlinks=False)
                and entry.stat(follow_symlinks=False).st_mtime < stale_before
            ):
                Path(entry.path).unlink(missing_ok=True)
                orphans += 1
    return PurgeResult(expired=expired, orphans=orphans)
