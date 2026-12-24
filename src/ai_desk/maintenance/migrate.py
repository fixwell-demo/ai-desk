"""Brings the schema up to date, unless the database is ahead of this version.

A failed deploy puts the previous image back, which may then find a revision it has no
script for. `alembic upgrade` fails on that, and the previous version could not start.

An unknown revision does not prove the database is ahead: a migration may have been replaced
by another. So it is only left alone when it holds every table and column of the models.
"""

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, create_engine, inspect
from sqlalchemy.pool import NullPool

from ai_desk.models import Base


class SchemaIncomplete(RuntimeError):
    """The database cannot be migrated and lacks what this version needs."""


def _missing(connection: Connection) -> list[str]:
    """Tables and columns of the models that are not there. What is there besides is fine."""
    found = inspect(connection)
    missing: list[str] = []
    for table in Base.metadata.sorted_tables:
        if not found.has_table(table.name, schema=table.schema):
            missing.append(f"table {table.name}")
            continue
        columns = {column["name"] for column in found.get_columns(table.name, schema=table.schema)}
        missing += [f"column {table.name}.{c.name}" for c in table.columns if c.name not in columns]
    return missing


def migrate(database_url: str) -> None:
    """Raises `SchemaIncomplete`."""
    # Of the working directory, as the `alembic` command takes it.
    config = Config("alembic.ini")
    known = {script.revision for script in ScriptDirectory.from_config(config).walk_revisions()}
    engine = create_engine(database_url, poolclass=NullPool)
    try:
        with engine.connect() as connection:
            current = MigrationContext.configure(connection).get_current_heads()
            unknown = ", ".join(sorted(set(current) - known))
            missing = _missing(connection) if unknown else []
    finally:
        engine.dispose()
    if missing:
        raise SchemaIncomplete(
            f"the database is at revision {unknown}, which this version does not know, "
            f"and it lacks {', '.join(missing)}"
        )
    if unknown:
        print(
            f"The database is at revision {unknown}, which this version does not know: "
            "not migrating."
        )
        return
    # migrations/env.py takes the URL from the settings, which `database_url` came from.
    command.upgrade(config, "head")
