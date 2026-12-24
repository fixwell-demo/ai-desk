"""`python -m ai_desk.evals check | run | report | live`."""

import argparse
import asyncio
import os
import sys
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

import httpx2
from anthropic import AsyncAnthropic

from ai_desk.claude import create_client
from ai_desk.config import Settings
from ai_desk.evals.baselines import (
    null_client_for,
    oracle_client_for,
    recorded_client_for,
    wrong_client_for,
)
from ai_desk.evals.dataset import EvalCase, dataset_path, evals_dir, load_dataset
from ai_desk.evals.gate import baseline_from, check, load_baseline
from ai_desk.evals.metrics import (
    FIELDS,
    Metrics,
    compute_metrics,
    majority_baseline,
    majority_labels,
)
from ai_desk.evals.publish import RUN_KINDS, build_report, write_report
from ai_desk.evals.recordings import (
    audit,
    has_recordings,
    remove_other_recordings,
    save_recording,
)
from ai_desk.evals.report import EvalRun, RunKind, write_run
from ai_desk.evals.runner import CaseClient, ClientFor, observed_client, run_eval, utc_now
from ai_desk.replay import RecordingTransport
from ai_desk.triage.agent import reservation_usd
from ai_desk.triage.directory import FixtureDirectory

# Replayed and synthetic runs have no settings to read: they use the service's default.
DEFAULT_MODEL: str = Settings.model_fields["anthropic_model"].default


def _run(
    cases: list[EvalCase],
    kind: RunKind,
    client_for: ClientFor,
    model: str = DEFAULT_MODEL,
    reps: int = 1,
    max_cost_usd: Decimal | None = None,
    now: Callable[[], datetime] | None = None,
) -> EvalRun:
    return asyncio.run(
        run_eval(
            cases,
            kind=kind,
            client_for=client_for,
            model=model,
            directory=FixtureDirectory(),
            reps=reps,
            max_cost_usd=max_cost_usd,
            now=now or utc_now,
        )
    )


def _offline_run(
    cases: list[EvalCase], kind: RunKind, now: Callable[[], datetime] | None = None
) -> EvalRun:
    if kind == "oracle":
        client_for = oracle_client_for(DEFAULT_MODEL)
    elif kind == "null":
        client_for = null_client_for(cases, DEFAULT_MODEL)
    elif kind == "wrong":
        client_for = wrong_client_for(DEFAULT_MODEL)
    else:
        client_for = recorded_client_for(evals_dir() / "recordings")
    return _run(cases, kind, client_for, now=now)


def _summary(metrics: Metrics) -> str:
    def shown(value: float | None) -> str:
        return "  n/a" if value is None else f"{value:.3f}"

    lines = [f"  {'field':<18}{'accuracy':<10}{'n':<5}majority"]
    for name in (*FIELDS, "all_correct"):
        got = metrics.all_correct if name == "all_correct" else metrics.accuracy[name]
        baseline = metrics.majority_baseline.get(name)
        lines.append(f"  {name:<18}{shown(got.value):<10}{got.n:<5}{shown(baseline)}")
    lines.append(
        f"  refused {shown(metrics.refused_rate)}, invalid {shown(metrics.invalid_rate)}, "
        f"truncated {shown(metrics.truncated_rate)}, errors {metrics.error_count}"
    )
    mean = "n/a" if metrics.cost_mean_usd is None else f"{metrics.cost_mean_usd:f}"
    lines.append(f"  cost USD {metrics.cost_total_usd:f}, per case USD {mean}")
    if metrics.latency_p50_ms is not None:
        lines.append(
            f"  latency p50 {metrics.latency_p50_ms:.0f} ms, p95 {metrics.latency_p95_ms:.0f} ms"
        )
    return "\n".join(lines)


def _print_errors(run: EvalRun) -> None:
    for error in run.errors:
        print(f"  {error.case_id}: {error.code} ({error.detail})")


def _known_scores(cases: list[EvalCase]) -> dict[RunKind, dict[str, float | None]]:
    """What each synthetic system has to score, without asking the grader."""
    names = (*FIELDS, "all_correct")
    answer = majority_labels(cases)
    matching = sum(
        c.expected.category == answer.category
        and c.expected.urgency == answer.urgency
        and c.expected.needs_human == answer.needs_human
        and answer.suggested_action in c.expected.suggested_action
        for c in cases
    )
    return {
        "oracle": dict.fromkeys(names, 1.0),
        "null": majority_baseline(cases) | {"all_correct": round(matching / len(cases), 6)},
        "wrong": dict.fromkeys(names, 0.0),
    }


def _self_check(cases: list[EvalCase]) -> list[str]:
    failures: list[str] = []
    for kind, scores in _known_scores(cases).items():
        metrics = _offline_run(cases, kind).metrics
        for name, expected in scores.items():
            got = metrics.all_correct if name == "all_correct" else metrics.accuracy[name]
            if got.value != expected or got.n != len(cases):
                failures.append(
                    f"{kind} {name}: {got.value} over {got.n} cases, expected {expected}"
                )
    return failures


def _check() -> int:
    """The gate of CI. Never touches the network."""
    cases = load_dataset(dataset_path())
    failures = _self_check(cases)
    if failures:
        print("Self-check failed:", *failures, sep="\n  ")
        return 1
    print(
        f"Self-check passed on {len(cases)} cases: oracle scores 1.0, null scores the "
        "majority-class baseline and the deliberately wrong answerer scores 0."
    )

    baseline = load_baseline(evals_dir() / "baseline.json")
    if baseline.kind == "none":
        print("No live baseline exists: self-check only, no accuracy or cost is compared.")
    directory = evals_dir() / "recordings"
    if not has_recordings(directory):
        if baseline.kind == "live":
            print("FAIL: there is a live baseline but no recordings to hold against it.")
            return 1
        return 0

    problems = audit(directory)
    if problems:
        print("FAIL: the recordings cannot be used:", *problems, sep="\n  ")
        return 1
    replay = _offline_run(cases, "replay")
    print("Replay of the recordings:", _summary(replay.metrics), sep="\n")
    _print_errors(replay)
    regressions = check(replay.metrics, baseline)
    for regression in regressions:
        print(f"REGRESSION {regression.metric}: {regression.message}")
    if baseline.kind == "none":
        print(
            "FAIL: there are recordings and evals/baseline.json is of kind none: a baseline "
            "must be committed with the recordings."
        )
        return 1
    if regressions:
        return 1
    print("No regression.")
    return 0


def _write_offline(kind: RunKind, out: Path) -> int:
    if kind == "replay" and not has_recordings(evals_dir() / "recordings"):
        print("There are no recordings to replay: make a live run with --record.", file=sys.stderr)
        return 2
    run = _offline_run(load_dataset(dataset_path()), kind)
    write_run(run, out)
    print(_summary(run.metrics))
    _print_errors(run)
    return 0 if run.complete else 1


def _write_selfcheck(on: date, out: Path) -> int:
    cases = load_dataset(dataset_path())
    # Stamped from the date, so that the same inputs give the same bytes.
    midnight = datetime.combine(on, time(), UTC)
    kinds = RUN_KINDS["selfcheck"]
    runs = [_offline_run(cases, kind, lambda: midnight) for kind in kinds]
    if not all(run.complete for run in runs):
        for run in runs:
            _print_errors(run)
        return 1
    path = out / f"{on}-selfcheck.json"
    markdown = write_report(build_report("selfcheck", runs), path)
    print(f"Wrote {path} and {markdown}.")
    return 0


async def _live_run(
    cases: list[EvalCase],
    settings: Settings,
    transport: httpx2.AsyncBaseTransport,
    *,
    reps: int,
    max_cost_usd: Decimal,
) -> tuple[EvalRun, dict[str, RecordingTransport]]:
    """The run, and for each case the responses of its first rep."""
    recorders: dict[str, RecordingTransport] = {}

    def build(watched: httpx2.AsyncBaseTransport) -> AsyncAnthropic:
        client = create_client(settings, http_client=httpx2.AsyncClient(transport=watched))
        assert client is not None  # noqa: S101 - the key was checked before anything else
        return client

    def client_for(case: EvalCase, rep: int) -> AbstractAsyncContextManager[CaseClient]:
        if rep > 1:
            return observed_client(transport, build)
        recorders[case.id] = RecordingTransport(transport)
        return observed_client(recorders[case.id], build)

    try:
        run = await run_eval(
            cases,
            kind="live",
            client_for=client_for,
            model=settings.anthropic_model,
            directory=FixtureDirectory(),
            reps=reps,
            max_cost_usd=max_cost_usd,
            now=utc_now,
        )
    finally:
        await transport.aclose()
    return run, recorders


def _record(cases: list[EvalCase], run: EvalRun, recorders: dict[str, RecordingTransport]) -> None:
    """All of the cases or none: a partial pass would sit beside files of an older one."""
    if not run.complete:
        print("Nothing recorded: the run is incomplete.")
        return
    directory = evals_dir() / "recordings"
    run_id = uuid4().hex
    for case in cases:
        save_recording(directory, case, recorders[case.id].interactions, run_id=run_id)
    for name in remove_other_recordings(directory, cases):
        print(f"Removed {name}: no such case.")
    print(f"Recorded {len(cases)} cases.")


def _live(args: argparse.Namespace, live_transport: httpx2.AsyncBaseTransport | None) -> int:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY is not set: a live run needs it.", file=sys.stderr)
        return 2
    # Settings wants a database URL, which nothing here connects to.
    settings = Settings(database_url=os.environ.get("DATABASE_URL", ""))
    model = settings.anthropic_model
    cases = load_dataset(dataset_path())
    worst = len(cases) * args.reps * reservation_usd(model)
    print(
        f"{len(cases)} cases x {args.reps} reps on {model}: at worst USD {worst}. "
        f"No new case is started once USD {args.max_cost_usd} is spent."
    )
    if not args.yes:
        print("Nothing was sent. Add --yes to start.")
        return 2
    # Found out now rather than after the money is spent.
    args.out.parent.mkdir(parents=True, exist_ok=True)

    run, recorders = asyncio.run(
        _live_run(
            cases,
            settings,
            live_transport or httpx2.AsyncHTTPTransport(),
            reps=args.reps,
            max_cost_usd=args.max_cost_usd,
        )
    )
    write_report(build_report("live", [run]), args.out)
    print(_summary(run.metrics))
    _print_errors(run)

    # The recordings replay the first rep, so the baseline is made of that rep alone.
    first = [row for row in run.rows if row.rep == 1]
    if args.record:
        _record(cases, run, recorders)
    if not run.complete:
        print(f"The run is incomplete ({run.incomplete_reason}): do not use it as a baseline.")
        return 1
    baseline = baseline_from(compute_metrics(first, [], cases, complete=True), model)
    print(
        "To gate on this run, commit its recordings (--record) and put this in evals/baseline.json:"
    )
    print(baseline.model_dump_json(indent=2))
    return 0


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _positive_usd(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("not an amount") from None
    if not (value.is_finite() and value > 0):
        raise argparse.ArgumentTypeError("must be more than 0")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m ai_desk.evals")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="the CI gate: no network, no key")
    run = commands.add_parser("run", help="write a run without calling the API")
    run.add_argument("--kind", choices=("oracle", "null", "wrong", "replay"), required=True)
    run.add_argument("--out", type=Path, required=True)
    report = commands.add_parser("report", help="write a report to publish, without the API")
    report.add_argument("--kind", choices=("selfcheck",), required=True)
    report.add_argument("--date", type=date.fromisoformat, required=True)
    report.add_argument("--out", type=Path, required=True, help="directory of the reports")
    live = commands.add_parser("live", help="call the API: costs money")
    live.add_argument("--reps", type=_positive_int, default=1)
    live.add_argument("--max-cost-usd", type=_positive_usd, required=True)
    live.add_argument("--out", type=Path, required=True)
    live.add_argument("--record", action="store_true", help="store the first rep's responses")
    live.add_argument("--yes", action="store_true", help="start spending")
    return parser


def main(
    argv: list[str] | None = None, *, live_transport: httpx2.AsyncBaseTransport | None = None
) -> int:
    """`live_transport` replaces the network for a live run, so that it can be tested."""
    args = _parser().parse_args(argv)
    match args.command:
        case "check":
            return _check()
        case "run":
            return _write_offline(args.kind, args.out)
        case "report":
            return _write_selfcheck(args.date, args.out)
        case _:
            return _live(args, live_transport)
