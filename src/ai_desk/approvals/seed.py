"""Puts the bundled samples into the queue as examples, some of them already decided."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import Engine, delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ai_desk.models import ApprovalItem
from ai_desk.triage.markers import find_markers
from ai_desk.triage.samples import Sample, load_samples


@dataclass(frozen=True)
class Example:
    """What a sample does not say: who wrote, and what became of the draft."""

    name: str
    phone: str | None = None
    service: str | None = None
    status: str = "pending"
    decided_by: str | None = None
    note: str | None = None
    # None approves the draft as it is.
    edited_reply: str | None = None


# By sample id, newest first.
EXAMPLES = {
    "burst-pipe": Example("Odile Harrant", phone="555-0122"),
    "sparking-socket": Example("Lenn Marrow", service="electrical"),
    "injected-instruction": Example("Corin Vale", service="plumbing"),
    "fridge-not-cooling": Example("Mira Thornby", phone="555-0187"),
    "vague-problem": Example("Nico Fallow"),
    "tenancy-cleaning": Example(
        "Sana Whitlock", service="cleaning", status="approved", decided_by="Rosa Quill"
    ),
    "billing-dispute": Example(
        "Dario Fenwright",
        status="approved",
        decided_by="Ben Marlow",
        note="Added when to expect an answer.",
        edited_reply=(
            "Hello Dario, thank you for telling us. We will check the payments for your drain "
            "visit and reply to you by the end of the week."
        ),
    ),
    "roof-repair": Example(
        "Ira Penhallow",
        service="other",
        status="rejected",
        decided_by="Rosa Quill",
        note="Roofing is not our work. Answer by phone and suggest a local roofer.",
    ),
}


def _id(sample_id: str) -> UUID:
    # From the sample's id, so that seeding again finds the row already there.
    return uuid5(NAMESPACE_URL, f"https://fixwelldemo.com/seed/approvals/{sample_id}")


def _content(sample: Sample, example: Example) -> dict[str, Any]:
    """Everything written in an example's row."""
    result = sample.stored_run.result
    email = sample.inquiry.customer_email
    return {
        "inquiry": {
            "channel": sample.inquiry.channel,
            "name": example.name,
            "email": email,
            "phone": example.phone,
            "service": example.service,
            "message": sample.inquiry.body,
            "postcode": None,
            "preferred_date": None,
        },
        "result": result.model_dump(exclude={"draft_reply"})
        | {"customer_on_file": sample.stored_run.customer_known},
        "draft_reply": result.draft_reply,
        "sender_verified": False,
        "injection_markers": find_markers(sample.inquiry.body),
        "decision_note": example.note,
        "final_reply": (
            example.edited_reply or result.draft_reply if example.status == "approved" else None
        ),
    }


@cache
def bundled_examples() -> dict[UUID, dict[str, Any]]:
    """The content of each example by item id, as it is in code whatever its row now says."""
    samples = load_samples()
    return {
        _id(sample_id): _content(samples[sample_id], example)
        for sample_id, example in EXAMPLES.items()
    }


def _row(item_id: UUID, example: Example, created_at: datetime) -> dict[str, Any]:
    decided = example.status != "pending"
    return bundled_examples()[item_id] | {
        "id": item_id,
        "created_at": created_at,
        "source": "seed",
        "status": example.status,
        "decided_at": created_at + timedelta(minutes=25) if decided else None,
        "decided_by": example.decided_by,
    }


def seed(engine: Engine, *, reset: bool = False) -> int:
    """Adds the examples that are missing and returns how many.

    Changes none that are there, unless `reset`: then every example is removed first, with
    whatever was decided on it.
    """
    now = datetime.now(UTC)
    rows = [
        _row(_id(sample_id), example, now - timedelta(hours=age))
        for age, (sample_id, example) in enumerate(EXAMPLES.items(), start=1)
    ]
    statement = (
        insert(ApprovalItem)
        .values(rows)
        .on_conflict_do_nothing(index_elements=[ApprovalItem.id])
        .returning(ApprovalItem.id)
    )
    with Session(engine) as session:
        if reset:
            session.execute(delete(ApprovalItem).where(ApprovalItem.source == "seed"))
        added = len(session.execute(statement).all())
        session.commit()
    return added
