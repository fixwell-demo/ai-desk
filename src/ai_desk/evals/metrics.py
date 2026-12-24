"""Figures of a run, computed from its rows."""

import math
from collections import Counter
from collections.abc import Iterable
from decimal import Decimal
from typing import Annotated, get_args

from pydantic import BaseModel, PlainSerializer

from ai_desk.evals.dataset import EvalCase, Labels
from ai_desk.evals.rows import EvalRow, RowClass, RunError
from ai_desk.triage.pricing import TokenUsage
from ai_desk.triage.schemas import Action, Category, Urgency

FIELDS = ("category", "urgency", "needs_human", "suggested_action")
# The extra column of the urgency matrix: rows in which there was no usable answer.
NO_ANSWER = "no_answer"
# Rows in which the model gave no usable answer: wrong on every field.
INVALID_CLASSES: tuple[RowClass, ...] = ("invalid_output", "too_many_turns", "schema_failed")
WILSON_Z = 1.96  # 95%


# Never in exponent notation: the run file is read by people.
Usd = Annotated[Decimal, PlainSerializer(lambda value: format(value, "f"), str, when_used="json")]


class Proportion(BaseModel):
    """`correct` out of `n` rows, with a Wilson 95% interval over the `cases` behind them.

    Repetitions of a case are not independent observations: they narrow nothing.
    """

    correct: int
    n: int
    cases: int
    value: float | None
    low: float | None
    high: float | None


class Metrics(BaseModel):
    accuracy: dict[str, Proportion]
    all_correct: Proportion
    # None for all_correct: no single constant answer is a sensible baseline for it.
    majority_baseline: dict[str, float | None]
    by_category: dict[str, dict[str, Proportion]]
    by_urgency: dict[str, dict[str, Proportion]]
    # Expected urgency, then the model's or NO_ANSWER.
    urgency_confusion: dict[str, dict[str, int]]
    needs_human: dict[str, Proportion]
    row_classes: dict[str, int]
    refused_rate: float | None
    invalid_rate: float | None
    truncated_rate: float | None
    error_count: int
    complete: bool
    # Everything spent, including on the attempts that ended as errors.
    cost_total_usd: Usd
    cost_errors_usd: Usd
    cost_mean_usd: Usd | None
    tokens_per_case: dict[str, float | None]
    latency_p50_ms: float | None
    latency_p95_ms: float | None


def proportion(hits: Iterable[tuple[str, bool]]) -> Proportion:
    """From (case id, was it right) pairs, one for each row."""
    pairs = list(hits)
    n, correct = len(pairs), sum(hit for _, hit in pairs)
    cases = len({case_id for case_id, _ in pairs})
    if n == 0:
        return Proportion(correct=0, n=0, cases=0, value=None, low=None, high=None)
    share = correct / n
    z2 = WILSON_Z**2
    denominator = 1 + z2 / cases
    centre = (share + z2 / (2 * cases)) / denominator
    spread = share * (1 - share) / cases + z2 / (4 * cases * cases)
    margin = WILSON_Z * math.sqrt(spread) / denominator
    return Proportion(
        correct=correct,
        n=n,
        cases=cases,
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


def majority_baseline(cases: list[EvalCase]) -> dict[str, float | None]:
    """Counted from the labels alone, so that it can check what the grader makes of them."""
    if not cases:
        return {}
    answer = majority_labels(cases)

    def share(hits: Iterable[bool]) -> float:
        return round(sum(hits) / len(cases), 6)

    return {
        "category": share(c.expected.category == answer.category for c in cases),
        "urgency": share(c.expected.urgency == answer.urgency for c in cases),
        "needs_human": share(c.expected.needs_human == answer.needs_human for c in cases),
        "suggested_action": share(
            answer.suggested_action in c.expected.suggested_action for c in cases
        ),
        "all_correct": None,
    }


def _by_field(rows: list[EvalRow]) -> dict[str, Proportion]:
    return {
        name: proportion((row.case_id, getattr(row.grade, name)) for row in rows if row.grade)
        for name in FIELDS
    }


def compute_metrics(
    rows: list[EvalRow], errors: list[RunError], cases: list[EvalCase], *, complete: bool
) -> Metrics:
    graded = [row for row in rows if row.grade]
    answered = [(row.case_id, row.expected, row.labels) for row in rows if row.labels]
    unanswered = [row for row in rows if row.row_class in INVALID_CLASSES]
    classes = Counter(row.row_class for row in rows)

    def rate(*names: RowClass) -> float | None:
        return round(sum(classes[name] for name in names) / len(rows), 6) if rows else None

    in_rows = sum((row.cost_usd for row in rows), Decimal(0))
    in_errors = sum((error.cost_usd for error in errors), Decimal(0))
    latencies = [
        row.latency_ms for row in rows if row.row_class == "scored" and row.latency_ms is not None
    ]
    urgencies: tuple[Urgency, ...] = get_args(Urgency)
    pairs = Counter((expected.urgency, labels.urgency) for _, expected, labels in answered)
    nothing = Counter(row.expected.urgency for row in unanswered)
    # A row without an answer flagged nobody: a miss where a person was wanted, and no credit
    # where none was.
    precision = [(i, e.needs_human) for i, e, given in answered if given.needs_human]
    recall = [(i, given.needs_human) for i, e, given in answered if e.needs_human]
    recall += [(row.case_id, False) for row in unanswered if row.expected.needs_human]
    specificity = [(i, not given.needs_human) for i, e, given in answered if not e.needs_human]
    specificity += [(row.case_id, False) for row in unanswered if not row.expected.needs_human]

    return Metrics(
        accuracy=_by_field(graded),
        all_correct=proportion((row.case_id, row.grade.all_correct) for row in graded if row.grade),
        majority_baseline=majority_baseline(cases),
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
            | {NO_ANSWER: nothing[expected]}
            for expected in urgencies
        },
        needs_human={
            "precision": proportion(precision),
            "recall": proportion(recall),
            "specificity": proportion(specificity),
        },
        row_classes={name: classes[name] for name in get_args(RowClass)},
        refused_rate=rate("refused"),
        invalid_rate=rate(*INVALID_CLASSES),
        truncated_rate=rate("truncated"),
        error_count=len(errors),
        complete=complete,
        cost_total_usd=in_rows + in_errors,
        cost_errors_usd=in_errors,
        cost_mean_usd=(in_rows / len(rows)).quantize(Decimal("0.000000001")) if rows else None,
        tokens_per_case={
            name: round(sum(getattr(r.usage, name) for r in rows) / len(rows), 3) if rows else None
            for name in TokenUsage.model_fields
        },
        latency_p50_ms=percentile(latencies, 0.5),
        latency_p95_ms=percentile(latencies, 0.95),
    )
