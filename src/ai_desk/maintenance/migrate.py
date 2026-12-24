"""Brings the schema up to date, unless the database is ahead of this version.

A failed deploy puts the previous image back, which may then find a revision it has no
script for. `alembic upgrade` fails on that, and the previous version could not start.
"""

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool


def unknown_revisions(database_url: str, config: Config) -> list[str]:
    """What the database is stamped with that the migration scripts here do not hold."""
    engine = create_engine(database_url, poolclass=NullPool)
    try:
        with engine.connect() as connection:
            current = MigrationContext.configure(connection).get_current_heads()
    finally:
        engine.dispose()
    known = {script.revision for script in ScriptDirectory.from_config(config).walk_revisions()}
    return sorted(set(current) - known)


def migrate(database_url: str) -> None:
    # Of the working directory, as the `alembic` command takes it.
    config = Config("alembic.ini")
    if unknown := unknown_revisions(database_url, config):
        print(
            f"The database is at revision {', '.join(unknown)}, which this version does not "
            "know: not migrating."
        )
        return
    # migrations/env.py takes the URL from the settings, which `database_url` came from.
    command.upgrade(config, "head")
