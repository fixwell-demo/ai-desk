"""Sends each case through `run_triage`, as the service does, and sorts out what came back."""

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

import httpx2
from anthropic import AsyncAnthropic

from ai_desk.evals.dataset import EvalCase, dataset_digest
from ai_desk.evals.grader import CaseGrade, grade, labels_of
from ai_desk.evals.metrics import compute_metrics
from ai_desk.evals.report import EvalRun, RunKind
from ai_desk.evals.rows import ErrorKind, EvalRow, RecordingError, RowClass, RunError
from ai_desk.replay import ModelWatchTransport, ReplayTransport
from ai_desk.triage.agent import MAX_TOKENS, OUTPUT_CONFIG, TriageOutcome, run_triage
from ai_desk.triage.directory import Directory


@dataclass(frozen=True)
class CaseClient:
    client: AsyncAnthropic
    # Filled as requests go and answers arrive: the outcome of a run does not say what was
    # sent, which model answered or whether the answer was one.
    watch: ModelWatchTransport


ClientFor = Callable[[EvalCase, int], AbstractAsyncContextManager[CaseClient]]


@asynccontextmanager
async def observed_client(
    transport: httpx2.AsyncBaseTransport,
    build: Callable[[httpx2.AsyncBaseTransport], AsyncAnthropic],
) -> AsyncGenerator[CaseClient]:
    """A client over `transport` whose answers are watched for the model they name."""
    watch = ModelWatchTransport(transport)
    async with build(watch) as client:
        yield CaseClient(client, watch)


def utc_now() -> datetime:
    return datetime.now(UTC)


def _classify(
    case: EvalCase, rep: int, outcome: TriageOutcome, *, keep_latency: bool
) -> EvalRow | RunError:
    row_class: RowClass
    graded: CaseGrade | None = None
    match outcome.error_code:
        case None:
            row_class, graded = "scored", grade(case, outcome)
        case "invalid_output" | "too_many_turns" | "schema_failed" as code:
            row_class, graded = code, grade(case, outcome)
        case "refusal":
            row_class = "refused"
        case "max_tokens":
            row_class = "truncated"
        case "api_error" | "rate_limited" | "timeout" as code:
            return RunError(
                case_id=case.id,
                rep=rep,
                code=code,
                detail="the request did not get an answer",
                cost_usd=outcome.cost_usd,
            )
    return EvalRow(
        case_id=case.id,
        rep=rep,
        row_class=row_class,
        expected=case.expected,
        labels=labels_of(outcome),
        grade=graded,
        tool_calls=[call.name for call in outcome.tool_calls],
        turns=outcome.turns,
        usage=outcome.usage,
        cost_usd=outcome.cost_usd,
        latency_ms=outcome.latency_ms if keep_latency else None,
        unmetered_attempts=outcome.unmetered_attempts,
    )


async def run_eval(
    cases: list[EvalCase],
    *,
    kind: RunKind,
    client_for: ClientFor,
    model: str,
    directory: Directory,
    reps: int = 1,
    concurrency: int = 4,
    max_cost_usd: Decimal | None = None,
    now: Callable[[], datetime] = utc_now,
    on_outcome: Callable[[EvalCase, int, TriageOutcome], None] | None = None,
) -> EvalRun:
    """Every case `reps` times. A cost limit stops new case runs; those in flight finish."""
    started = now()
    slots = asyncio.Semaphore(concurrency)
    spent = Decimal(0)
    prompts: dict[tuple[str, int], str] = {}

    async def one(case: EvalCase, rep: int) -> EvalRow | RunError | None:
        nonlocal spent
        async with slots:
            if max_cost_usd is not None and spent >= max_cost_usd:
                return None
            try:
                async with client_for(case, rep) as observed:
                    outcome = await run_triage(
                        observed.client, case.inquiry, model=model, directory=directory
                    )
            except RecordingError as error:
                return RunError(
                    case_id=case.id,
                    rep=rep,
                    code=error.code,
                    detail=str(error),
                    cost_usd=Decimal(0),
                )
            spent += outcome.cost_usd
            # For graders that need the model's text, which the rows do not keep.
            if on_outcome:
                on_outcome(case, rep, outcome)
            watch = observed.watch
            if watch.prompt_digest:
                prompts[case.id, rep] = watch.prompt_digest

            def failed(code: ErrorKind, detail: str, cost: Decimal) -> RunError:
                return RunError(case_id=case.id, rep=rep, code=code, detail=detail, cost_usd=cost)

            if isinstance(watch.inner, ReplayTransport) and watch.inner.stale:
                detail = "the request changed since it was recorded: a live run is needed"
                return failed("stale_recording", detail, Decimal(0))
            if watch.not_messages:
                detail = "answered with status 200 by something other than the Messages API"
                return failed("bad_response", detail, outcome.cost_usd)
            others = [served for served in watch.served_models if served != model]
            if others:
                detail = f"asked for {model}, answered by {others[0]}"
                return failed("model_mismatch", detail, outcome.cost_usd)
            return _classify(case, rep, outcome, keep_latency=kind == "live")

    results = await asyncio.gather(
        *(one(case, rep) for case in cases for rep in range(1, reps + 1))
    )
    rows = [result for result in results if isinstance(result, EvalRow)]
    errors = [result for result in results if isinstance(result, RunError)]
    skipped = sum(result is None for result in results)

    reasons: list[str] = []
    if skipped:
        reasons.append(
            f"cost limit of USD {max_cost_usd} reached: {skipped} of {len(results)} case runs "
            "not started"
        )
    if errors:
        reasons.append(f"{len(errors)} case runs ended in an error")
    effort = OUTPUT_CONFIG.get("effort")
    return EvalRun(
        kind=kind,
        model=model,
        effort=effort,
        max_tokens=MAX_TOKENS,
        dataset_digest=dataset_digest(cases),
        dataset_size=len(cases),
        prompt_fingerprint=next((prompts[key] for key in sorted(prompts)), None),
        reps=reps,
        started_at=started,
        finished_at=now(),
        complete=not reasons,
        incomplete_reason="; ".join(reasons) or None,
        rows=rows,
        errors=errors,
        metrics=compute_metrics(rows, errors, cases, complete=not reasons),
    )
