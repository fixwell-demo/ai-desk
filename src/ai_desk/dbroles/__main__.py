"""`python -m ai_desk.dbroles ensure-app-role`, run with the URL of an admin."""

import argparse
import os
from collections.abc import Sequence

from sqlalchemy import create_engine, make_url
from sqlalchemy.exc import ArgumentError

from ai_desk.dbroles.app_role import ensure_app_role


def _user(url: str) -> str | None:
    try:
        return make_url(url).username
    except (ArgumentError, ValueError):
        return None


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ai_desk.dbroles")
    parser.add_argument("command", choices=["ensure-app-role"])
    parser.parse_args(argv)
    # Not from Settings: the application is never to hold the admin URL.
    url, admin_url = os.environ.get("DATABASE_URL"), os.environ.get("ADMIN_DATABASE_URL")
    if not url:
        parser.error("DATABASE_URL is not set")
    if not admin_url:
        parser.error("ADMIN_DATABASE_URL is not set")
    if _user(url) == _user(admin_url):
        parser.error("DATABASE_URL and ADMIN_DATABASE_URL must name different roles")

    engine = create_engine(admin_url)
    try:
        name = ensure_app_role(engine, url)
    except ValueError as error:
        parser.error(str(error))
    finally:
        engine.dispose()
    print(f"Application role {name} is ready.")


if __name__ == "__main__":
    main()
