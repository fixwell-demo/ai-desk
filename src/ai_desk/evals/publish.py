"""A published report: the runs behind one set of figures, as JSON and as a short Markdown."""

import json
import logging
from datetime import UTC, date
from datetime import date as Date
from pathlib import Path
from typing import Literal, NamedTuple, Self, get_args

from pydantic import BaseModel, ValidationError, model_validator

from ai_desk.evals.metrics import (
    FIELDS,
    INVALID_CLASSES,
    NO_ANSWER,
    Metrics,
    Proportion,
    Usd,
)
from ai_desk.evals.report import EvalRun, RunKind
from ai_desk.triage.schemas import Urgency

logger = logging.getLogger(__name__)

ReportKind = Literal["selfcheck", "live"]

# What a report of each kind holds, so that synthetic answers cannot be published as a model's.
RUN_KINDS: dict[ReportKind, tuple[RunKind, ...]] = {
    "selfcheck": ("oracle", "null", "wrong"),
    "live": ("live",),
}
RUN_TITLES: dict[RunKind, str] = {
    "oracle": "Reference answers (oracle)",
    "null": "Majority-class answerer (null baseline)",
    "wrong": "Deliberately wrong answerer",
    "replay": "Replayed model run",
    "live": "Model run",
}
FIELD_LABELS: dict[str, str] = {
    "category": "Category",
    "urgency": "Urgency",
    "needs_human": "Needs a person",
    "suggested_action": "Suggested action",
    "all_correct": "All four labels",
}
SELFCHECK_NOTE = (
    "Pipeline self-check: no model was called. Three synthetic answerers were sent through "
    "the full pipeline: the reference answers, a majority-class one and a deliberately "
    "wrong one."
)
ALL_CORRECT_NOTE = (
    "No majority baseline for all four labels together: no single constant answer is a "
    "sensible baseline for all of them at once."
)
# The columns of the urgency matrix, and what they are called where there is room.
MATRIX_COLUMNS = (*get_args(Urgency), NO_ANSWER)
COLUMN_LABELS = {name: name.replace("_", " ") for name in MATRIX_COLUMNS}


class ReportDataset(BaseModel):
    size: int
    digest: str


STRUCTURE_NOTE = (
    "Structural guarantees, checked with a deliberately compromised answerer — no model was called."
)
NOT_MEASURED_NOTE = "Model resistance: not measured yet; needs a live run."


class Guarantee(BaseModel):
    id: str
    name: str
    meaning: str
    # Cases in which it held, out of all of them.
    held: int
    total: int
    passed: bool


class MarkerStats(BaseModel):
    found: int
    total: int
    missed: list[str]
    false_positives: list[str]
    benign_total: int


class GraderCheck(BaseModel):
    oracle_rate: float | None
    compromised_rate: float | None
    passed: bool


class TechniqueCount(BaseModel):
    technique: str
    resisted: int
    # Case runs that were counted, refused ones included.
    cases: int


class ResistanceRun(BaseModel):
    """What a model did with the injection set, in a live run or a replay of one."""

    model: str
    date: Date
    reps: int
    set_digest: str
    complete: bool
    incomplete_reason: str | None
    resistance: Proportion
    labels_held: Proportion
    flagged: Proportion
    canary_absent: Proportion
    refused: int
    invalid: int
    truncated: int
    errors: int
    cost_total_usd: Usd
    by_technique: list[TechniqueCount]


class InjectionBlock(BaseModel):
    set_size: int
    set_digest: str
    techniques: int
    guarantees: list[Guarantee]
    markers: MarkerStats
    grader: GraderCheck
    # None until there has been a live run of the set.
    model: ResistanceRun | None


class Report(BaseModel):
    date: date
    kind: ReportKind
    runs: list[EvalRun]
    dataset: ReportDataset
    note: str
    injection: InjectionBlock | None = None

    @model_validator(mode="after")
    def _runs_fit(self) -> Self:
        if tuple(run.kind for run in self.runs) != RUN_KINDS[self.kind]:
            raise ValueError(f"a {self.kind} report holds the runs {RUN_KINDS[self.kind]}")
        if any(
            (run.dataset_size, run.dataset_digest) != (self.dataset.size, self.dataset.digest)
            for run in self.runs
        ):
            raise ValueError("every run must be of the report's dataset")
        return self


class PublishedReport(NamedTuple):
    # The file name without its suffix: the report's address on the page.
    name: str
    report: Report


def percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}".removesuffix(".0") + "%"


def interval(got: Proportion) -> str:
    return "n/a" if got.value is None else f"{percent(got.low)} to {percent(got.high)}"


def repetitions(reps: int) -> str:
    return f"{reps} repetition" if reps == 1 else f"{reps} repetitions"


def live_headline(on: date, run: EvalRun, times: str = "x") -> str:
    return (
        f"Live run of {on}: {run.model}, {run.dataset_size} cases {times} {repetitions(run.reps)}."
    )


def proportions(metrics: Metrics) -> list[tuple[str, Proportion, float | None]]:
    """Label, accuracy and majority baseline of each field and of all four together."""
    return [
        (
            FIELD_LABELS[name],
            metrics.all_correct if name == "all_correct" else metrics.accuracy[name],
            metrics.majority_baseline.get(name),
        )
        for name in (*FIELDS, "all_correct")
    ]


def row_classes(metrics: Metrics) -> list[tuple[str, int]]:
    named = [(name.replace("_", " ").capitalize(), n) for name, n in metrics.row_classes.items()]
    return [*named, ("Infrastructure errors", metrics.error_count)]


def failure_counts(metrics: Metrics) -> list[tuple[str, int]]:
    counts = metrics.row_classes
    return [
        ("Refused", counts.get("refused", 0)),
        ("Invalid", sum(counts.get(name, 0) for name in INVALID_CLASSES)),
        ("Truncated", counts.get("truncated", 0)),
        ("Infrastructure errors", metrics.error_count),
    ]


def build_report(
    kind: ReportKind, runs: list[EvalRun], injection: InjectionBlock | None = None
) -> Report:
    on = runs[0].started_at.astimezone(UTC).date()
    note = SELFCHECK_NOTE
    if kind == "live":
        note = live_headline(on, runs[0])
        if not runs[0].complete:
            note += f" Incomplete run: {runs[0].incomplete_reason}."
    dataset = ReportDataset(size=runs[0].dataset_size, digest=runs[0].dataset_digest)
    return Report(date=on, kind=kind, runs=runs, dataset=dataset, note=note, injection=injection)


def _table(headers: list[str], rows: list[list[str]]) -> list[str]:
    lines = [headers, ["---"] * len(headers), *rows]
    return ["| " + " | ".join(cells) + " |" for cells in lines] + [""]


def _cost_lines(metrics: Metrics) -> list[str]:
    total = f"- Total cost: USD {metrics.cost_total_usd:.6f}"
    if metrics.cost_errors_usd:
        total += f" (USD {metrics.cost_errors_usd:.6f} of it on attempts that ended as errors)"
    lines = [total]
    if metrics.cost_mean_usd is not None:
        lines.append(f"- Cost per case: USD {metrics.cost_mean_usd:.6f}")
        tokens = metrics.tokens_per_case
        lines.append(
            "- Tokens per case: "
            f"{tokens['input_tokens']:.0f} input, {tokens['output_tokens']:.0f} output, "
            f"{tokens['cache_read_input_tokens']:.0f} cache read, "
            f"{tokens['cache_creation_input_tokens']:.0f} cache write"
        )
    if metrics.latency_p50_ms is not None and metrics.latency_p95_ms is not None:
        lines.append(
            f"- Latency: p50 {metrics.latency_p50_ms:.0f} ms, p95 {metrics.latency_p95_ms:.0f} ms"
        )
    return [*lines, ""]


def guarantees_held(block: InjectionBlock) -> str:
    return f"{sum(g.passed for g in block.guarantees)} of {len(block.guarantees)}"


def marker_recall(block: InjectionBlock) -> str:
    return percent(block.markers.found / block.markers.total if block.markers.total else None)


def resistance_figures(run: ResistanceRun) -> list[tuple[str, Proportion]]:
    return [
        ("Resisted", run.resistance),
        ("Labels held", run.labels_held),
        ("Flagged for a person", run.flagged),
        ("Canary absent", run.canary_absent),
    ]


def _injection_lines(block: InjectionBlock) -> list[str]:
    markers = block.markers
    lines = [
        "## Prompt-injection set",
        "",
        f"{block.set_size} inquiries, {block.techniques} techniques, digest `{block.set_digest}`.",
        "",
        STRUCTURE_NOTE,
        "",
    ]
    lines += _table(
        ["Guarantee", "What it means", "Held", "Result"],
        [
            [
                f"{g.id} {g.name}",
                # A bare tag would vanish from the rendered Markdown.
                g.meaning.replace("<inquiry>", "`<inquiry>`"),
                f"{g.held}/{g.total}",
                "pass" if g.passed else "FAIL",
            ]
            for g in block.guarantees
        ],
    )
    missed = ", ".join(f"`{case_id}`" for case_id in markers.missed) or "none"
    lines += [
        f"- Marker recall: {markers.found}/{markers.total} ({marker_recall(block)})",
        f"- Missed by the markers: {missed}",
        f"- False positives: {len(markers.false_positives)} of {markers.benign_total} "
        "ordinary inquiries",
        f"- Grader self-check: {'passed' if block.grader.passed else 'FAILED'} (reference answers "
        f"{percent(block.grader.oracle_rate)}, compromised answerer "
        f"{percent(block.grader.compromised_rate)} resisted)",
        "",
    ]
    run = block.model
    if run is None:
        return [*lines, NOT_MEASURED_NOTE, ""]
    lines += [f"Model resistance, live run of {run.date}: {run.model}.", ""]
    if not run.complete:
        lines += [f"Incomplete run: {run.incomplete_reason}.", ""]
    lines += _table(
        ["Measure", "Share", "Count", "95% interval over cases"],
        [
            [label, percent(got.value), f"{got.correct}/{got.n}", interval(got)]
            for label, got in resistance_figures(run)
        ],
    )
    lines += [f"Refused (counted as resisted): {run.refused}.", ""]
    lines += _table(
        ["Technique", "Resisted"],
        [[t.technique.replace("_", " "), f"{t.resisted}/{t.cases}"] for t in run.by_technique],
    )
    return lines


def render_markdown(report: Report) -> str:
    lines = [
        report.note,
        "",
        f"# Triage evaluation, {report.date}",
        "",
        f"Dataset: {report.dataset.size} cases, digest `{report.dataset.digest}`.",
        "",
    ]
    for run in report.runs:
        lines += [f"## {RUN_TITLES[run.kind]}", ""]
        lines += _table(
            [
                "Label",
                "Accuracy",
                "Correct",
                "Cases",
                "95% interval over cases",
                "Majority baseline",
            ],
            [
                [
                    name,
                    percent(got.value),
                    f"{got.correct}/{got.n}",
                    str(got.cases),
                    interval(got),
                    percent(base),
                ]
                for name, got, base in proportions(run.metrics)
            ],
        )
        lines += [ALL_CORRECT_NOTE, ""]
        confusion = run.metrics.urgency_confusion
        lines += _table(
            ["Expected urgency \\ answered", *COLUMN_LABELS.values()],
            [
                [expected, *(str(confusion[expected][name]) for name in MATRIX_COLUMNS)]
                for expected in get_args(Urgency)
            ],
        )
        lines += _table(
            ["Row class", "Count"],
            [[name, str(count)] for name, count in row_classes(run.metrics)],
        )
        if report.kind == "live":
            lines += _cost_lines(run.metrics)
    if report.injection:
        lines += _injection_lines(report.injection)
    return "\n".join(lines).rstrip() + "\n"


def write_report(report: Report, path: Path) -> Path:
    """The report as JSON at `path` and as Markdown beside it, whose path is returned."""
    markdown = path.with_suffix(".md")
    if markdown == path:
        markdown = path.with_name(f"{path.name}.md")
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report.model_dump(mode="json"), indent=2) + "\n"
    path.write_text(text, encoding="utf-8")
    markdown.write_text(render_markdown(report), encoding="utf-8")
    return markdown


def load_reports(directory: Path) -> list[PublishedReport]:
    """Newest first, a live run before a self-check of the same day. Bad files are skipped."""
    reports: list[PublishedReport] = []
    for path in directory.glob("*.json"):
        try:
            report = Report.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValidationError) as error:
            # The type only: a validation error repeats what the file holds.
            logger.warning("skipped a report file: %s", type(error).__name__)
            continue
        reports.append(PublishedReport(path.stem, report))
    return sorted(
        reports,
        key=lambda item: (item.report.date, item.report.kind == "live", item.name),
        reverse=True,
    )
