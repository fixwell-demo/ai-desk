"""Arithmetic and plausibility checks on an extraction, computed by the server."""

from collections.abc import Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel

from ai_desk.documents.schemas import DocumentExtraction, LineItem

CURRENCIES = frozenset({"USD", "EUR", "GBP", "CAD", "AUD", "CHF", "RON"})
# Allows for how a seller rounds a quantity times a price.
TOLERANCE = Decimal("0.01")
EARLIEST_DATE = date(2000, 1, 1)


class Check(BaseModel):
    name: str
    # None: a value it needs is missing.
    passed: bool | None
    detail: str


def _lines_sum(result: DocumentExtraction) -> Check:
    name = "lines_sum_to_subtotal"
    amounts = [Decimal(line.amount) for line in result.line_items if line.amount is not None]
    if result.subtotal is None or not amounts or len(amounts) < len(result.line_items):
        return Check(name=name, passed=None, detail="A line amount or the subtotal is missing.")
    total = sum(amounts, Decimal(0))
    passed = abs(total - Decimal(result.subtotal)) <= TOLERANCE
    return Check(
        name=name,
        passed=passed,
        detail=f"The lines add up to {total}; the subtotal is {result.subtotal}.",
    )


def _line_amounts(lines: Sequence[LineItem]) -> Check:
    name = "line_amounts"
    wrong: list[str] = []
    missing = not lines
    for number, line in enumerate(lines, start=1):
        if line.quantity is None or line.unit_price is None or line.amount is None:
            missing = True
        else:
            exact = Decimal(line.quantity) * Decimal(line.unit_price)
            due = exact.quantize(TOLERANCE, rounding=ROUND_HALF_UP)
            if abs(due - Decimal(line.amount)) > TOLERANCE:
                wrong.append(str(number))
    if wrong:
        detail = f"Quantity times unit price differs from the amount in line {', '.join(wrong)}."
        return Check(name=name, passed=False, detail=detail)
    if missing:
        detail = "A quantity, unit price or amount is missing."
        return Check(name=name, passed=None, detail=detail)
    return Check(name=name, passed=True, detail="Every line's amount is quantity times unit price.")


def _total(result: DocumentExtraction) -> Check:
    name = "total_adds_up"
    if result.subtotal is None or result.tax is None or result.total is None:
        return Check(name=name, passed=None, detail="Subtotal, tax or total is missing.")
    expected = Decimal(result.subtotal) + Decimal(result.tax)
    return Check(
        name=name,
        passed=expected == Decimal(result.total),
        detail=f"Subtotal plus tax is {expected}; the printed total is {result.total}.",
    )


def _due_date(result: DocumentExtraction) -> Check:
    name = "due_after_issue"
    if result.issue_date is None or result.due_date is None:
        return Check(name=name, passed=None, detail="The issue date or the due date is missing.")
    return Check(
        name=name,
        passed=result.due_date >= result.issue_date,
        detail=f"Issued {result.issue_date}, due {result.due_date}.",
    )


def _issue_date(result: DocumentExtraction, today: date) -> Check:
    name = "issue_date_plausible"
    if result.issue_date is None:
        return Check(name=name, passed=None, detail="The issue date is missing.")
    return Check(
        name=name,
        passed=EARLIEST_DATE <= result.issue_date <= today,
        detail=f"Issued {result.issue_date}; expected between {EARLIEST_DATE} and today.",
    )


def _currency(result: DocumentExtraction) -> Check:
    name = "currency_known"
    if result.currency is None:
        return Check(name=name, passed=None, detail="No currency was found.")
    known = result.currency in CURRENCIES
    return Check(
        name=name,
        passed=known,
        detail=f"{result.currency} is {'' if known else 'not '}a currency this demo knows.",
    )


def run_checks(result: DocumentExtraction, *, today: date) -> list[Check]:
    return [
        _lines_sum(result),
        _line_amounts(result.line_items),
        _total(result),
        _due_date(result),
        _issue_date(result, today),
        _currency(result),
    ]
