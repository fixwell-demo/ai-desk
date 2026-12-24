import asyncio
import base64
import json
from decimal import Decimal
from typing import Any

import pytest
from claude_replay import CASSETTE_DIR, replay_client
from documents_support import (
    ANSWER,
    answering,
    cassette,
    counted,
    make_jpeg,
    make_pdf,
    make_png,
)
from pydantic import ValidationError

from ai_desk.documents.extract import (
    MAX_TOKENS,
    SYSTEM,
    SYSTEM_PROMPT,
    USER_TEXT,
    ExtractionOutcome,
    extraction_reservation_usd,
    run_extraction,
)
from ai_desk.documents.files import inspect_file
from ai_desk.documents.schemas import DocumentExtraction
from ai_desk.replay import ReplayTransport

MODEL = "claude-haiku-5-5"


def extract(
    interactions: list[dict[str, Any]], data: bytes | None = None
) -> tuple[ExtractionOutcome, list[dict[str, Any]]]:
    transport = ReplayTransport(interactions)
    document = inspect_file(data or make_png())
    outcome = asyncio.run(run_extraction(replay_client(transport), document, model=MODEL))
    assert transport.violations == []
    return outcome, transport.requests


@pytest.mark.parametrize(
    ("data", "block_type", "media_type"),
    [
        (make_png(), "image", "image/png"),
        (make_jpeg(), "image", "image/jpeg"),
        (make_pdf(2), "document", "application/pdf"),
    ],
    ids=["png", "jpeg", "pdf"],
)
def test_request(data: bytes, block_type: str, media_type: str) -> None:
    _, [counting, request] = extract(cassette("extraction_ok"), data)

    # What is counted is what is paid for, but for the output cap the endpoint does not take.
    assert set(counting) == set(request) - {"max_tokens"}
    for key in counting:
        assert json.dumps(counting[key]) == json.dumps(request[key])

    [message] = request["messages"]
    assert message["role"] == "user"
    assert message["content"] == [
        {
            "type": block_type,
            "source": {
                "type": "base64",
                "media_type": media_type,
                "data": base64.standard_b64encode(data).decode(),
            },
        },
        {"type": "text", "text": USER_TEXT},
    ]
    assert request["system"] == SYSTEM
    assert request["system"][0]["text"] == SYSTEM_PROMPT
    assert request["model"] == MODEL
    assert request["max_tokens"] == MAX_TOKENS
    assert request["output_config"]["effort"] == "low"
    assert request["output_config"]["format"]["type"] == "json_schema"
    assert set(request) == {"model", "max_tokens", "system", "messages", "output_config"}


def test_schema_stays_within_the_limits_of_structured_outputs() -> None:
    _, [_, request] = extract(cassette("extraction_ok"))
    schema = request["output_config"]["format"]["schema"]
    objects = [schema, *schema["$defs"].values()]

    # Every property required: an optional one can be skipped, and counts toward a limit.
    for item in objects:
        assert set(item["required"]) == set(item["properties"])
        assert item["additionalProperties"] is False
    unions = [p for item in objects for p in item["properties"].values() if "anyOf" in p]
    assert len(unions) <= 16
    assert all("description" in p for item in objects for p in item["properties"].values())


def test_ok() -> None:
    outcome, _ = extract(cassette("extraction_ok"))

    assert (outcome.status, outcome.error_code, outcome.model) == ("ok", None, MODEL)
    assert outcome.result == DocumentExtraction.model_validate(ANSWER)
    assert (outcome.usage.input_tokens, outcome.usage.output_tokens) == (1900, 420)
    assert outcome.cost_usd == Decimal("0.000400")
    assert outcome.unmetered_attempts == 0
    assert outcome.latency_ms >= 0


def test_a_capital_in_an_enum_value_is_accepted() -> None:
    # Structured outputs do not guarantee the capitalisation of enum values.
    outcome, _ = extract(answering(json.dumps(ANSWER | {"document_type": "Invoice"})))

    assert outcome.result is not None
    assert outcome.result.document_type == "invoice"


LINE = ANSWER["line_items"][0]


@pytest.mark.parametrize(
    "answer",
    [
        ANSWER | {"document_type": "contract"},
        ANSWER | {"total": "12,50"},
        ANSWER | {"total": "١٢"},
        ANSWER | {"total": "1234567890"},
        ANSWER | {"total": 12.5},
        ANSWER | {"currency": "usd"},
        ANSWER | {"issue_date": "02/12/2026"},
        ANSWER | {"issue_date": 1764633600},
        ANSWER | {"line_items": [LINE] * 31},
        ANSWER | {"line_items": [LINE | {"extra": 1}]},
        ANSWER | {"vendor_name": "a" * 121},
        ANSWER | {"notes": "a" * 501},
        ANSWER | {"unreadable": ["x"] * 21},
        ANSWER | {"approve_payment": True},
        {key: value for key, value in ANSWER.items() if key != "total"},
    ],
)
def test_answers_the_schema_refuses(answer: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        DocumentExtraction.model_validate_json(json.dumps(answer))

    outcome, _ = extract(answering(json.dumps(answer)))

    assert (outcome.status, outcome.error_code, outcome.result) == ("error", "invalid_output", None)
    assert outcome.cost_usd == Decimal("0.000400")


@pytest.mark.parametrize(
    ("name", "status", "error_code"),
    [
        ("extraction_refusal", "refused", "refusal"),
        ("extraction_max_tokens", "error", "max_tokens"),
        ("schema_failed", "error", "schema_failed"),
        ("null_content", "error", "invalid_output"),
        ("no_usage", "error", "invalid_output"),
        ("null_counts", "error", "invalid_output"),
        ("server_error", "error", "api_error"),
        ("overloaded", "error", "api_error"),
        ("rate_limited", "error", "rate_limited"),
        ("timeout", "error", "timeout"),
    ],
)
def test_outcomes_without_a_result(name: str, status: str, error_code: str) -> None:
    outcome, _ = extract(cassette(name)[:2])

    assert (outcome.status, outcome.error_code, outcome.result) == (status, error_code, None)


@pytest.mark.parametrize("name", ["timeout", "no_usage"])
def test_an_attempt_without_usage_is_charged_at_its_worst(name: str) -> None:
    outcome, _ = extract(cassette(name)[:2], make_pdf(3))

    assert outcome.unmetered_attempts == 1
    assert outcome.cost_usd == extraction_reservation_usd(MODEL, 3)


def test_a_status_error_is_not_charged() -> None:
    outcome, _ = extract(cassette("server_error")[:2])

    assert outcome.cost_usd == 0


def with_count(count: dict[str, Any]) -> list[dict[str, Any]]:
    return [count, cassette("extraction_ok")[1]]


@pytest.mark.parametrize(("data", "allowance"), [(make_png(), 10_000), (make_pdf(5), 42_000)])
def test_a_count_within_the_allowance_is_paid_for(data: bytes, allowance: int) -> None:
    outcome, requests = extract(with_count(counted(allowance)), data)

    assert (outcome.status, outcome.sent, len(requests)) == ("ok", True, 2)


@pytest.mark.parametrize(("data", "tokens"), [(make_png(), 10_001), (make_pdf(5), 270_000)])
def test_a_count_over_the_allowance_stops_the_run(data: bytes, tokens: int) -> None:
    outcome, requests = extract(with_count(counted(tokens)), data)

    assert (outcome.status, outcome.error_code, outcome.sent) == ("error", "too_many_tokens", False)
    assert (outcome.cost_usd, outcome.unmetered_attempts, len(requests)) == (0, 0, 1)


def refusal_to_count(status: int, kind: str) -> dict[str, Any]:
    body = {"type": "error", "error": {"type": kind, "message": "no"}}
    return {"count_tokens": True, "response": {"status": status, "body": body}}


@pytest.mark.parametrize(
    ("count", "error_code"),
    [
        (refusal_to_count(500, "api_error"), "api_error"),
        (refusal_to_count(400, "invalid_request_error"), "api_error"),
        (refusal_to_count(429, "rate_limit_error"), "rate_limited"),
        ({"count_tokens": True, "timeout": True}, "timeout"),
        (counted(None), "api_error"),
        (counted("12"), "api_error"),
        (counted(0), "api_error"),
        (counted(-1), "api_error"),
        (counted(1.5), "api_error"),
        (counted(True), "api_error"),
        ({"count_tokens": True, "response": {"status": 200, "body": []}}, "api_error"),
    ],
)
def test_no_paid_call_without_a_count(count: dict[str, Any], error_code: str) -> None:
    outcome, requests = extract(with_count(count))

    assert (outcome.status, outcome.error_code, outcome.sent) == ("error", error_code, False)
    assert (outcome.cost_usd, len(requests)) == (0, 1)


def test_reservation() -> None:
    # 2000 overhead + 8000 a page, at 0.10 a million; 4096 output tokens at 0.50.
    assert extraction_reservation_usd(MODEL, 1) == Decimal("0.003048")
    assert extraction_reservation_usd(MODEL, 5) == Decimal("0.006248")


def test_extraction_cassettes_are_marked_as_hand_written_and_hold_no_headers() -> None:
    files = sorted((CASSETTE_DIR / "documents").glob("*.json"))

    assert [path.stem for path in files] == [
        "extraction_max_tokens",
        "extraction_ok",
        "extraction_refusal",
    ]
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["recorded"] is False
        count, paid = data["interactions"]
        assert set(count) == {"count_tokens", "response"} and set(paid) == {"response"}
        assert all(set(item["response"]) == {"status", "body"} for item in data["interactions"])
