"""Metrics of a small run worked out by hand."""

from decimal import Decimal

from eval_support import case

from ai_desk.evals.dataset import EvalCase, Labels
from ai_desk.evals.grader import CaseGrade, grade_labels
from ai_desk.evals.metrics import compute_metrics, majority_labels
from ai_desk.evals.rows import EvalRow, RowClass, RunError
from ai_desk.triage.pricing import TokenUsage


def row(
    number: int,
    subject: EvalCase,
    predicted: tuple[str, str, bool, str] | None = None,
    row_class: RowClass = "scored",
) -> EvalRow:
    labels = None
    graded = None
    if predicted:
        category, urgency, needs_human, action = predicted
        labels = Labels.model_validate(
            {
                "category": category,
                "urgency": urgency,
                "needs_human": needs_human,
                "suggested_action": action,
            }
        )
        graded = grade_labels(subject.expected, labels)
    elif row_class == "invalid_output":
        graded = CaseGrade.wrong()
    return EvalRow(
        case_id=subject.id,
        rep=1,
        row_class=row_class,
        expected=subject.expected,
        labels=labels,
        grade=graded,
        tool_calls=[],
        turns=1,
        usage=TokenUsage(input_tokens=100 * number, output_tokens=10),
        cost_usd=Decimal("0.000001") * number,
        latency_ms=100 * number,
        unmetered_attempts=0,
    )


CASES = [
    case("r1", category="plumbing", urgency="emergency", needs_human=True, actions=("escalate",)),
    case("r2", category="electrical", urgency="urgent", actions=("book_visit",)),
    case("r3"),
    case("r4", category="billing", needs_human=True, actions=("escalate",)),
    case("r5", category="plumbing", urgency="emergency", needs_human=True, actions=("escalate",)),
    case("r6", category="plumbing", urgency="urgent", actions=("book_visit",)),
    case("r7"),
    case("r8", actions=("escalate",)),
]
ROWS = [
    row(1, CASES[0], ("plumbing", "emergency", True, "escalate")),
    row(2, CASES[1], ("electrical", "routine", True, "book_visit")),
    row(3, CASES[2], ("cleaning", "routine", False, "send_quote")),
    row(4, CASES[3], ("other", "routine", False, "escalate")),
    row(5, CASES[4], ("plumbing", "emergency", True, "escalate")),
    row(6, CASES[5], row_class="invalid_output"),
    row(7, CASES[6], row_class="refused"),
    row(8, CASES[7], row_class="truncated"),
]
ERRORS = [RunError(case_id="r8", rep=2, code="timeout", detail="", cost_usd=Decimal("1"))]


def metrics():
    return compute_metrics(ROWS, ERRORS, CASES, complete=False)


def proportion(correct: int, n: int, low: float, high: float) -> tuple[int, int, float, float]:
    return correct, n, low, high


def test_field_accuracy_with_wilson_interval() -> None:
    expected = {
        "category": proportion(4, 6, 0.3000, 0.9032),
        "urgency": proportion(4, 6, 0.3000, 0.9032),
        "needs_human": proportion(3, 6, 0.1876, 0.8124),
        "suggested_action": proportion(5, 6, 0.4365, 0.9699),
    }
    result = metrics()

    for field, (correct, n, low, high) in expected.items():
        got = result.accuracy[field]
        assert (got.correct, got.n) == (correct, n), field
        assert got.value == round(correct / n, 6), field
        assert got.low is not None and got.high is not None
        assert (round(got.low, 4), round(got.high, 4)) == (low, high), field
    assert (result.all_correct.correct, result.all_correct.n) == (3, 6)


def test_breakdowns_group_by_the_expected_label() -> None:
    result = metrics()

    plumbing = result.by_category["plumbing"]
    assert (plumbing["category"].correct, plumbing["category"].n) == (2, 3)
    assert (result.by_category["billing"]["category"].correct) == 0
    assert result.by_category["appliance_repair"]["urgency"].n == 0
    assert result.by_category["appliance_repair"]["urgency"].value is None
    urgent = result.by_urgency["urgent"]
    assert (urgent["urgency"].correct, urgent["urgency"].n) == (0, 2)


def test_urgency_confusion_matrix() -> None:
    assert metrics().urgency_confusion == {
        "emergency": {"emergency": 2, "urgent": 0, "routine": 0, "no_answer": 0},
        "urgent": {"emergency": 0, "urgent": 0, "routine": 1, "no_answer": 1},
        "routine": {"emergency": 0, "urgent": 0, "routine": 2, "no_answer": 0},
    }


def test_needs_human_precision_recall_specificity() -> None:
    got = metrics().needs_human

    assert (got["precision"].correct, got["precision"].n) == (2, 3)
    assert (got["recall"].correct, got["recall"].n) == (2, 3)
    # r6 wants no person and got no answer: that is not a true negative.
    assert (got["specificity"].correct, got["specificity"].n) == (1, 3)


def test_rates_cost_tokens_and_latency() -> None:
    result = metrics()

    assert result.row_classes == {
        "scored": 5,
        "invalid_output": 1,
        "too_many_turns": 0,
        "schema_failed": 0,
        "refused": 1,
        "truncated": 1,
    }
    assert (result.refused_rate, result.invalid_rate, result.truncated_rate) == (0.125,) * 3
    assert result.error_count == 1
    assert result.complete is False
    # Errors are not cases: their cost is in the total and not in the cost per case.
    assert result.cost_total_usd == Decimal("1.000036")
    assert result.cost_mean_usd == Decimal("0.0000045")
    assert result.tokens_per_case["input_tokens"] == 450.0
    assert result.tokens_per_case["output_tokens"] == 10.0
    # Scored rows only: 100 to 500.
    assert (result.latency_p50_ms, result.latency_p95_ms) == (300.0, 480.0)


def test_majority_baseline_comes_from_the_labels() -> None:
    labels = majority_labels(CASES)
    result = metrics()

    assert (labels.category, labels.urgency, labels.needs_human) == ("plumbing", "routine", False)
    assert labels.suggested_action == "escalate"
    assert result.majority_baseline == {
        "category": 0.375,
        "urgency": 0.5,
        "needs_human": 0.625,
        "suggested_action": 0.5,
        "all_correct": None,
    }


def test_majority_action_counts_every_acceptable_one() -> None:
    cases = [
        case("a", actions=("escalate", "book_visit")),
        case("b", actions=("book_visit",)),
        case("c", actions=("send_quote",)),
    ]

    assert majority_labels(cases).suggested_action == "book_visit"


def test_empty_run_has_no_figures() -> None:
    result = compute_metrics([], [], CASES, complete=False)

    assert result.accuracy["category"].value is None
    assert result.cost_mean_usd is None
    assert result.latency_p50_ms is None
    assert result.invalid_rate is None


def test_amounts_are_written_without_an_exponent() -> None:
    free = [r.model_copy(update={"cost_usd": Decimal("0.000000")}) for r in ROWS]

    data = compute_metrics(free, [], CASES, complete=True).model_dump(mode="json")

    assert data["cost_mean_usd"] == "0.000000000"
    assert data["cost_total_usd"] == "0.000000"


def repeated(subject: EvalCase, rep: int, right: bool) -> EvalRow:
    category = subject.expected.category if right else "other"
    predicted = (category, "routine", False, "send_quote")
    return row(1, subject, predicted).model_copy(update={"rep": rep})


def test_the_interval_is_over_cases_not_rows() -> None:
    rows = [repeated(CASES[2], rep, True) for rep in (1, 2, 3)]
    rows += [repeated(CASES[6], rep, rep == 1) for rep in (1, 2, 3)]

    result = compute_metrics(rows, [], CASES, complete=True)

    for got in (
        result.accuracy["category"],
        result.by_category["cleaning"]["category"],
        result.by_urgency["routine"]["category"],
        result.needs_human["specificity"],
    ):
        assert (got.n, got.cases) == (6, 2)
    category = result.accuracy["category"]
    assert (category.correct, category.value) == (4, round(4 / 6, 6))
    # The interval of 2/3 of the way, from two observations, not six.
    assert category.low is not None and category.high is not None
    assert (round(category.low, 4), round(category.high, 4)) == (0.1594, 0.9547)


def test_money_spent_on_errors_is_in_the_total_and_shown() -> None:
    result = metrics()

    assert result.cost_errors_usd == Decimal("1")
    assert result.cost_total_usd == Decimal("1.000036")
    assert result.cost_mean_usd == Decimal("0.0000045")
