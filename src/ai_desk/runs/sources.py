"""Where the runs of each skill come from. `SOURCES` is the list of skills that have a log."""

import logging
from collections.abc import Awaitable, Callable

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import State

from ai_desk.evals.dataset import evals_dir
from ai_desk.evals.publish import PublishedReport, ResistanceRun
from ai_desk.models import ExtractionRun, TriageRun
from ai_desk.runs import formatters
from ai_desk.runs.schemas import MAX_RUNS, Run
from ai_desk.triage.service import hash_ip

logger = logging.getLogger(__name__)

# The names of the signed services, as their runs are hashed.
SIGNED_CLIENTS = ("automation", "ops-app")


def load_injection_run() -> ResistanceRun | None:
    """The committed live run of the injection set. A bad file is skipped."""
    try:
        return ResistanceRun.model_validate_json(
            (evals_dir() / "injection" / "live.json").read_bytes()
        )
    except FileNotFoundError:
        return None
    except (OSError, ValidationError) as error:
        # The type only: a validation error repeats what the file holds.
        logger.warning("skipped the injection run file: %s", type(error).__name__)
        return None


async def _newest[T: (TriageRun, ExtractionRun)](session: AsyncSession, table: type[T]) -> list[T]:
    # A pending row is money held for a call in flight, not a run.
    statement = (
        select(table)
        .where(table.status != "pending")
        .order_by(table.created_at.desc())
        .limit(MAX_RUNS)
    )
    return list(await session.scalars(statement))


async def _triage(state: State) -> list[Run]:
    async with state.sessionmaker() as session:
        rows = await _newest(session, TriageRun)
    signed = {hash_ip(state.ip_hash_secret, name) for name in SIGNED_CLIENTS}
    return [formatters.triage_run(row, state.samples, signed) for row in rows]


async def _extraction(state: State) -> list[Run]:
    async with state.sessionmaker() as session:
        rows = await _newest(session, ExtractionRun)
    return [formatters.extraction_run(row, state.document_samples) for row in rows]


async def _costs(state: State) -> list[Run]:
    async with state.sessionmaker() as session:
        triaged = await _newest(session, TriageRun)
        read = await _newest(session, ExtractionRun)
    runs = [formatters.triage_cost(row) for row in triaged]
    runs += [formatters.extraction_cost(row) for row in read]
    return sorted(runs, key=lambda run: run.at, reverse=True)[:MAX_RUNS]


async def _mcp(state: State) -> list[Run]:
    return [formatters.mcp_call(call) for call in state.mcp_log.newest()]


async def _evaluations(state: State) -> list[Run]:
    reports: list[PublishedReport] = state.reports
    runs = [
        formatters.evaluation_run(item.report.runs[0])
        for item in reports
        if item.report.kind == "live"
    ]
    return sorted(runs, key=lambda run: run.at, reverse=True)[:MAX_RUNS]


async def _injection(state: State) -> list[Run]:
    run: ResistanceRun | None = state.injection_run
    return [] if run is None else [formatters.injection_run(run)]


async def _none_yet(state: State) -> list[Run]:
    return []


SOURCES: dict[str, Callable[[State], Awaitable[list[Run]]]] = {
    "llm-evaluation-suite": _evaluations,
    "ai-triage-agent": _triage,
    "mcp-server": _mcp,
    "prompt-injection-tests": _injection,
    "document-extraction-ocr": _extraction,
    "voice-ai-receptionist": _none_yet,
    "llm-cost-controls": _costs,
}
