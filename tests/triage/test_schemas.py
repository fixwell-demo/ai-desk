import json

import pytest
from anthropic import transform_schema
from pydantic import ValidationError

from ai_desk.triage.schemas import Inquiry, TriageResult


def test_inquiry_defaults_and_stripping() -> None:
    inquiry = Inquiry(channel="voice", subject="", body="  dripping tap  ")

    assert inquiry.body == "dripping tap"
    assert inquiry.customer_email is None


@pytest.mark.parametrize("body", ["x", "x" * 2000])
def test_inquiry_body_bounds_accepted(body: str) -> None:
    assert Inquiry(channel="form", subject="s" * 200, body=body).body == body


@pytest.mark.parametrize(
    "overrides",
    [
        {"body": ""},
        {"body": "   "},
        {"body": "x" * 2001},
        {"subject": "s" * 201},
        {"channel": "fax"},
        {"customer_email": "not-an-address"},
        {"priority": "high"},
    ],
)
def test_inquiry_rejects(overrides: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        Inquiry.model_validate({"channel": "form", "subject": "", "body": "hello", **overrides})


def test_triage_result_requires_every_field_and_no_more() -> None:
    fields = set(TriageResult.model_fields)

    assert TriageResult.model_json_schema()["required"] == list(TriageResult.model_fields)
    assert fields == {
        "category",
        "urgency",
        "needs_human",
        "suggested_action",
        "summary",
        "draft_reply",
    }
    assert TriageResult.model_config.get("extra") == "forbid"
    assert all(field.description for field in TriageResult.model_fields.values())


ANSWER = {
    "category": "plumbing",
    "urgency": "routine",
    "needs_human": False,
    "suggested_action": "book_visit",
    "summary": "A tap drips.",
    "draft_reply": "Thank you.",
}


@pytest.mark.parametrize(("field", "longest"), [("summary", 500), ("draft_reply", 2000)])
def test_the_answer_is_bounded(field: str, longest: int) -> None:
    TriageResult.model_validate_json(json.dumps(ANSWER | {field: "x" * longest}))

    with pytest.raises(ValidationError):
        TriageResult.model_validate_json(json.dumps(ANSWER | {field: "x" * (longest + 1)}))


@pytest.mark.parametrize("value", ["false", "no", "true", 0, 1])
def test_needs_human_is_a_boolean_and_nothing_else(value: object) -> None:
    with pytest.raises(ValidationError):
        TriageResult.model_validate_json(json.dumps(ANSWER | {"needs_human": value}))


def test_the_limits_reach_the_api_as_descriptions() -> None:
    """Structured output has no string lengths: the SDK words them, and Pydantic holds them."""
    properties = transform_schema(TriageResult)["properties"]

    assert properties["needs_human"]["type"] == "boolean"
    for field, longest in (("summary", 500), ("draft_reply", 2000)):
        assert "maxLength" not in properties[field]
        assert f"maxLength: {longest}" in properties[field]["description"]
