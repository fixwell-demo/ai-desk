"""What the container runs at its start, with stand-ins for the programs it calls."""

import os
import subprocess
from pathlib import Path

import pytest

ENTRYPOINT = Path(__file__).resolve().parents[1] / "docker" / "entrypoint.sh"
FALLBACK = "MCP login role could not be prepared; the MCP server is switched off\n"
# Notes each call, and fails the one named by FAIL.
STAND_IN = """#!/bin/sh
call="$(basename "$0") $*"
echo "$call" >> "$CALLS"
# What the app is started with.
[ "$(basename "$0")" != uvicorn ] || echo "${MCP_DB_READONLY_URL-unset}" > "$CALLS.url"
case "$call" in *"${FAIL:-nothing fails}"*) exit 1 ;; esac
"""


def start(tmp_path: Path, **environment: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    for name in ("alembic", "python", "uvicorn"):
        program = tmp_path / name
        program.write_text(STAND_IN)
        program.chmod(0o755)
    calls = tmp_path / "calls"
    done = subprocess.run(  # noqa: S603 - the script of this repository
        ["/bin/sh", str(ENTRYPOINT)],
        env={"PATH": f"{tmp_path}{os.pathsep}/usr/bin:/bin", "CALLS": str(calls)} | environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return done, [line.split(" --")[0] for line in calls.read_text().splitlines()]


STEPS = [
    "alembic upgrade head",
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
