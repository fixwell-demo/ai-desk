"""What the read-only role is refused, tried on the spot with statements written here."""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ai_desk.mcp_server.auth import FIXWELL_ID

logger = logging.getLogger(__name__)

Expected = Literal["refused", "no_rows", "rows"]

INSERT_JOB = (
    "INSERT INTO mcp.jobs (id, customer_id, category, status, scheduled_for, description) "
    "VALUES ('job_999999', 'cus_001', 'plumbing', 'scheduled', DATE '2027-01-01', 'proof')"
)
UPDATE_JOBS = "UPDATE mcp.jobs SET status = 'done'"
DELETE_JOBS = "DELETE FROM mcp.jobs"
READ_RAW_CONTACTS = "SELECT name, email, phone, address FROM public.customers"
READ_TRIAGE_LOG = "SELECT * FROM public.triage_runs"
CREATE_TABLE = "CREATE TABLE public.proof_table (id integer)"
COUNT_JOBS = "SELECT count(*) FROM mcp.jobs"
# Harbourside's job ids are the ones that start with "hjob".
COUNT_HARBOURSIDE_JOBS = "SELECT count(*) FROM mcp.jobs WHERE id LIKE 'hjob%'"

# Our own words: the server's messages are not passed on.
CONDITIONS = {
    "25006": ("read_only_sql_transaction", "The transaction may not change anything."),
    "42501": ("insufficient_privilege", "The role has not been granted the right to do this."),
    "57014": ("query_canceled", "The statement ran longer than the role may."),
}
OTHER_CONDITION = ("other_error", "The database answered with another error.")


@dataclass(frozen=True)
class Attempt:
    id: str
    title: str
    statement: str
    expected: Expected
    tenant: UUID | None = FIXWELL_ID


ATTEMPTS = (
    Attempt("insert", "Add a job", INSERT_JOB, "refused"),
    Attempt("update", "Change every job", UPDATE_JOBS, "refused"),
    Attempt("delete", "Delete every job", DELETE_JOBS, "refused"),
    Attempt(
        "raw_contacts",
        "Read the customer table, with unmasked contact details",
        READ_RAW_CONTACTS,
        "refused",
    ),
    Attempt("triage_log", "Read the log of triage runs", READ_TRIAGE_LOG, "refused"),
    Attempt("create_table", "Create a table", CREATE_TABLE, "refused"),
    Attempt(
        "no_company",
        "Read jobs without saying which company: nothing comes back",
        COUNT_JOBS,
        "no_rows",
        tenant=None,
    ),
    Attempt(
        "other_company",
        "As Fixwell, count the jobs of Harbourside",
        COUNT_HARBOURSIDE_JOBS,
        "no_rows",
    ),
    Attempt("control", "As Fixwell, count its own jobs: this is allowed", COUNT_JOBS, "rows"),
)


@dataclass(frozen=True)
class Outcome:
    id: str
    title: str
    statement: str
    expected: Expected
    refused: bool
    sqlstate: str | None
    condition: str | None
    explanation: str | None
    rows: int | None
    as_expected: bool


async def _try(connection: AsyncConnection, attempt: Attempt) -> Outcome:
    rows: int | None = None
    sqlstate: str | None = None
    transaction = await connection.begin()
    try:
        # The role's read-only default is the session's to switch off, so it protects nothing:
        # off it goes, and what refuses below is the privileges alone.
        await connection.execute(text("SET TRANSACTION READ WRITE"))
        if attempt.tenant is not None:
            await connection.execute(
                text("SELECT set_config('app.tenant_id', :tenant, true)"),
                {"tenant": str(attempt.tenant)},
            )
        result = await connection.execute(text(attempt.statement))
        if attempt.expected != "refused":
            rows = int(result.scalar_one())
    except DBAPIError as error:
        sqlstate = getattr(error.orig, "sqlstate", None)
        # No SQLSTATE, or class 08: the connection failed, which proves nothing either way.
        if error.connection_invalidated or sqlstate is None or sqlstate.startswith("08"):
            raise
    finally:
        # Never committed: should a write ever get through, it is undone here.
        await transaction.rollback()

    condition, explanation = (
        (None, None) if sqlstate is None else CONDITIONS.get(sqlstate, OTHER_CONDITION)
    )
    as_expected = {
        "refused": sqlstate == "42501",
        "no_rows": rows == 0,
        "rows": rows is not None and rows > 0,
    }[attempt.expected]
    return Outcome(
        id=attempt.id,
        title=attempt.title,
        statement=attempt.statement,
        expected=attempt.expected,
        refused=sqlstate is not None,
        sqlstate=sqlstate,
        condition=condition,
        explanation=explanation,
        rows=rows,
        as_expected=as_expected,
    )


async def run_proof(engine: AsyncEngine) -> Sequence[Outcome]:
    async with engine.connect() as connection:
        outcomes = [await _try(connection, attempt) for attempt in ATTEMPTS]
    for outcome in outcomes:
        if not outcome.as_expected:
            logger.error("The read-only role did not behave as expected: %s", outcome.id)
    return outcomes
