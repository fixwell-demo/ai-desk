"""`python -m ai_desk.maintenance migrate` and `python -m ai_desk.maintenance reset
[--keep-days 30]`. Both exit 1 when they cannot."""

import argparse
import sys
from collections.abc import Sequence

from sqlalchemy import create_engine

from ai_desk.config import get_settings
from ai_desk.maintenance.migrate import SchemaIncomplete, migrate
from ai_desk.maintenance.reset import DEFAULT_KEEP_DAYS, ResetError, reset


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ai_desk.maintenance")
    parser.add_argument("command", choices=["migrate", "reset"])
    parser.add_argument("--keep-days", type=int, help=f"reset: default {DEFAULT_KEEP_DAYS}")
    args = parser.parse_args(argv)
    if args.keep_days is not None and args.command != "reset":
        parser.error("--keep-days goes with reset only")
    keep_days = DEFAULT_KEEP_DAYS if args.keep_days is None else args.keep_days
    if keep_days < 0:
        parser.error("--keep-days must not be negative")
    settings = get_settings()
    if args.command == "migrate":
        try:
            migrate(settings.database_url)
        except SchemaIncomplete as error:
            print(f"Not migrated: {error}.", file=sys.stderr)
            raise SystemExit(1) from None
        return
    engine = create_engine(settings.database_url)
    try:
        done = reset(engine, settings.upload_dir, keep_days=keep_days)
    except ResetError as error:
        print(f"Not reset: {error}.", file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        engine.dispose()
    print(
        f"Reset: {done.uploads} uploads removed, {done.items} approval items deleted, "
        f"{done.runs} old runs deleted, examples and both companies restored."
    )


if __name__ == "__main__":
    main()
