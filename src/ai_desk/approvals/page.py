"""The public view of the queue.

Text is shown for the bundled examples only, masked. A real submission can hold a street
address, another person's name or abuse, which masking contact details does not cover.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from typing import Any

from ai_desk.approvals.seed import bundled_examples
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
    words = _WORD.findall(name)
    # First and last word only: a decider's name comes from the operations app, and one
    # letter per word of a long made-up name would spell a message on a public page.
    return " ".join(
        f"{word[0].upper()}." for word in (words[:1] + words[-1:] if words[1:] else words)
    )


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


def _labels(result: dict[str, Any]) -> dict[str, str]:
    return {
        "Category": result["category"].replace("_", " "),
        "Urgency": result["urgency"],
        "Needs a person": "yes" if result["needs_human"] else "no",
        "Action": result["suggested_action"].replace("_", " "),
    }


def card(item: ApprovalItem) -> Card:
    """The view of one item.

    An example's text comes from the bundled one, never from its row: the demo logins are
    public, so what a row holds after a decision is a visitor's. The row gives the status, the
    times and who decided.
    """
    example = bundled_examples().get(item.id) if item.source == "seed" else None
    content: dict[str, Any] = example or {
        "result": item.result,
        "injection_markers": item.injection_markers,
        "sender_verified": item.sender_verified,
    }
    decided_at = item.decided_at
    shown = Card(
        status=item.status,
        source=_SOURCES.get(item.source, item.source),
        created_at=item.created_at.astimezone(UTC).strftime(_WHEN),
        labels=_labels(content["result"]),
        markers=[marker.replace("_", " ") for marker in content["injection_markers"]],
        sender_verified=content["sender_verified"],
        decided_at=decided_at.astimezone(UTC).strftime(_WHEN) if decided_at else None,
        decided_by=_initials(item.decided_by) if item.decided_by else None,
    )
    if example is None:
        return shown
    inquiry = example["inquiry"]
    mask = _masker(inquiry)
    email = inquiry["email"]
    draft = example["draft_reply"]
    # The bundled note and approved text, and only where the row says the very same.
    note = example["decision_note"]
    final_reply = example["final_reply"]
    edited = final_reply if final_reply != draft and item.final_reply == final_reply else None
    return ExampleCard(
        **vars(shown),
        sender=_initials(inquiry["name"] or "") or "not given",
        email=_mask_address(email) if email else None,
        message=mask(inquiry["message"]) or "",
        draft_reply=mask(draft) or "",
        note=mask(note) if item.decision_note == note else None,
        approved_text=mask(edited),
    )
