import time

import pytest

from ai_desk.triage.masking import mask_inquiry, mask_text
from ai_desk.triage.schemas import Inquiry


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("jane.doe@example.com", "j***@example.com"),
        ("Write to a+tag@mail.example.com.", "Write to a***@mail.example.com."),
        ("<o'brien@example.com>", "<o***@example.com>"),
        ("x@example.com and y@example.com", "x***@example.com and y***@example.com"),
        ("jane.doe @example.com", "j***@example.com"),
        ("jane.doe@ example.com", "j***@example.com"),
        ("jane.doe @ example.com", "j***@example.com"),
    ],
)
def test_emails(text: str, masked: str) -> None:
    assert mask_text(text) == masked


@pytest.mark.parametrize(
    "phone",
    [
        "555-0142",
        "555 0142",
        "555.0142",
        "5550142",
        "(555) 0142",
        "(555)010-0142",
        "555-010-0142",
        "+1 555 0142",
        "+1 (555) 010-0142",
        "+15550100142",
        "+44 20 7946 0942",
        "020 7946 0942",
        "07700 900142",
        "555\u20110142",
        "555  0142",
        "555--0142",
        "555\t0142",
        "555\n0142",
        "555\u22120142",
    ],
)
def test_phone_numbers(phone: str) -> None:
    assert mask_text(f"Call {phone}, please") == "Call ***-**42, please"


@pytest.mark.parametrize(
    "text",
    [
        "It costs USD 450 and was fitted in 2026.",
        "USD 90 to 450, or $1200",
        "A budget of USD 100-1500 or $250 2000",
        "27 Millpond Lane, flat 3, floor 12",
        "Booked for 2027-01-05, or 05/01/2027, or 05-01-2027 at 14:30",
        "The years 2025-2026 and 100000 litres",
        "Monday 28 December, 9 to 11",
    ],
)
def test_plain_numbers_are_left_alone(text: str) -> None:
    assert mask_text(text) == text


@pytest.mark.parametrize("text", ["j***@example.com", "***-**42", "***@example.com"])
def test_already_masked_text_is_unchanged(text: str) -> None:
    assert mask_text(text) == text
    assert mask_text(mask_text(text)) == text


def test_currency_marker_does_not_reach_across_a_line() -> None:
    assert mask_text("USD\n555-0142") == "USD\n***-**42"


@pytest.mark.parametrize(
    "text",
    [
        "a" * 100_000 + " " + "1 " * 10_000,
        "a " * 50_000 + " " * 50_000 + "@",
        "12  " * 25_000,
        "+" + " " * 100_000,
    ],
    ids=["letters", "spaces", "digit-pairs", "plus"],
)
def test_long_text_without_matches_is_quick(text: str) -> None:
    started = time.perf_counter()

    assert mask_text(text) == text
    assert time.perf_counter() - started < 1.0


def test_mask_inquiry() -> None:
    inquiry = Inquiry(
        channel="email",
        subject="Ring 555-0142",
        body="Or write to jane@example.com.",
        customer_email="jane@example.com",
    )

    assert mask_inquiry(inquiry) == {
        "channel": "email",
        "subject": "Ring ***-**42",
        "body": "Or write to j***@example.com.",
        "customer_email": "j***@example.com",
    }


def test_mask_inquiry_without_email() -> None:
    inquiry = Inquiry(channel="form", subject="", body="Hello")

    assert mask_inquiry(inquiry)["customer_email"] is None
