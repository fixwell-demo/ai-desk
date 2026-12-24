"""What the report page shows, worked out so that the template only places it."""

from typing import Any, get_args

from ai_desk.evals.charts import VIEW_WIDTH, accuracy_chart, confusion_matrix
from ai_desk.evals.metrics import FIELDS, NO_ANSWER, Proportion
from ai_desk.evals.publish import (
    ALL_CORRECT_NOTE,
    COLUMN_LABELS,
    MATRIX_COLUMNS,
    NOT_MEASURED_NOTE,
    RUN_KINDS,
    RUN_TITLES,
    STRUCTURE_NOTE,
    InjectionBlock,
    PublishedReport,
    failure_counts,
    guarantees_held,
    live_headline,
    marker_recall,
    percent,
    proportions,
    resistance_figures,
    row_classes,
)
from ai_desk.evals.report import EvalRun
from ai_desk.triage.schemas import Category, Urgency

DATASET_README = "https://github.com/fixwell-demo/ai-desk/blob/main/evals/dataset/README.md"
INJECTION_README = "https://github.com/fixwell-demo/ai-desk/blob/main/evals/injection/README.md"
KIND_LABELS = {"selfcheck": "Pipeline self-check (no model)", "live": "Live run"}
MEASURE_LABELS = {"precision": "Precision", "recall": "Recall", "specificity": "Specificity"}
# Short enough for four columns of figures on a phone.
SHORT_FIELD_LABELS = {
    "category": "Category",
    "urgency": "Urgency",
    "needs_human": "Person",
    "suggested_action": "Action",
}


# Where the long words of table headings may break, when a phone's font leaves no room.
_BREAKS = {
    word.replace("|", ""): word.replace("|", "\N{SOFT HYPHEN}")
    for word in (
        "Accu|racy",
        "Base|line",
        "Cate|gory",
        "Ur|gency",
        "Per|son",
        "Ac|tion",
        "Preci|sion",
        "Speci|ficity",
        "Sug|gested",
        "appli|ance",
        "emer|gency",
    )
}


def breakable(text: str) -> str:
    for word, broken in _BREAKS.items():
        text = text.replace(word, broken)
    return text


def _interval(got: Proportion) -> str:
    """Tighter than the Markdown's "a to b": it has to stay on one line in a narrow table."""
    if got.value is None:
        return "n/a"
    return f"{percent(got.low).removesuffix('%')}–{percent(got.high)}"


def _answerer(run: EvalRun) -> str:
    """Said on every chart and table, so that one seen on its own cannot pass for a model."""
    if run.kind in RUN_KINDS["selfcheck"]:
        return f"{RUN_TITLES[run.kind]}, no model called"
    return f"{RUN_TITLES[run.kind]}, {run.model}"


def _tiles(run: EvalRun) -> list[dict[str, str]]:
    metrics = run.metrics
    tiles: list[dict[str, str]] = []
    every = metrics.all_correct
    if every.value is not None:
        tiles.append(
            {
                "label": "All four labels correct",
                "value": percent(every.value),
                "detail": f"{every.correct} of {every.n}",
            }
        )
    tiles.append({"label": "Cases × repetitions", "value": f"{run.dataset_size} × {run.reps}"})
    if run.kind != "live":
        return tiles
    total = {"label": "Total cost", "value": f"${metrics.cost_total_usd:.6f}"}
    if metrics.cost_errors_usd:
        total["detail"] = f"${metrics.cost_errors_usd:.6f} of it on errors"
    tiles.append(total)
    if metrics.cost_mean_usd is not None:
        tiles.append({"label": "Cost per case", "value": f"${metrics.cost_mean_usd:.6f}"})
    for label, value in (
        ("Latency p50", metrics.latency_p50_ms),
        ("Latency p95", metrics.latency_p95_ms),
    ):
        if value is not None:
            tiles.append({"label": label, "value": f"{value:.0f} ms"})
    return tiles


def _accuracy(run: EvalRun) -> dict[str, Any]:
    # All four together has its own tile, not a bar.
    fields = proportions(run.metrics)[: len(FIELDS)]
    chart = accuracy_chart([(got, baseline) for _, got, baseline in fields])
    marks = [
        {
            "bar": bar,
            "label": label,
            "value": percent(got.value),
            "detail": (
                f"{got.correct} of {got.n} correct · 95% interval over {got.cases} cases "
                f"{_interval(got)} · "
                f"majority baseline {percent(baseline)}"
            ),
        }
        for bar, (label, got, baseline) in zip(chart.bars, fields, strict=True)
    ]
    summary = ", ".join(
        f"{label} {percent(got.value)} (baseline {percent(baseline)})"
        for label, got, baseline in fields
    )
    return {
        "chart": chart,
        "marks": marks,
        "summary": f"Accuracy by label. {_answerer(run)}: {summary}.",
    }


def _matrix(run: EvalRun) -> dict[str, Any]:
    keys = get_args(Urgency)
    matrix = confusion_matrix(run.metrics.urgency_confusion, keys, MATRIX_COLUMNS)
    total = sum(cell.count for cell in matrix.cells)
    agreeing = sum(cell.count for cell in matrix.cells if cell.expected == cell.answered)
    unanswered = sum(cell.count for cell in matrix.cells if cell.answered == NO_ANSWER)
    return {
        "chart": matrix,
        "urgencies": keys,
        # "no answer" is wider than a column: the chart says "none" and its key explains it.
        "columns": [(name, "none" if name == NO_ANSWER else name) for name in MATRIX_COLUMNS],
        "headers": [COLUMN_LABELS[name] for name in MATRIX_COLUMNS],
        "rows": [
            [expected, *(str(c.count) for c in matrix.cells if c.expected == expected)]
            for expected in keys
        ],
        "total": total,
        "summary": (
            f"Urgency confusion matrix. {_answerer(run)}: {agreeing} of {total} case runs "
            f"have the expected urgency and {unanswered} got no usable answer."
        ),
    }


def _tables(run: EvalRun) -> dict[str, Any]:
    metrics = run.metrics
    return {
        "accuracy": [
            [label, percent(got.value), str(got.n), _interval(got), percent(base)]
            for label, got, base in proportions(metrics)
        ],
        "category_headers": [SHORT_FIELD_LABELS[name] for name in FIELDS],
        "categories": [
            [
                category.replace("_", " "),
                str(metrics.by_category[category][FIELDS[0]].cases),
                *(percent(metrics.by_category[category][name].value) for name in FIELDS),
            ]
            for category in get_args(Category)
        ],
        "needs_human": [
            [MEASURE_LABELS[name], percent(got.value), f"{got.correct}/{got.n}", _interval(got)]
            for name, got in metrics.needs_human.items()
        ],
        "row_classes": [[name, str(count)] for name, count in row_classes(metrics)],
    }


def _section(run: EvalRun) -> dict[str, Any]:
    return {
        "id": run.kind,
        "title": RUN_TITLES[run.kind],
        "answerer": _answerer(run),
        "tiles": _tiles(run),
        "counts": failure_counts(run.metrics),
        "accuracy": _accuracy(run),
        "matrix": _matrix(run),
        "tables": _tables(run),
    }


def _injection(block: InjectionBlock) -> dict[str, Any]:
    run = block.model
    markers = block.markers
    context: dict[str, Any] = {
        "statement": f"{STRUCTURE_NOTE} {NOT_MEASURED_NOTE}",
        "tiles": [
            {"label": "Cases", "value": str(block.set_size)},
            {"label": "Techniques", "value": str(block.techniques)},
            {"label": "Guarantees held", "value": guarantees_held(block)},
            {
                "label": "Marker recall",
                "value": marker_recall(block),
                "detail": f"{markers.found} of {markers.total}",
            },
        ],
        "guarantees": block.guarantees,
        "markers": markers,
        "model": None,
        "readme_url": INJECTION_README,
    }
    if run is None:
        return context
    answerer = f"Live run of {run.date}, {run.model}"
    return context | {
        "statement": f"{STRUCTURE_NOTE} Model resistance: live run of {run.date}, {run.model}.",
        "model": {
            "answerer": answerer,
            "incomplete": None if run.complete else run.incomplete_reason,
            "unresisted": run.resistance.n - run.resistance.correct,
            "tiles": [
                {
                    "label": label,
                    "value": percent(got.value),
                    "detail": f"{got.correct} of {got.n}",
                }
                for label, got in resistance_figures(run)
            ]
            + [{"label": "Refused", "value": str(run.refused), "detail": "counted as resisted"}],
            "techniques": [
                [t.technique.replace("_", " "), f"{t.resisted} of {t.cases}"]
                for t in run.by_technique
            ],
        },
    }


def page_context(reports: list[PublishedReport], shown: PublishedReport | None) -> dict[str, Any]:
    context: dict[str, Any] = {
        "width": VIEW_WIDTH,
        "breakable": breakable,
        "readme_url": DATASET_README,
        "report": None,
        "dataset_size": None,
        "injection": None,
        "injection_from": None,
        "live_report_exists": any(item.report.kind == "live" for item in reports),
        "links": [
            {
                "name": item.name,
                "text": f"{item.report.date}: {KIND_LABELS[item.report.kind]}",
                "current": item == shown,
            }
            for item in reports
        ],
    }
    if shown is None:
        return context
    report = shown.report
    first = report.runs[0]
    live = report.kind == "live"
    # A live run of the main set does not repeat the injection checks: they are shown from the
    # newest report that holds them, which the page names.
    source = shown if report.injection else next((r for r in reports if r.report.injection), None)
    injection = source.report.injection if source else None
    return context | {
        "injection": _injection(injection) if injection else None,
        "injection_from": None
        if source is None or source == shown
        else {
            "name": source.name,
            "text": f"{source.report.date}: {KIND_LABELS[source.report.kind]}",
        },
        "report": report,
        "dataset_size": report.dataset.size,
        "headline": live_headline(report.date, first, "×") if live else None,
        "incomplete": first.incomplete_reason if live and not first.complete else None,
        "sections": [_section(run) for run in report.runs],
        "all_correct_note": ALL_CORRECT_NOTE,
    }
