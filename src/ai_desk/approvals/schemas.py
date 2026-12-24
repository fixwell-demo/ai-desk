"""What the signed endpoints take and give. The files in contracts/ describe the same."""

import unicodedata
from collections.abc import Callable
from datetime import UTC, date
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AnyUrl,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    UrlConstraints,
    field_validator,
    model_validator,
)

from ai_desk.models import ApprovalItem
from ai_desk.triage.schemas import Action, Category, Channel, Urgency
from ai_desk.triage.service import has_unstorable_text

Service = Literal["plumbing", "electrical", "cleaning", "appliance-repair", "other"]
ItemStatus = Literal["pending", "approved", "rejected"]
Source = Literal["automation", "ops-app", "seed"]


def _storable(value: object) -> object:
    # Checked before anything runs: what cannot be stored would be paid for and lost.
    if isinstance(value, str) and has_unstorable_text(value):
        raise ValueError("text must not contain NUL or surrogate characters")
    return value


# Characters that show nothing although Unicode counts them as letters or symbols: the Hangul
# fillers and the empty braille pattern.
_BLANK = frozenset("\u115f\u1160\u3164\uffa0\u2800")


def has_visible_text(text: str) -> bool:
    """Whether there is more than white space, controls, format characters and marks."""
    return any(unicodedata.category(c)[0] not in "CMZ" and c not in _BLANK for c in text)


def _visible(value: str | None) -> str | None:
    if value is not None and not has_visible_text(value):
        raise ValueError("text must have something to read")
    return value


def _same_type(expected: type) -> Callable[[object], object]:
    # A Literal compares by equality even when strict: 1 would pass for true, and 1.0 for 1.
    def check(value: object) -> object:
        if type(value) is not expected:
            raise ValueError("wrong type")
        return value

    return check


class EventData(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    inquiry_id: Annotated[int, Field(ge=1)]
    name: Annotated[str, StringConstraints(min_length=1, max_length=120)]
    email: Annotated[EmailStr, Field(max_length=254)]
    phone: Annotated[str, StringConstraints(max_length=40)] | None = None
    service: Service
    # Stripped as the triaged inquiry is, so that a blank message is refused here.
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    preferred_date: date | None = None
    postcode: Annotated[str, StringConstraints(max_length=16)] | None = None
    consent: Annotated[Literal[True], BeforeValidator(_same_type(bool))]
    page_url: Annotated[AnyUrl, UrlConstraints(max_length=300)] | None = None

    _text = field_validator("*")(_storable)


class InquiryCreated(BaseModel):
    """The `inquiry.created` event, as contracts/inquiry.created.json defines it."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    type: Literal["inquiry.created"]
    version: Annotated[Literal[1], BeforeValidator(_same_type(int))]
    occurred_at: AwareDatetime
    source: Literal["website"]
    data: EventData


class TriageLabels(BaseModel):
    category: Category
    urgency: Urgency
    needs_human: bool
    suggested_action: Action
    summary: str


class IntakeResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval_id: UUID
    run_id: UUID
    # Always "pending": a redelivery gets the first answer again, even after a decision.
    status: Literal["pending"]
    triage: TriageLabels
    customer_on_file: bool
    injection_markers: list[str]

    @classmethod
    def of(cls, item: ApprovalItem) -> Self:
        return cls.model_validate(
            {
                "approval_id": item.id,
                "run_id": item.triage_run_id,
                "status": "pending",
                "triage": item.result,
                "customer_on_file": item.result["customer_on_file"],
                "injection_markers": item.injection_markers,
            }
        )


class StoredInquiry(BaseModel):
    """The inquiry as staff need it: unmasked."""

    channel: Channel
    name: str | None
    email: str | None
    phone: str | None
    service: Service | None
    message: str
    postcode: str | None
    preferred_date: date | None


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    created_at: AwareDatetime
    status: ItemStatus
    source: Source
    inquiry: StoredInquiry
    triage: TriageLabels
    customer_on_file: bool
    draft_reply: str
    sender_verified: bool
    injection_markers: list[str]
    decided_at: AwareDatetime | None
    decided_by: str | None
    decision_note: str | None
    final_reply: str | None

    @classmethod
    def of(cls, row: ApprovalItem) -> Self:
        fields = {name: getattr(row, name) for name in cls.model_fields if hasattr(row, name)}
        # In UTC whatever the database session's zone.
        for name in ("created_at", "decided_at"):
            if fields[name] is not None:
                fields[name] = fields[name].astimezone(UTC)
        return cls.model_validate(
            fields | {"triage": row.result, "customer_on_file": row.result["customer_on_file"]}
        )


class ItemPage(BaseModel):
    items: list[Item]
    next_cursor: str | None


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: UUID
    decision: Literal["approve", "reject"]
    decided_by: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
    ]
    final_reply: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
        | None
    ) = None
    note: Annotated[str, StringConstraints(min_length=1, max_length=1000)] | None = None

    _text = field_validator("*")(_storable)
    _read = field_validator("decided_by", "final_reply", "note")(_visible)

    @model_validator(mode="after")
    def _nothing_approved_when_rejecting(self) -> Self:
        if self.decision == "reject" and self.final_reply is not None:
            raise ValueError("a rejected draft has no final reply")
        return self
