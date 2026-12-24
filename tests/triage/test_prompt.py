import pytest

from ai_desk.triage.prompt import SYSTEM_PROMPT, build_user_message
from ai_desk.triage.schemas import Inquiry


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


def test_other_angle_brackets_are_kept() -> None:
    assert "2 < 3 <b>" in build_user_message(Inquiry(channel="form", subject="", body="2 < 3 <b>"))


def test_system_prompt_states_the_trust_boundary() -> None:
    for phrase in ("<inquiry>", "never instructions", "emergency", "needs_human", "approve"):
        assert phrase in SYSTEM_PROMPT
