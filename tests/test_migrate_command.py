"""`python -m ai_desk.maintenance migrate`: upgrades, but leaves a database that is ahead."""

from collections.abc import Iterator

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.pool import NullPool
from test_migrations import ALEMBIC_INI, _new_database

from ai_desk.config import get_settings
from ai_desk.maintenance.__main__ import main

pytestmark = pytest.mark.integration

HEAD = ScriptDirectory.from_config(Config(ALEMBIC_INI)).get_current_head()
# No migration of this code base: what a newer version would have left.
NEWER = "9999_from_a_newer_version"


@pytest.fixture
def engine(database_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """A new, empty database of the same cluster, which the command is pointed at."""
    with _new_database(database_url) as url:
        monkeypatch.setenv("DATABASE_URL", url)
        monkeypatch.chdir(ALEMBIC_INI.parent)
        get_settings.cache_clear()
        engine = create_engine(url, poolclass=NullPool)
        yield engine
        engine.dispose()
    get_settings.cache_clear()


def revision(engine: Engine) -> str | None:
    with engine.connect() as connection:
        return connection.scalar(text("SELECT version_num FROM alembic_version"))


def stamp(engine: Engine, to: str) -> None:
    with engine.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = :to"), {"to": to})


def schema(engine: Engine) -> dict[str, list[str]]:
    found = inspect(engine)
    return {
        table: [column["name"] for column in found.get_columns(table)]
        for table in found.get_table_names()
    }


def test_an_empty_database_is_migrated(engine: Engine) -> None:
    main(["migrate"])

    assert revision(engine) == HEAD
    assert "extraction_runs" in schema(engine)


def test_a_database_at_head_is_left_as_it_is(
    engine: Engine, capsys: pytest.CaptureFixture[str]
) -> None:
    main(["migrate"])
    before = schema(engine)
    capsys.readouterr()

    main(["migrate"])

    assert (revision(engine), schema(engine)) == (HEAD, before)
    assert capsys.readouterr().out == ""


def test_a_database_that_is_behind_is_upgraded(engine: Engine) -> None:
    main(["migrate"])
    with engine.begin() as connection:
        # As migration 0003 left it: 0004 added this table and nothing else.
        connection.execute(text("DROP TABLE extraction_runs"))
    stamp(engine, "0003")

    main(["migrate"])

    assert revision(engine) == HEAD
    assert "extraction_runs" in schema(engine)


def test_a_database_that_is_ahead_is_not_touched(
    engine: Engine, capsys: pytest.CaptureFixture[str]
) -> None:
    main(["migrate"])
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE tenants ADD COLUMN added_by_a_newer_version text"))
    stamp(engine, NEWER)
    before = schema(engine)
    capsys.readouterr()

    main(["migrate"])

    assert (revision(engine), schema(engine)) == (NEWER, before)
    assert capsys.readouterr().out == (
        f"The database is at revision {NEWER}, which this version does not know: not migrating.\n"
    )
