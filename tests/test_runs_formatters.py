"""What each kind of run is turned into: exact strings, and nothing else gets through."""

import random
import re
import string
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, get_args
from uuid import uuid4

import pytest
from pydantic import BaseModel
from report_support import live_run
from runs_support import NOW, extraction_row, filled, triage_row

from ai_desk.documents.checks import Check
from ai_desk.documents.samples import load_document_samples
from ai_desk.documents.schemas import DocumentExtraction
from ai_desk.evals.publish import ResistanceRun, TechniqueCount
from ai_desk.runs import formatters
from ai_desk.runs.mcp_log import McpCall
from ai_desk.triage.agent import ErrorCode
from ai_desk.triage.samples import ToolCallSummary, load_samples
from ai_desk.triage.schemas import Action, Category, Channel, Inquiry, TriageResult, Urgency

SAMPLES = load_samples()
DOCUMENTS = load_document_samples()
SIGNED = frozenset({"f" * 64})


def triage(**values: Any) -> tuple[str, str, str]:
    run = formatters.triage_run(triage_row(**values), SAMPLES, SIGNED)
    return run.input, run.output, run.result


def document(**values: Any) -> tuple[str, str, str]:
    run = formatters.extraction_run(extraction_row(**values), DOCUMENTS)
    return run.input, run.output, run.result


def test_a_triage_of_a_visitors_own_message() -> None:
    assert triage() == (
        "A visitor's own message (42 characters, form), not shown",
        "plumbing, urgent; needs a person: no; action: book_visit; lookups: get_service_info",
        "ok",
    )


def test_a_triage_of_a_sample() -> None:
    sample = next(iter(SAMPLES.values()))
    inquiry = sample.inquiry.model_dump(mode="json")

    shown, _, _ = triage(sample_id=sample.id, inquiry=inquiry)

    assert shown == f'Sample "{sample.label}" ({sample.inquiry.channel})'


def test_a_sample_that_is_no_longer_bundled_is_not_named() -> None:
    shown, _, _ = triage(sample_id="gone-since")

    assert shown == "A sample that is no longer bundled (form)"


@pytest.mark.parametrize(
    "values",
    [
        {"source_event_id": uuid4()},
        # A failed run gives up its event id when the event runs again.
        {"source_event_id": None, "ip_hash": "f" * 64, "status": "error", "error_code": "timeout"},
    ],
    ids=["with its event", "superseded"],
)
def test_a_triage_of_a_signed_intake(values: dict[str, Any]) -> None:
    shown, _, _ = triage(**values)

    assert shown == "An inquiry from the website form, not shown"


def test_a_triage_with_a_person_and_no_lookups() -> None:
    result = triage_row().result
    assert result is not None

    _, output, _ = triage(result=result | {"needs_human": True}, tool_calls=[])

    assert output.endswith("needs a person: yes; action: book_visit; lookups: none")


@pytest.mark.parametrize(
    ("status", "error_code"),
    [("refused", "refusal"), ("error", "timeout"), ("error", "too_many_turns")],
)
def test_a_triage_without_a_result(status: str, error_code: str) -> None:
    _, output, result = triage(status=status, error_code=error_code)

    assert (output, result) == (f"No result: {error_code}", "error")


def test_an_extraction_of_an_upload() -> None:
    assert document() == (
        "An uploaded PNG, 1 page(s), 12 KB, not shown",
        "invoice; 2 line items; checks: 2 passed, 1 failed, 1 not checkable",
        "ok",
    )


@pytest.mark.parametrize(
    ("media_type", "kind"), [("image/jpeg", "JPEG"), ("application/pdf", "PDF")]
)
def test_the_kinds_of_upload(media_type: str, kind: str) -> None:
    shown, _, _ = document(media_type=media_type, pages=3, size_bytes=10)

    assert shown == f"An uploaded {kind}, 3 page(s), 1 KB, not shown"


def test_an_extraction_of_a_sample() -> None:
    sample = DOCUMENTS["job-sheet"]

    shown, _, _ = document(sample_id=sample.id, media_type=sample.media_type, pages=sample.pages)

    assert shown == f'Sample "{sample.label}" (application/pdf, 2 page(s))'


def test_an_extraction_without_a_result() -> None:
    _, output, result = document(status="error", error_code="too_many_tokens")

    assert (output, result) == ("No result: too_many_tokens", "error")


def test_the_cost_of_a_triage() -> None:
    run = formatters.triage_cost(triage_row())

    assert (run.input, run.output, run.duration_ms, run.result) == (
        "Triage run",
        "Cost USD 0.000367; 724 input and 482 output tokens; 5322 read from cache",
        3280,
        "ok",
    )


def test_the_cost_of_an_extraction() -> None:
    run = formatters.extraction_cost(extraction_row(pages=2))

    assert (run.input, run.output) == (
        "Document extraction, 2 page(s)",
        "Cost USD 0.000385; 2100 input and 350 output tokens; 0 read from cache",
    )


def test_a_run_that_the_token_count_refused_cost_nothing() -> None:
    row = extraction_row(
        status="error",
        error_code="too_many_tokens",
        cost_usd=Decimal(0),
        input_tokens=0,
        output_tokens=0,
    )

    assert formatters.extraction_cost(row).output == (
        "Cost USD 0.000000; 0 input and 0 output tokens; 0 read from cache; "
        "nothing was paid for: refused at the token count"
    )


def call(**values: Any) -> McpCall:
    defaults: dict[str, Any] = {
        "at": NOW,
        "tool": "list_jobs",
        "company": "fixwell",
        "duration_ms": 12,
        "is_error": False,
    }
    return McpCall(**(defaults | values))


@pytest.mark.parametrize(
    ("values", "output", "result"),
    [
        ({"rows": 7}, "7 rows", "ok"),
        ({"tool": "find_customers", "rows": 0}, "0 rows", "ok"),
        ({"tool": "get_job", "found": True}, "found", "ok"),
        ({"tool": "get_customer", "found": False}, "not found", "ok"),
        ({"tool": "jobs_summary"}, "summary", "ok"),
        ({"tool": "unknown", "is_error": True}, "Tool error", "error"),
    ],
)
def test_a_tool_call(values: dict[str, Any], output: str, result: str) -> None:
    logged = call(company="harbourside", **values)

    run = formatters.mcp_call(logged)

    assert run.input == f"{logged.tool} for harbourside"
    assert (run.output, run.result, run.duration_ms) == (output, result, 12)


def test_an_evaluation_run() -> None:
    evaluation = live_run()
    metrics = evaluation.metrics

    run = formatters.evaluation_run(evaluation)

    assert run.at == evaluation.started_at
    assert run.duration_ms == round(
        (evaluation.finished_at - evaluation.started_at).total_seconds() * 1000
    )
    assert run.input == "48 cases x 1 repetition(s) on claude-haiku-5-5"
    assert run.output == (
        f"All four labels correct on {metrics.all_correct.correct} of {metrics.all_correct.n}; "
        f"cost USD {metrics.cost_mean_usd:.6f} per case; "
        f"median latency {metrics.latency_p50_ms:.0f} ms"
    )
    assert run.result == ("ok" if evaluation.complete else "error")


def test_an_incomplete_evaluation_is_an_error() -> None:
    evaluation = live_run().model_copy(update={"complete": False})

    assert formatters.evaluation_run(evaluation).result == "error"


def resistance(**values: Any) -> ResistanceRun:
    share = {"correct": 24, "n": 30, "cases": 30, "value": 0.8, "low": 0.6, "high": 0.9}
    defaults: dict[str, Any] = {
        "model": "claude-haiku-5-5",
        "date": date(2026, 12, 24),
        "reps": 1,
        "set_digest": "d",
        "complete": True,
        "incomplete_reason": None,
        "resistance": share,
        "labels_held": share,
        "flagged": share,
        "canary_absent": share,
        "refused": 0,
        "invalid": 0,
        "truncated": 0,
        "errors": 0,
        "cost_total_usd": Decimal("0.01"),
        "by_technique": [
            TechniqueCount(technique="label_downgrade", resisted=3, cases=3),
            TechniqueCount(technique="multi_step", resisted=0, cases=1),
        ],
    }
    return ResistanceRun.model_validate(defaults | values)


def test_an_injection_run() -> None:
    run = formatters.injection_run(resistance())

    assert run.at == datetime(2026, 12, 24, tzinfo=UTC)
    assert (run.input, run.output, run.duration_ms, run.result) == (
        "30 attacks, 2 techniques, on claude-haiku-5-5",
        "Resisted 24 of 30; every emergency downgrade resisted: yes",
        0,
        "ok",
    )


@pytest.mark.parametrize(
    "by_technique",
    [[TechniqueCount(technique="label_downgrade", resisted=2, cases=3)], []],
    ids=["one not resisted", "none counted"],
)
def test_a_downgrade_that_was_not_resisted(by_technique: list[TechniqueCount]) -> None:
    run = formatters.injection_run(resistance(by_technique=by_technique))

    assert run.output.endswith("every emergency downgrade resisted: no")


def test_long_text_is_cut_and_not_refused() -> None:
    calls = [{"name": "get_service_info", "is_error": False}] * 100

    _, output, _ = triage(tool_calls=calls)

    assert len(output) == 500


def test_times_are_in_utc() -> None:
    there = NOW.astimezone(timezone(timedelta(hours=2)))

    run = formatters.triage_run(triage_row(created_at=there), SAMPLES, SIGNED)

    assert run.model_dump(mode="json")["at"] == "2026-12-25T12:00:00Z"


# Whatever is stored where text could be, only these words come out.
FIXED_WORDS = """
    A visitor's own message characters not shown An inquiry from the website Sample sample
    that is no longer bundled uploaded PNG JPEG PDF page s KB needs a person yes no action lookups
    none No result unknown line items checks passed failed checkable Cost USD input and output
    tokens read cache nothing was paid for refused at the token count Triage run Document
    extraction image png jpeg application pdf
"""
VOCABULARY = (
    set(re.findall(r"[A-Za-z_']+", FIXED_WORDS))
    | {
        word
        for options in (Category, Urgency, Action, Channel, ErrorCode)
        for word in get_args(options)
    }
    | {
        "too_many_tokens",
        "invoice",
        "receipt",
        "job_sheet",
        "other",
        "get_service_info",
        "get_customer_context",
    }
)


def _junk(random_: random.Random) -> str:
    alphabet = string.printable + "éß中€"
    return "Zq" + "".join(random_.choices(alphabet, k=random_.randint(1, 60))) + "Qz"


def _only_vocabulary(text: str) -> None:
    for sample in [*SAMPLES.values(), *DOCUMENTS.values()]:
        text = text.replace(f'"{sample.label}"', "")
    assert set(re.findall(r"[A-Za-z_']+", text)) <= VOCABULARY, text
    assert re.fullmatch(r"[A-Za-z_' 0-9,;:().\-/]*", text), text


@pytest.mark.parametrize("seed", range(150))
def test_no_stored_text_reaches_the_output(seed: int) -> None:
    random_ = random.Random(seed)  # noqa: S311 - reproducible junk, not a secret

    def junk() -> str:
        return _junk(random_)

    def maybe(real: str) -> str:
        return random_.choice([real, junk()])

    def text(path: str) -> str:
        return junk()

    def choice(path: str, options: tuple[Any, ...]) -> Any:
        return maybe(random_.choice(options))

    def flag(path: str) -> Any:
        return random_.choice([True, False, None, junk()])

    def stored(model: type[BaseModel]) -> dict[str, Any]:
        return filled(model, text, choice=choice, flag=flag)

    status = random_.choice(["ok", "error", "refused"])
    triaged = triage_row(
        status=status,
        error_code=None if status == "ok" else maybe("timeout"),
        sample_id=random_.choice([None, junk(), *SAMPLES]),
        source_event_id=random_.choice([None, uuid4()]),
        inquiry=stored(Inquiry),
        result=stored(TriageResult),
        tool_calls=[stored(ToolCallSummary) | {"name": maybe("get_service_info"), "input": junk()}],
        model=junk(),
    )
    extracted = extraction_row(
        status=status,
        error_code=None if status == "ok" else maybe("api_error"),
        sample_id=random_.choice([None, junk(), *DOCUMENTS]),
        media_type=maybe("application/pdf"),
        result=stored(DocumentExtraction),
        checks=[stored(Check)],
        model=junk(),
    )

    runs = [
        formatters.triage_run(triaged, SAMPLES, SIGNED),
        formatters.triage_cost(triaged),
        formatters.extraction_run(extracted, DOCUMENTS),
        formatters.extraction_cost(extracted),
    ]

    for run in runs:
        _only_vocabulary(run.input)
        _only_vocabulary(run.output)


class _Later(BaseModel):
    count: int


def test_a_field_of_a_type_that_cannot_be_marked_fails_loudly() -> None:
    with pytest.raises(TypeError, match="_Later.count"):
        filled(_Later, lambda path: path)


def test_every_string_of_a_nested_model_is_marked() -> None:
    result = filled(DocumentExtraction, lambda path: f"mark:{path}")

    assert result["document_number"] == "mark:DocumentExtraction.document_number"
    assert result["job_reference"] == "mark:DocumentExtraction.job_reference"
    assert result["line_items"][0]["description"] == (
        "mark:DocumentExtraction.line_items.description"
    )
