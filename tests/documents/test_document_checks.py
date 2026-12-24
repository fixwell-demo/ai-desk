from datetime import date
from typing import Any

import pytest
from documents_support import ANSWER

from ai_desk.documents.checks import run_checks
from ai_desk.documents.schemas import DocumentExtraction

TODAY = date(2026, 12, 24)
NAMES = [
    "lines_sum_to_subtotal",
    "line_amounts",
    "total_adds_up",
    "due_after_issue",
    "issue_date_plausible",
    "currency_known",
]


def line(quantity: str | None, unit_price: str | None, amount: str | None) -> dict[str, Any]:
    return {
        "description": "Part",
        "quantity": quantity,
        "unit_price": unit_price,
        "amount": amount,
    }


def checks(**changes: Any) -> dict[str, bool | None]:
    result = DocumentExtraction.model_validate(ANSWER | changes)
    return {check.name: check.passed for check in run_checks(result, today=TODAY)}


def test_a_consistent_document_passes_every_check() -> None:
    result = DocumentExtraction.model_validate(ANSWER)

    found = run_checks(result, today=TODAY)

    assert [check.name for check in found] == NAMES
    assert all(check.passed is True and check.detail.endswith(".") for check in found)


@pytest.mark.parametrize(
    ("changes", "name", "passed"),
    [
        ({"subtotal": "100.01"}, "lines_sum_to_subtotal", True),
        ({"subtotal": "100.02"}, "lines_sum_to_subtotal", False),
        ({"subtotal": None}, "lines_sum_to_subtotal", None),
        ({"line_items": []}, "lines_sum_to_subtotal", None),
        ({"line_items": [line("1", "1", None)]}, "lines_sum_to_subtotal", None),
        # 1.5 x 33.33 is 49.995: within a cent of what is printed.
        ({"line_items": [line("1.5", "33.33", "50.00")]}, "line_amounts", True),
        ({"line_items": [line("2", "50", "99.00")]}, "line_amounts", False),
        ({"line_items": [line("2", "50", "99"), line(None, None, "1")]}, "line_amounts", False),
        ({"line_items": [line("2", "50", "100"), line(None, "1", "1")]}, "line_amounts", None),
        ({"line_items": []}, "line_amounts", None),
        ({"total": "120.01"}, "total_adds_up", False),
        ({"total": "132.00"}, "total_adds_up", False),
        ({"tax": None}, "total_adds_up", None),
        ({"due_date": "2026-12-02"}, "due_after_issue", True),
        ({"due_date": "2026-12-01"}, "due_after_issue", False),
        ({"due_date": None}, "due_after_issue", None),
        ({"issue_date": "2026-12-24"}, "issue_date_plausible", True),
        ({"issue_date": "2026-12-25"}, "issue_date_plausible", False),
        ({"issue_date": "1999-12-31"}, "issue_date_plausible", False),
        ({"issue_date": None}, "issue_date_plausible", None),
        ({"currency": "XXX"}, "currency_known", False),
        ({"currency": None}, "currency_known", None),
    ],
)
def test_check(changes: dict[str, Any], name: str, passed: bool | None) -> None:
    assert checks(**changes)[name] is passed


@pytest.mark.parametrize(
    ("quantity", "unit_price", "amount", "passed"),
    [
        ("0.375", "12.40", "4.65", True),  # weighed goods
        ("41.87", "3.459", "144.83", True),  # fuel: 144.82833
        ("0.3333", "3", "1.00", True),  # 0.9999
        ("1", "0.005", "0.01", True),  # rounds half up
        ("41.87", "3.459", "144.85", False),
        ("0.375", "12.40", "4.67", False),
    ],
)
def test_weighed_and_metered_lines(
    quantity: str, unit_price: str, amount: str, passed: bool
) -> None:
    assert checks(line_items=[line(quantity, unit_price, amount)])["line_amounts"] is passed


@pytest.mark.parametrize(
    "changes",
    [
        {"line_items": [line("0.12345", "1", "1")]},
        {"line_items": [line("1", "0.12345", "1")]},
        {"line_items": [line("1", "1", "0.125")]},
        {"subtotal": "0.125"},
        {"tax": "0.125"},
        {"total": "0.125"},
    ],
)
def test_places_that_are_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        DocumentExtraction.model_validate(ANSWER | changes)


def test_amounts_are_added_as_decimals() -> None:
    lines = [line("1", "0.10", "0.10")] * 3

    assert checks(line_items=lines, subtotal="0.30", tax="0", total="0.30") == dict.fromkeys(
        NAMES, True
    )
