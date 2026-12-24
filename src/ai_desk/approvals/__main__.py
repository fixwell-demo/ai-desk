"""`python -m ai_desk.approvals seed [--reset]`."""

import argparse
from collections.abc import Sequence

from sqlalchemy import create_engine

from ai_desk.approvals.seed import EXAMPLES, seed
from ai_desk.config import get_settings


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ai_desk.approvals")
    parser.add_argument("command", choices=["seed"])
    parser.add_argument(
        "--reset", action="store_true", help="remove the examples first, decisions and all"
    )
    args = parser.parse_args(argv)
    engine = create_engine(get_settings().database_url)
    try:
        added = seed(engine, reset=args.reset)
    finally:
        engine.dispose()
    print(f"Approval queue: {added} of {len(EXAMPLES)} examples added.")


if __name__ == "__main__":
    main()
