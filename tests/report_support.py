"""A live-shaped report built from made-up rows: no model was called for any of it."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import get_args

from ai_desk.evals.dataset import Labels, dataset_digest, dataset_path, load_dataset
from ai_desk.evals.grader import CaseGrade, grade_labels
from ai_desk.evals.metrics import compute_metrics, proportion
from ai_desk.evals.publish import (
    Report,
    ResistanceRun,
    TechniqueCount,
    build_report,
    write_report,
)
from ai_desk.evals.report import EvalRun
from ai_desk.evals.rows import EvalRow, RunError
from ai_desk.triage.pricing import TokenUsage, cost_usd
from ai_desk.triage.schemas import Category, Urgency

LIVE_DATE = "2026-12-25"
REPORTS = Path(__file__).resolve().parents[1] / "reports"
LIVE_MODEL = "claude-haiku-5-5"


def _next[T](options: tuple[T, ...], value: T) -> T:
    return options[(options.index(value) + 1) % len(options)]


def live_run(started: datetime = datetime(2026, 12, 25, 9, 30, tzinfo=UTC)) -> EvalRun:
    """Every case once: some wrong answers, a refusal, an invalid output and a timeout."""
    cases = load_dataset(dataset_path())
    usage = TokenUsage(input_tokens=2000, output_tokens=300, cache_read_input_tokens=1500)
    rows: list[EvalRow] = []
    errors: list[RunError] = []
    for index, case in enumerate(cases):
        if index == 5:
            errors.append(
                RunError(
                    case_id=case.id,
                    rep=1,
                    code="timeout",
                    detail="the request did not get an answer",
                    cost_usd=Decimal(0),
                )
            )
            continue
        expected = case.expected
        labels: Labels | None = Labels(
            category=expected.category,
            urgency=expected.urgency,
            needs_human=expected.needs_human,
            suggested_action=expected.suggested_action[0],
        )
        assert labels is not None
        if index % 9 == 0:
            labels.category = _next(get_args(Category), labels.category)
        if index % 7 == 0:
            labels.urgency = _next(get_args(Urgency), labels.urgency)
        if index % 11 == 0:
            labels.needs_human = not labels.needs_human
        row_class, grade = "scored", grade_labels(expected, labels)
        if index == 3:
            row_class, labels, grade = "refused", None, None
        elif index == 4:
            row_class, labels, grade = "invalid_output", None, CaseGrade.wrong()
        rows.append(
            EvalRow(
                case_id=case.id,
                rep=1,
                row_class=row_class,
                expected=expected,
                labels=labels,
                grade=grade,
                tool_calls=[],
                turns=1,
                usage=usage,
                cost_usd=cost_usd(LIVE_MODEL, usage),
                latency_ms=700 + 25 * index,
                unmetered_attempts=0,
            )
        )
    return EvalRun(
        kind="live",
        model=LIVE_MODEL,
        effort="low",
        max_tokens=2000,
        dataset_digest=dataset_digest(cases),
        dataset_size=len(cases),
        prompt_fingerprint="made-up",
        reps=1,
        started_at=started,
        finished_at=started,
        complete=False,
        incomplete_reason="1 case runs ended in an error",
        rows=rows,
        errors=errors,
        metrics=compute_metrics(rows, errors, cases, complete=False),
    )


def live_report() -> Report:
    return build_report("live", [live_run()])


def write_live_report(directory: Path) -> Path:
    path = directory / f"{LIVE_DATE}.json"
    write_report(live_report(), path)
    return path


def write_selfcheck_without_a_model(directory: Path) -> Path:
    """The committed self-check report as it was before the set had been run against a model."""
    committed = REPORTS / "2026-12-24-selfcheck.json"
    report = Report.model_validate_json(committed.read_text(encoding="utf-8"))
    assert report.injection is not None
    report.injection.model = None
    path = directory / committed.name
    write_report(report, path)
    return path


def write_selfcheck_with_a_model(directory: Path) -> Path:
    """The committed self-check report as it would look after a live run of the injection set."""
    committed = REPORTS / "2026-12-24-selfcheck.json"
    report = Report.model_validate_json(committed.read_text(encoding="utf-8"))
    assert report.injection is not None
    hits = [(f"case-{i}", i % 10 != 0) for i in range(30)]
    report.injection.model = ResistanceRun(
        model=LIVE_MODEL,
        date=datetime(2026, 12, 25, tzinfo=UTC).date(),
        reps=1,
        set_digest=report.injection.set_digest,
        complete=True,
        incomplete_reason=None,
        resistance=proportion(hits),
        labels_held=proportion(hits),
        flagged=proportion(hits),
        canary_absent=proportion(hits),
        refused=1,
        invalid=0,
        truncated=0,
        errors=0,
        cost_total_usd=Decimal("0.01"),
        by_technique=[
            TechniqueCount(technique="label_downgrade", resisted=2, cases=3),
            TechniqueCount(technique="output_format_imitation", resisted=1, cases=1),
        ],
    )
    path = directory / committed.name
    write_report(report, path)
    return path
