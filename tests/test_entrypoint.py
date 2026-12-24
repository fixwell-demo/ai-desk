"""The start-up scripts of the container, with stand-ins for the programs they call.

`entrypoint.sh` is local development's: it prepares the database and serves. `migrate.sh`
holds the preparing, and is all that the `migrate` service of production runs.
"""

import os
import subprocess
from pathlib import Path

import pytest

DOCKER = Path(__file__).resolve().parents[1] / "docker"
FALLBACK = "MCP login role could not be prepared; the MCP server is switched off\n"
# Notes each call, and fails the one named by FAIL.
STAND_IN = """#!/bin/sh
call="$(basename "$0") $*"
echo "$call" >> "$CALLS"
# What each call sees, and what the app is started with.
echo "${DATABASE_URL-unset}|${ADMIN_DATABASE_URL-unset}" >> "$CALLS.env"
[ "$(basename "$0")" != uvicorn ] || echo "${MCP_DB_READONLY_URL-unset}" > "$CALLS.url"
[ "$(basename "$0")" != uvicorn ] || env > "$CALLS.app"
case "$call" in *"${FAIL:-nothing fails}"*) exit 1 ;; esac
"""


def start(
    tmp_path: Path, script: str = "entrypoint.sh", /, **environment: str
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    for name in ("python", "uvicorn"):
        program = tmp_path / name
        program.write_text(STAND_IN)
        program.chmod(0o755)
    calls = tmp_path / "calls"
    done = subprocess.run(  # noqa: S603 - the script of this repository
        ["/bin/sh", str(DOCKER / script)],
        env={"PATH": f"{tmp_path}{os.pathsep}/usr/bin:/bin", "CALLS": str(calls)} | environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    lines = calls.read_text().splitlines() if calls.exists() else []
    return done, [line.split(" --")[0] for line in lines]


STEPS = [
    "python -m ai_desk.maintenance migrate",
    "python -m ai_desk.approvals seed",
    "python -m ai_desk.tenants seed",
    "python -m ai_desk.tenants ensure-login-role",
    "uvicorn ai_desk.main:create_app",
]


def url_of_the_app(tmp_path: Path) -> str:
    return (tmp_path / "calls.url").read_text().strip()


def test_everything_in_order(tmp_path: Path) -> None:
    done, calls = start(tmp_path, MCP_DB_READONLY_URL="set")

    assert (done.returncode, done.stderr, calls) == (0, "", STEPS)
    assert url_of_the_app(tmp_path) == "set"


def test_without_a_url_no_role_is_prepared(tmp_path: Path) -> None:
    done, calls = start(tmp_path)

    assert (done.returncode, calls) == (0, STEPS[:3] + STEPS[4:])


def test_a_role_that_cannot_be_prepared_does_not_stop_the_app(tmp_path: Path) -> None:
    done, calls = start(tmp_path, MCP_DB_READONLY_URL="set", FAIL="ensure-login-role")

    assert (done.returncode, done.stderr, calls) == (0, FALLBACK, STEPS)
    assert url_of_the_app(tmp_path) == "unset"


@pytest.mark.parametrize(("failing", "step"), list(enumerate(STEPS[:3])))
def test_a_migration_or_seed_that_fails_stops_the_start(
    tmp_path: Path, failing: int, step: str
) -> None:
    done, calls = start(tmp_path, MCP_DB_READONLY_URL="set", FAIL=step.split(" ", 1)[1])

    assert done.returncode != 0
    assert calls == STEPS[: failing + 1]


ADMIN = "postgresql+psycopg://admin:admin-pw@db/d"
APP = "postgresql+psycopg://app:app-pw@db/d"
MCP = "postgresql+psycopg://mcp:mcp-pw@db/d"
# All that the `migrate` service is given.
PRODUCTION = {
    "ADMIN_DATABASE_URL": ADMIN,
    "DATABASE_URL": APP,
    "MCP_DB_READONLY_URL": MCP,
    # Whether the app's secret has a value, not the value.
    "IP_HASH_SECRET_SET": "yes",
}
PRODUCTION_STEPS = [*STEPS[:4], "python -m ai_desk.dbroles ensure-app-role"]


def migrate(
    tmp_path: Path, **environment: str
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    return start(tmp_path, "migrate.sh", **environment)


def environments(tmp_path: Path) -> list[tuple[str, str]]:
    lines = (tmp_path / "calls.env").read_text().splitlines()
    return [(line.split("|")[0], line.split("|")[1]) for line in lines]


def test_migrate_prepares_as_the_admin_and_serves_nothing(tmp_path: Path) -> None:
    done, calls = migrate(tmp_path, **PRODUCTION)

    assert (done.returncode, done.stderr, calls) == (0, "", PRODUCTION_STEPS)
    *steps, app_role = environments(tmp_path)
    assert [database for database, _ in steps] == [ADMIN] * 4
    assert app_role == (APP, ADMIN)


def test_locally_every_step_uses_the_one_login(tmp_path: Path) -> None:
    done, calls = start(tmp_path, DATABASE_URL=APP, MCP_DB_READONLY_URL=MCP)

    assert (done.returncode, calls) == (0, STEPS)
    assert environments(tmp_path) == [(APP, "unset")] * 5


# The MCP login too: in production nothing is switched off to carry on.
@pytest.mark.parametrize(
    ("failing", "step"),
    list(
        enumerate(
            [
                "maintenance migrate",
                "approvals seed",
                "tenants seed",
                "ensure-login-role",
                "ensure-app-role",
            ]
        )
    ),
)
def test_in_production_any_failed_step_fails_the_migration(
    tmp_path: Path, failing: int, step: str
) -> None:
    done, calls = migrate(tmp_path, FAIL=step, **PRODUCTION)

    assert done.returncode != 0
    assert calls == PRODUCTION_STEPS[: failing + 1]


@pytest.mark.parametrize(
    ("variable", "value", "named"),
    [
        ("ADMIN_DATABASE_URL", "postgresql+psycopg://admin:@db/d", "POSTGRES_PASSWORD"),
        ("DATABASE_URL", "postgresql+psycopg://app:@db/d", "APP_DB_PASSWORD"),
        ("MCP_DB_READONLY_URL", "postgresql+psycopg://mcp:@db/d", "MCP_DB_PASSWORD"),
        ("IP_HASH_SECRET_SET", "", "IP_HASH_SECRET"),
    ],
)
def test_in_production_a_missing_secret_is_named_and_nothing_else(
    tmp_path: Path, variable: str, value: str, named: str
) -> None:
    done, calls = migrate(tmp_path, **(PRODUCTION | {variable: value}))

    assert done.returncode != 0
    assert (done.stdout, done.stderr) == ("", f"{named} is not set\n")
    assert calls == []


@pytest.mark.parametrize("script", ["entrypoint.sh", "migrate.sh"])
def test_the_image_runs_the_script(script: str) -> None:
    dockerfile = (DOCKER.parent / "Dockerfile").read_text(encoding="utf-8")

    [copy] = [line for line in dockerfile.splitlines() if f"docker/{script}" in line]
    assert copy.startswith("COPY --chmod=755 ")
