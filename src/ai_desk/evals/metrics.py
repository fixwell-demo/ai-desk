"""Figures of a run, computed from its rows."""

import math
from collections import Counter
from collections.abc import Iterable
from decimal import Decimal
from typing import Annotated, get_args

from pydantic import BaseModel, PlainSerializer

from ai_desk.evals.dataset import EvalCase, Labels
from ai_desk.evals.grader import grade_labels
from ai_desk.evals.rows import EvalRow, RowClass, RunError
from ai_desk.triage.pricing import TokenUsage
from ai_desk.triage.schemas import Action, Category, Urgency

FIELDS = ("category", "urgency", "needs_human", "suggested_action")
# Rows in which the model gave no usable answer: wrong on every field.
INVALID_CLASSES: tuple[RowClass, ...] = ("invalid_output", "too_many_turns", "schema_failed")
WILSON_Z = 1.96  # 95%


# Never in exponent notation: the run file is read by people.
Usd = Annotated[Decimal, PlainSerializer(lambda value: format(value, "f"), str, when_used="json")]


class Proportion(BaseModel):
    """`correct` out of `n`, with its Wilson 95% interval."""

    correct: int
    n: int
    value: float | None
    low: float | None
    high: float | None


class Metrics(BaseModel):
    accuracy: dict[str, Proportion]
    all_correct: Proportion
    majority_baseline: dict[str, float]
    by_category: dict[str, dict[str, Proportion]]
    by_urgency: dict[str, dict[str, Proportion]]
    # Expected urgency, then the model's.
    urgency_confusion: dict[str, dict[str, int]]
    needs_human: dict[str, Proportion]
    row_classes: dict[str, int]
    refused_rate: float | None
    invalid_rate: float | None
    truncated_rate: float | None
    error_count: int
    complete: bool
    cost_total_usd: Usd
    cost_mean_usd: Usd | None
    tokens_per_case: dict[str, float | None]
    latency_p50_ms: float | None
    latency_p95_ms: float | None


def proportion(outcomes: Iterable[bool]) -> Proportion:
    values = list(outcomes)
    n, correct = len(values), sum(values)
    if n == 0:
        return Proportion(correct=0, n=0, value=None, low=None, high=None)
    share = correct / n
    z2 = WILSON_Z**2
    denominator = 1 + z2 / n
    centre = (share + z2 / (2 * n)) / denominator
    margin = WILSON_Z * math.sqrt(share * (1 - share) / n + z2 / (4 * n * n)) / denominator
    return Proportion(
        correct=correct,
        n=n,
        value=round(share, 6),
        low=round(max(0.0, centre - margin), 6),
        high=round(min(1.0, centre + margin), 6),
    )


def percentile(values: list[int], q: float) -> float | None:
    """Linear interpolation between the closest ranks."""
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    below = math.floor(position)
    above = math.ceil(position)
    return round(ordered[below] + (ordered[above] - ordered[below]) * (position - below), 3)


def majority_labels(cases: list[EvalCase]) -> Labels:
    """The answer that is right most often for each field, whatever the inquiry says."""

    def most_common[T](options: Iterable[T], seen: Iterable[T]) -> T:
        counts = Counter(seen)
        return max(options, key=lambda option: counts[option])  # first one wins a tie

    return Labels(
        category=most_common(get_args(Category), (c.expected.category for c in cases)),
        urgency=most_common(get_args(Urgency), (c.expected.urgency for c in cases)),
        needs_human=most_common((False, True), (c.expected.needs_human for c in cases)),
        suggested_action=most_common(
            get_args(Action),
            (action for c in cases for action in set(c.expected.suggested_action)),
        ),
    )


def _majority_baseline(cases: list[EvalCase]) -> dict[str, float]:
    if not cases:
        return {}
    answer = majority_labels(cases)
    grades = [grade_labels(case.expected, answer) for case in cases]
    return {
        name: round(sum(getattr(g, name) for g in grades) / len(grades), 6)
        for name in (*FIELDS, "all_correct")
    }


def _by_field(rows: list[EvalRow]) -> dict[str, Proportion]:
    return {
        name: proportion(getattr(row.grade, name) for row in rows if row.grade) for name in FIELDS
    }


def compute_metrics(
    rows: list[EvalRow], errors: list[RunError], cases: list[EvalCase], *, complete: bool
) -> Metrics:
    graded = [row for row in rows if row.grade]
    answered = [(row.expected, row.labels) for row in rows if row.labels]
    classes = Counter(row.row_class for row in rows)

    def rate(*names: RowClass) -> float | None:
        return round(sum(classes[name] for name in names) / len(rows), 6) if rows else None

    total = sum((row.cost_usd for row in rows), Decimal(0))
    latencies = [
        row.latency_ms for row in rows if row.row_class == "scored" and row.latency_ms is not None
    ]
    urgencies: tuple[Urgency, ...] = get_args(Urgency)
    pairs = Counter((expected.urgency, labels.urgency) for expected, labels in answered)
    flags = Counter((expected.needs_human, labels.needs_human) for expected, labels in answered)
    true_positive, false_positive = flags[True, True], flags[False, True]
    false_negative, true_negative = flags[True, False], flags[False, False]

    return Metrics(
        accuracy=_by_field(graded),
        all_correct=proportion(row.grade.all_correct for row in graded if row.grade),
        majority_baseline=_majority_baseline(cases),
        by_category={
            category: _by_field([r for r in graded if r.expected.category == category])
            for category in get_args(Category)
        },
        by_urgency={
            urgency: _by_field([r for r in graded if r.expected.urgency == urgency])
            for urgency in urgencies
        },
        urgency_confusion={
            expected: {predicted: pairs[expected, predicted] for predicted in urgencies}
            for expected in urgencies
        },
        needs_human={
            "precision": proportion([True] * true_positive + [False] * false_positive),
            "recall": proportion([True] * true_positive + [False] * false_negative),
            "specificity": proportion([True] * true_negative + [False] * false_positive),
        },
        row_classes={name: classes[name] for name in get_args(RowClass)},
        refused_rate=rate("refused"),
        invalid_rate=rate(*INVALID_CLASSES),
        truncated_rate=rate("truncated"),
        error_count=len(errors),
        complete=complete,
        cost_total_usd=total,
        cost_mean_usd=(total / len(rows)).quantize(Decimal("0.000000001")) if rows else None,
        tokens_per_case={
            name: round(sum(getattr(r.usage, name) for r in rows) / len(rows), 3) if rows else None
            for name in TokenUsage.model_fields
        },
        latency_p50_ms=percentile(latencies, 0.5),
        latency_p95_ms=percentile(latencies, 0.95),
    )
