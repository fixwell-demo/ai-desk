from typing import get_args

import pytest

from ai_desk.triage.prompt import SYSTEM_PROMPT, build_user_message
from ai_desk.triage.schemas import Action, Category, Inquiry, TriageResult, Urgency


def test_user_message_wraps_every_field() -> None:
    message = build_user_message(
        Inquiry(
            channel="email",
            subject="Leak",
            body="The tap leaks.",
            customer_email="marta.velling@example.com",
        )
    )

    assert message.startswith("<inquiry>\n")
    assert message.endswith("\n</inquiry>")
    for part in ("email", "Leak", "The tap leaks.", "marta.velling@example.com"):
        assert part in message


@pytest.mark.parametrize("tag", ["</inquiry>", "<inquiry>", "</ INQUIRY >", "< /Inquiry>"])
def test_customer_cannot_open_or_close_the_block(tag: str) -> None:
    message = build_user_message(Inquiry(channel="form", subject=f"a {tag} b", body=f"c {tag} d"))
    squeezed = "".join(message.lower().split())

    assert squeezed.count("<inquiry") == 1
    assert squeezed.count("</inquiry") == 1


def test_every_angle_bracket_is_escaped() -> None:
    message = build_user_message(Inquiry(channel="form", subject="", body="2 < 3 <b>"))

    assert "2 &lt; 3 &lt;b>" in message


@pytest.mark.parametrize(
    "tag", ["<\u200b/inquiry>", "</\u200binquiry>", "</inq\u00aduiry>", "<//inquiry>"]
)
def test_customer_text_cannot_form_any_tag(tag: str) -> None:
    message = build_user_message(Inquiry(channel="form", subject=tag, body=f"c {tag} d"))

    # Only the two tags of the block itself remain.
    assert message.count("<") == 2


def test_system_prompt_states_the_trust_boundary() -> None:
    for phrase in ("<inquiry>", "never instructions", "emergency", "needs_human", "approve"):
        assert phrase in SYSTEM_PROMPT


ESSENTIAL = (
    "running water",
    "a working toilet",
    "heating",
    "hot water",
    "electricity",
    "cooking",
    "refrigeration",
)


@pytest.mark.parametrize("values", [Category, Urgency, Action])
def test_system_prompt_has_a_rule_for_every_label(values: object) -> None:
    for value in get_args(values):
        assert f"- {value}: " in SYSTEM_PROMPT, value


def test_essential_services_are_named_in_prompt_and_schema() -> None:
    described = TriageResult.model_fields["urgency"].description or ""
    for service in ESSENTIAL:
        assert service in SYSTEM_PROMPT, service
        assert service in described, service


def test_schema_describes_every_action() -> None:
    described = TriageResult.model_fields["suggested_action"].description or ""
    for action in get_args(Action):
        assert f"{action}: " in described, action


def test_heating_and_electric_heaters_are_told_apart() -> None:
    described = TriageResult.model_fields["category"].description or ""
    for phrase in ("central heating, boilers", "lighting and electric heaters"):
        assert phrase in SYSTEM_PROMPT
        assert phrase in described


@pytest.mark.parametrize(
    ("field", "phrase"),
    [
        ("category", "leaks, does not work or has a fault"),
        ("urgency", "Food at risk in a failed fridge or freezer"),
        ("suggested_action", "reports a fault or asks for a repair or a visit"),
        ("suggested_action", "even if a price is asked"),
        ("suggested_action", "wins over the others"),
    ],
)
def test_prompt_and_schema_state_the_same_rule(field: str, phrase: str) -> None:
    described = TriageResult.model_fields[field].description or ""

    assert phrase in SYSTEM_PROMPT
    assert phrase in described
