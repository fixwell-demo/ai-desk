"""`python -m ai_desk.tenants seed [--reset]` and `python -m ai_desk.tenants ensure-login-role`."""

import argparse
from collections.abc import Sequence

from sqlalchemy import create_engine

from ai_desk.config import get_settings
from ai_desk.tenants.login_role import ensure_login_role
from ai_desk.tenants.seed import seed


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ai_desk.tenants")
    parser.add_argument("command", choices=["seed", "ensure-login-role"])
    parser.add_argument(
        "--reset", action="store_true", help="seed: remove both tenants and their records first"
    )
    args = parser.parse_args(argv)
    if args.reset and args.command != "seed":
        parser.error("--reset goes with seed only")
    settings = get_settings()
    url = settings.mcp_db_readonly_url
    if args.command == "ensure-login-role" and url is None:
        parser.error("MCP_DB_READONLY_URL is not set")

    engine = create_engine(settings.database_url)
    try:
        if args.command == "seed":
            done = seed(engine, reset=args.reset)
            print(
                f"Tenants: {done.tenants} seeded, with {done.customers} customers "
                f"and {done.jobs} jobs."
            )
        elif url is not None:
            try:
                name = ensure_login_role(engine, url.get_secret_value())
            except ValueError as error:
                parser.error(str(error))
            print(f"Login role {name} is ready.")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
