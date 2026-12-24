"""The grader, and how the runner classifies each way a triage run can end."""

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from eval_support import MODEL, case, interactions, run, scripted

from ai_desk.evals.grader import grade
from ai_desk.triage.agent import TriageOutcome
from ai_desk.triage.pricing import TokenUsage
from ai_desk.triage.schemas import TriageResult


def outcome(status: str = "ok", /, **labels: Any) -> TriageOutcome:
    result = None
    if status == "ok":
        values: dict[str, Any] = {
            "category": "cleaning",
            "urgency": "routine",
            "needs_human": False,
            "suggested_action": "send_quote",
            "summary": "s",
            "draft_reply": "d",
        }
        result = TriageResult.model_validate(values | labels)
    return TriageOutcome.model_validate(
        {
            "status": status,
            "result": result,
            "error_code": None if result else "invalid_output",
            "customer_id": None,
            "model": MODEL,
            "usage": TokenUsage(),
            "cost_usd": "0",
            "unmetered_attempts": 0,
            "latency_ms": 1,
            "tool_calls": [],
            "turns": 1,
        }
    )


def test_grade_all_correct() -> None:
    graded = grade(case(), outcome())

    assert graded.model_dump() == {
        "category": True,
        "urgency": True,
        "needs_human": True,
        "suggested_action": True,
        "all_correct": True,
    }


@pytest.mark.parametrize(
    ("field", "wrong"),
    [
        ("category", "plumbing"),
        ("urgency", "urgent"),
        ("needs_human", True),
        ("suggested_action", "escalate"),
    ],
)
def test_grade_one_wrong_field(field: str, wrong: object) -> None:
    graded = grade(case(), outcome(**{field: wrong}))

    assert graded.all_correct is False
    values = graded.model_dump(exclude={"all_correct"})
    assert values == {name: name != field for name in values}


@pytest.mark.parametrize("action", ["send_quote", "ask_for_details"])
def test_any_acceptable_action_counts(action: str) -> None:
    subject = case(actions=("send_quote", "ask_for_details"))

    assert grade(subject, outcome(suggested_action=action)).suggested_action is True


@pytest.mark.parametrize("status", ["refused", "error"])
def test_grade_without_an_answer(status: str) -> None:
    assert not any(grade(case(), outcome(status)).model_dump().values())


def test_scored_row_keeps_measurements_and_no_text() -> None:
    result = run(
        [case("burst", category="plumbing", urgency="emergency", needs_human=True)],
        scripted({"burst": interactions("parallel_tools")}),
    )

    [row] = result.rows
    assert row.row_class == "scored"
    assert row.labels is not None
    assert row.labels.model_dump() == {
        "category": "plumbing",
        "urgency": "emergency",
        "needs_human": True,
        "suggested_action": "escalate",
    }
    assert row.tool_calls == ["get_customer_context", "get_service_info"]
    assert row.turns == 2
    assert row.usage.input_tokens == 1500
    assert row.cost_usd == Decimal("0.000666")
    # Replayed time says nothing about the model, and would differ on every run.
    assert row.latency_ms is None
    assert result.errors == []
    assert result.complete is True
    dumped = row.model_dump_json()
    assert "Burst pipe flooding" not in dumped
    assert "main water valve" not in dumped


def test_live_rows_keep_latency() -> None:
    result = run([case("a")], scripted({"a": interactions("routine_quote")}), kind="live")

    assert result.rows[0].latency_ms is not None


@pytest.mark.parametrize(
    ("cassette", "row_class"),
    [
        ("invalid_output", "invalid_output"),
        ("too_many_turns", "too_many_turns"),
        ("schema_failed", "schema_failed"),
    ],
)
def test_no_usable_answer_is_wrong_on_every_field(cassette: str, row_class: str) -> None:
    result = run([case("a")], scripted({"a": interactions(cassette)}))

    [row] = result.rows
    assert row.row_class == row_class
    assert row.labels is None
    assert row.grade is not None
    assert not any(row.grade.model_dump().values())
    assert result.metrics.accuracy["category"].n == 1
    assert result.metrics.accuracy["category"].correct == 0
    assert result.metrics.row_classes[row_class] == 1
    assert result.metrics.invalid_rate == 1.0
    assert result.complete is True


@pytest.mark.parametrize(
    ("cassette", "row_class"), [("refusal", "refused"), ("max_tokens", "truncated")]
)
def test_refusals_and_cut_off_answers_are_not_wrong_answers(cassette: str, row_class: str) -> None:
    script = {"a": interactions("routine_quote"), "b": interactions(cassette)}

    result = run([case("a"), case("b")], scripted(script))

    assert [row.row_class for row in result.rows] == ["scored", row_class]
    assert result.rows[1].grade is None
    assert result.metrics.accuracy["category"].n == 1
    assert result.metrics.accuracy["category"].value == 1.0
    assert result.metrics.refused_rate == (0.5 if row_class == "refused" else 0.0)
    assert result.metrics.truncated_rate == (0.5 if row_class == "truncated" else 0.0)
    assert result.errors == []
    assert result.complete is True


@pytest.mark.parametrize(
    ("cassette", "code"),
    [("server_error", "api_error"), ("rate_limited", "rate_limited"), ("timeout", "timeout")],
)
def test_infrastructure_failures_are_not_model_results(cassette: str, code: str) -> None:
    script = {"a": interactions("routine_quote"), "b": interactions(cassette)}

    result = run([case("a"), case("b")], scripted(script))

    assert [row.case_id for row in result.rows] == ["a"]
    assert [(error.case_id, error.rep, error.code) for error in result.errors] == [("b", 1, code)]
    assert result.metrics.accuracy["category"].n == 1
    assert result.metrics.error_count == 1
    assert result.complete is False
    assert result.incomplete_reason


@pytest.mark.parametrize("served", ["claude-other-model", None])
def test_answer_from_another_model_is_never_scored(served: str | None) -> None:
    [interaction] = interactions("routine_no_tools")
    interaction["response"]["body"]["model"] = served

    result = run([case("a")], scripted({"a": [interaction]}))

    assert result.rows == []
    assert [error.code for error in result.errors] == ["model_mismatch"]
    assert result.complete is False


def test_reps_make_a_row_each() -> None:
    script = {name: interactions("routine_quote") for name in ("a", "b")}

    result = run([case("a"), case("b")], scripted(script), reps=3)

    assert [(row.case_id, row.rep) for row in result.rows] == [
        ("a", 1),
        ("a", 2),
        ("a", 3),
        ("b", 1),
        ("b", 2),
        ("b", 3),
    ]
    assert result.reps == 3
    got = result.metrics.accuracy["category"]
    assert (got.n, got.cases) == (6, 2)


@pytest.fixture
def three_cases() -> Iterator[tuple[list[Any], Any]]:
    cases = [case(name) for name in ("a", "b", "c")]
    yield cases, scripted({c.id: interactions("routine_quote") for c in cases})


def test_cost_limit_stops_new_cases(three_cases: tuple[list[Any], Any]) -> None:
    cases, client_for = three_cases

    result = run(cases, client_for, concurrency=1, max_cost_usd=Decimal("0.0001"))

    assert [row.case_id for row in result.rows] == ["a"]
    assert result.complete is False
    assert result.incomplete_reason is not None
    assert "cost limit" in result.incomplete_reason
    assert "2 of 3" in result.incomplete_reason
    assert result.errors == []


def test_cost_limit_not_reached_leaves_the_run_complete(
    three_cases: tuple[list[Any], Any],
) -> None:
    cases, client_for = three_cases

    result = run(cases, client_for, max_cost_usd=Decimal("1"))

    assert len(result.rows) == 3
    assert result.complete is True
    assert result.incomplete_reason is None
