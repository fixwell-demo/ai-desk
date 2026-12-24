"""Reading as the role that may only SELECT the two views of the `mcp` schema."""

import asyncio
import logging
from collections.abc import Coroutine, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Column,
    Date,
    Integer,
    MetaData,
    RowMapping,
    Select,
    Table,
    Text,
    event,
    func,
    select,
)
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

logger = logging.getLogger(__name__)

# The role takes five connections: three for the tools, leaving the rest for a second process
# or for someone looking at the database.
POOL_SIZE = 3
CONNECT_TIMEOUT_SECONDS = 2
POOL_TIMEOUT_SECONDS = 5
# Over the role's statement_timeout of 5 seconds, which only a server that still answers enforces.
READ_DEADLINE_SECONDS: float = 7

views = MetaData(schema="mcp")
customers = Table(
    "customers",
    views,
    Column("id", Text),
    Column("name", Text),
    Column("email_masked", Text),
    Column("phone_masked", Text),
    Column("town", Text),
    Column("open_jobs", Integer),
)
jobs = Table(
    "jobs",
    views,
    Column("id", Text),
    Column("customer_id", Text),
    Column("category", Text),
    Column("status", Text),
    Column("scheduled_for", Date),
    Column("description", Text),
)


# A select of any columns.
Query = Select[*tuple[Any, ...]]


class DatabaseUnavailable(Exception):
    """A read did not happen. Says nothing about why: the caller's answer must not either."""


# Cancelled at a deadline and still cleaning up; referenced so that they are not collected.
_abandoned: set[asyncio.Task[Any]] = set()


def _forget_task(task: asyncio.Task[Any]) -> None:
    _abandoned.discard(task)
    if not task.cancelled():
        task.exception()  # mark as retrieved; the answer has gone already


async def within[T](seconds: float, work: Coroutine[Any, Any, T]) -> T:
    """The result of `work`, or TimeoutError after `seconds`, without waiting for it to stop.

    Not `asyncio.timeout`, which waits: on cancellation the driver asks the server to cancel,
    and against a silent one gives up only some ten seconds later. It then closes the
    connection, and SQLAlchemy drops from the pool any connection that a cancellation hit.
    """
    task = asyncio.create_task(work)
    try:
        done, _ = await asyncio.wait({task}, timeout=seconds)
    finally:
        # Also when the caller is cancelled: the work must not go on for nobody.
        if not task.done():
            task.cancel()
            _abandoned.add(task)
            task.add_done_callback(_forget_task)
    if not done:
        raise TimeoutError
    return task.result()


def _forget_tenant(connection: DBAPIConnection, *_: object) -> None:
    """A tenant left on the session would be that of the next read, should it set none."""
    cursor = connection.cursor()
    try:
        # Not RESET, which would bring back a default set for the role or the database.
        cursor.execute("SELECT set_config('app.tenant_id', '', false)")
    finally:
        cursor.close()
    # So that it holds even if what follows is rolled back.
    connection.commit()


def create_reader_engine(url: str) -> AsyncEngine:
    engine = create_async_engine(
        url,
        pool_size=POOL_SIZE,
        max_overflow=0,
        pool_timeout=POOL_TIMEOUT_SECONDS,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
    )
    event.listen(engine.sync_engine, "checkout", _forget_tenant)
    return engine


class TenantReader:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def run(self, tenant_id: UUID, statement: Query) -> Sequence[RowMapping]:
        """One select, seeing only the rows of `tenant_id`."""
        try:
            return await within(READ_DEADLINE_SECONDS, self._read(tenant_id, statement))
        # OSError covers TimeoutError, the deadline's.
        except (SQLAlchemyError, OSError) as error:
            # Only the type: driver messages carry SQL and connection details.
            logger.warning("MCP read failed: %s", type(error).__name__)
            raise DatabaseUnavailable from None

    async def _read(self, tenant_id: UUID, statement: Query) -> Sequence[RowMapping]:
        async with self.engine.begin() as connection:
            # Local to this transaction, so nothing of it stays on the pooled connection.
            await connection.execute(select(func.set_config("app.tenant_id", str(tenant_id), True)))
            return (await connection.execute(statement)).mappings().all()
