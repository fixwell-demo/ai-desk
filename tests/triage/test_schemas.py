import pytest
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
