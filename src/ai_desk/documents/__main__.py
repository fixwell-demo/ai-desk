"""`python -m ai_desk.documents purge [--older-than-hours 12]`. Exits 1 when it cannot."""

import argparse
import sys
from collections.abc import Sequence
from datetime import timedelta

from sqlalchemy import create_engine

from ai_desk.config import get_settings
from ai_desk.documents.purge import PurgeError, purge

# Run hourly, this keeps every upload for less than a day.
DEFAULT_HOURS = 12


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ai_desk.documents")
    parser.add_argument("command", choices=["purge"])
    parser.add_argument("--older-than-hours", type=int, default=DEFAULT_HOURS)
    args = parser.parse_args(argv)
    if args.older_than_hours < 0:
        parser.error("--older-than-hours must not be negative")
    settings = get_settings()
    engine = create_engine(settings.database_url)
    try:
        result = purge(
            engine, settings.upload_dir, older_than=timedelta(hours=args.older_than_hours)
        )
    except PurgeError as error:
        print(f"Uploads not purged: {error}.", file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        engine.dispose()
    print(f"Uploads purged: {result.expired} expired, {result.orphans} without a run.")
    if result.missing:
        print(
            f"{result.missing} uploads due for deletion are not in UPLOAD_DIR; they are left "
            "as kept. Is this the directory the app writes to?",
            file=sys.stderr,
        )
        raise SystemExit(1)


if __name__ == "__main__":
    main()
