"""The public view of the queue.

Text is shown for the bundled examples only, masked. A real submission can hold a street
address, another person's name or abuse, which masking contact details does not cover.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from typing import Any

from ai_desk.models import ApprovalItem
from ai_desk.triage.masking import mask_text

PAGE_SIZE = 30

_WORD = re.compile(r"[^\W\d_]+(?:['’-][^\W\d_]+)*")
_SOURCES = {
    "seed": "Example",
    "automation": "From the website automation",
    "ops-app": "From the operations app",
}
_WHEN = "%d %b %Y, %H:%M UTC"


@dataclass(frozen=True)
class Card:
    """What is shown of any item: nothing a customer, the model or staff wrote."""

    status: str
    source: str
    created_at: str
    labels: dict[str, str]
    markers: list[str]
    sender_verified: bool
    decided_at: str | None
    decided_by: str | None


@dataclass(frozen=True)
class ExampleCard(Card):
    """A seeded example, which is made up here and so shown in full, masked."""

    sender: str
    email: str | None
    message: str
    draft_reply: str
    note: str | None
    # Only when it is not the draft.
    approved_text: str | None


def _initials(name: str) -> str:
    return " ".join(f"{word[0].upper()}." for word in _WORD.findall(name))


def _mask_address(email: str) -> str:
    local, _, domain = email.rpartition("@")
    return f"{local[:1]}***@{domain}"


def _masker(inquiry: dict[str, Any]) -> Callable[[str | None], str | None]:
    """Masks a free text of one item: contact details by shape, and what the item knows.

    The names, phone number and postcode of the customer are also looked for as they are,
    since a first name or a postcode has no shape to find it by.
    """
    email = inquiry.get("email")
    private = [value for key in ("phone", "postcode") if (value := inquiry.get(key))]
    # Single letters would take every "a" with them.
    words = [w for w in _WORD.findall(inquiry.get("name") or "") if len(w) > 1]

    def mask(text: str | None) -> str | None:
        if text is None:
            return None
        if isinstance(email, str) and email:
            masked = _mask_address(email)
            text = re.sub(re.escape(email), lambda _: masked, text, flags=re.I)
        text = mask_text(text)
        for value in private:
            text = re.sub(re.escape(value), "[removed]", text, flags=re.I)
        for word in words:
            # Not before "***": that is the masked address, which keeps its first letter.
            pattern = rf"(?<!\w){re.escape(word)}(?![\w*])"
            text = re.sub(pattern, f"{word[0].upper()}.", text, flags=re.I)
        return text

    return mask


def card(item: ApprovalItem) -> Card:
    decided_at = item.decided_at
    shown = Card(
        status=item.status,
        source=_SOURCES.get(item.source, item.source),
        created_at=item.created_at.astimezone(UTC).strftime(_WHEN),
        labels={
            "Category": item.result["category"].replace("_", " "),
            "Urgency": item.result["urgency"],
            "Needs a person": "yes" if item.result["needs_human"] else "no",
            "Action": item.result["suggested_action"].replace("_", " "),
        },
        markers=[marker.replace("_", " ") for marker in item.injection_markers],
        sender_verified=item.sender_verified,
        decided_at=decided_at.astimezone(UTC).strftime(_WHEN) if decided_at else None,
        decided_by=_initials(item.decided_by) if item.decided_by else None,
    )
    if item.source != "seed":
        return shown
    inquiry = item.inquiry
    mask = _masker(inquiry)
    email = inquiry.get("email")
    edited = item.final_reply if item.final_reply != item.draft_reply else None
    return ExampleCard(
        **vars(shown),
        sender=_initials(inquiry.get("name") or "") or "not given",
        email=_mask_address(email) if email else None,
        message=mask(inquiry.get("message")) or "",
        draft_reply=mask(item.draft_reply) or "",
        note=mask(item.decision_note),
        approved_text=mask(edited),
    )
