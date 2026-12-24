import asyncio
import logging

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from ai_desk.config import Settings

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_SECONDS = 2
CHECK_TIMEOUT_SECONDS: float = 3


def create_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(
        settings.database_url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
    )


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def _ping(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


# Checks abandoned at the deadline; referenced here so they are not garbage-collected.
_abandoned: set[asyncio.Task[None]] = set()


def _forget(task: asyncio.Task[None]) -> None:
    _abandoned.discard(task)
    if not task.cancelled():
        task.exception()  # mark as retrieved; the outcome no longer matters


async def check_database(engine: AsyncEngine) -> bool:
    task = asyncio.create_task(_ping(engine))
    done, _ = await asyncio.wait({task}, timeout=CHECK_TIMEOUT_SECONDS)
    if not done:
        # Answer at the deadline: the driver can take another ten seconds to give up
        # on a cancelled query, and awaiting the cancellation would wait with it.
        task.cancel()
        _abandoned.add(task)
        task.add_done_callback(_forget)
        logger.warning("Database check failed: timeout")
        return False
    error = task.exception()
    if error is None:
        return True
    if not isinstance(error, SQLAlchemyError | OSError):
        raise error
    # Only the type: driver messages can carry connection details.
    logger.warning("Database check failed: %s", type(error).__name__)
    return False
