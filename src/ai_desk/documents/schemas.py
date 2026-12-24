"""What is read from a document. The same model shapes the request and checks the answer."""

import re
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints

DocumentType = Literal["invoice", "receipt", "job_sheet", "other"]

# [0-9] and not \d, which also matches the digits of other scripts.
Amount = Annotated[str, StringConstraints(pattern=r"^-?[0-9]{1,9}(\.[0-9]{1,2})?$")]
# Weighed and metered goods are priced and counted finer than money is paid.
Precise = Annotated[str, StringConstraints(pattern=r"^-?[0-9]{1,9}(\.[0-9]{1,4})?$")]
Name = Annotated[str, StringConstraints(max_length=120)]
CurrencyCode = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]

_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
AS_PRINTED = (
    "as printed, without currency symbol or thousands separators, with a dot before the decimals"
)


def _lower(value: object) -> object:
    # Structured outputs do not guarantee the capitalisation of enum values.
    return value.lower() if isinstance(value, str) else value


def _iso_date(value: object) -> object:
    # Left to itself the model would also read a number, or a string of one, as a timestamp.
    if isinstance(value, date) or (isinstance(value, str) and _ISO_DATE.fullmatch(value)):
        return value
    raise ValueError("a date is written YYYY-MM-DD")


IsoDate = Annotated[date, BeforeValidator(_iso_date)]


# Every field is required and may be null: an optional one can be skipped by the model.
class LineItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: Annotated[str, StringConstraints(max_length=200)] = Field(
        description="The line's text, copied as printed."
    )
    quantity: Precise | None = Field(description=f"Quantity {AS_PRINTED}, or null.")
    unit_price: Precise | None = Field(description=f"Price of one unit {AS_PRINTED}, or null.")
    amount: Amount | None = Field(description=f"Total of the line {AS_PRINTED}, or null.")


class DocumentExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_type: Annotated[DocumentType, BeforeValidator(_lower)] = Field(
        description="What kind of document this is."
    )
    vendor_name: Name | None = Field(description="Who issued the document, or null.")
    document_number: Name | None = Field(description="Its invoice or receipt number, or null.")
    customer_name: Name | None = Field(description="Who it is addressed to, or null.")
    job_reference: Name | None = Field(description="Job reference printed on it, or null.")
    issue_date: IsoDate | None = Field(description="Date of issue as YYYY-MM-DD, or null.")
    due_date: IsoDate | None = Field(description="Date payment is due as YYYY-MM-DD, or null.")
    currency: CurrencyCode | None = Field(description="ISO 4217 code such as USD, or null.")
    subtotal: Amount | None = Field(description=f"Sum before tax {AS_PRINTED}, or null.")
    tax: Amount | None = Field(description=f"Tax {AS_PRINTED}, or null.")
    total: Amount | None = Field(
        description=f"Total {AS_PRINTED}, even when it does not add up, or null."
    )
    line_items: list[LineItem] = Field(
        max_length=30, description="The lines of the document, in order; at most 30."
    )
    notes: Annotated[str, StringConstraints(max_length=500)] | None = Field(
        description="Printed remarks such as payment terms, at most 500 characters, or null."
    )
    unreadable: list[Annotated[str, StringConstraints(max_length=60)]] = Field(
        max_length=20, description="Names of fields that are printed but cannot be read for sure."
    )
