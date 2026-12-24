"""`python -m ai_desk.documents purge [--older-than-hours 24]`."""

import argparse
from collections.abc import Sequence
from datetime import timedelta

from sqlalchemy import create_engine

from ai_desk.config import get_settings
from ai_desk.documents.purge import purge


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ai_desk.documents")
    parser.add_argument("command", choices=["purge"])
    parser.add_argument("--older-than-hours", type=int, default=24)
    args = parser.parse_args(argv)
    if args.older_than_hours < 0:
        parser.error("--older-than-hours must not be negative")
    settings = get_settings()
    engine = create_engine(settings.database_url)
    try:
        result = purge(
            engine, settings.upload_dir, older_than=timedelta(hours=args.older_than_hours)
        )
    finally:
        engine.dispose()
    print(f"Uploads purged: {result.expired} expired, {result.orphans} without a run.")


if __name__ == "__main__":
    main()
