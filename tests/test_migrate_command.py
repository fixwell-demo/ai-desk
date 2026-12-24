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
        # As before 0004, which added this table. 0005 only revokes: running it again is harmless.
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


@pytest.mark.parametrize(
    ("statement", "named"),
    [
        ("DROP TABLE extraction_runs", "table extraction_runs"),
        ("ALTER TABLE tenants DROP COLUMN slug", "column tenants.slug"),
    ],
)
def test_an_unknown_revision_does_not_hide_a_missing_part(
    engine: Engine, capsys: pytest.CaptureFixture[str], statement: str, named: str
) -> None:
    """A migration reverted and replaced: the revision is unknown, and the schema is behind."""
    main(["migrate"])
    with engine.begin() as connection:
        connection.execute(text(statement))
    stamp(engine, NEWER)
    capsys.readouterr()

    with pytest.raises(SystemExit) as raised:
        main(["migrate"])

    assert raised.value.code == 1
    out, err = capsys.readouterr()
    assert out == ""
    # Alembic logs to stderr too, once something in this process has configured logging.
    assert [line for line in err.splitlines() if not line.startswith("INFO ")] == [
        f"Not migrated: the database is at revision {NEWER}, which this version does not know, "
        f"and it lacks {named}."
    ]
    assert revision(engine) == NEWER
