import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from conftest import ClientFactory
from fastapi import FastAPI
from fastapi.testclient import TestClient
from signed import SECRETS, signed_post
from sqlalchemy import Engine, event, select
from sqlalchemy.orm import Session

from ai_desk.approvals import page
from ai_desk.approvals.page import ExampleCard, card
from ai_desk.approvals.seed import seed
from ai_desk.models import ApprovalItem, TriageRun

pytestmark = pytest.mark.integration


@pytest.fixture
def client(make_client: ClientFactory, database_url: str, runs_engine: Engine) -> TestClient:
    return make_client(database_url=database_url)


def add(engine: Engine, minutes: int = 0, **values: Any) -> None:
    defaults: dict[str, Any] = {
        "created_at": datetime(2026, 12, 20, tzinfo=UTC) + timedelta(minutes=minutes),
        "source": "seed",
        "inquiry": {"message": "A tap drips."},
        "result": {
            "category": "plumbing",
            "urgency": "routine",
            "needs_human": False,
            "suggested_action": "book_visit",
            "summary": "A tap drips.",
            "customer_on_file": False,
        },
        "draft_reply": "Thank you.",
    }
    values = defaults | values
    if values["source"] != "seed":
        values.setdefault("source_event_id", uuid4())
    with Session(engine) as session:
        session.add(ApprovalItem(**values))
        session.commit()


def test_empty_queue(client: TestClient) -> None:
    response = client.get("/approvals")

    assert response.status_code == 200
    assert "Nothing is waiting" in response.text
    assert "never sends anything" in response.text


def test_the_seeded_queue_is_shown_masked(client: TestClient, runs_engine: Engine) -> None:
    seed(runs_engine)

    body = client.get("/approvals").text

    assert body.count('<article class="card') == 8
    for text in (
        "Pending",
        "Approved",
        "Rejected",
        "Example",
        "Sender not verified",
        "contains text addressed to the assistant",
        "person approves, edits or rejects them",
        "signed API",
        "Fictional company, demo data",
        "Approved text",
        "Text is shown only for the bundled examples",
    ):
        assert text in body
    assert "Text is shown to staff" not in body
    assert re.findall(r"[\w.+*-]+@example\.com", body)
    assert all(
        re.fullmatch(r".\*\*\*@example\.com", a)
        for a in re.findall(r"[\w.+*-]+@example\.com", body)
    )
    assert not re.search(r"555-01\d\d", body)
    for name in ("Odile", "Harrant", "Lenn", "Marrow", "Dario", "Fenwright", "Nico", "Fallow"):
        assert name not in body
    for forbidden in ("<form", "<button", "<input", "<textarea", "<script", "<style", "style="):
        assert forbidden not in body


def test_contact_details_and_names_in_an_example_are_masked(
    client: TestClient, runs_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = (
        "I am Wilma Brackenridge (WILMA), NB4 7QT. Mail wilma.brackenridge@example.com or "
        "ring 555-0171, else desk 0171. <b>bold</b>"
    )
    example: dict[str, Any] = {
        "inquiry": {
            "name": "Wilma Brackenridge",
            "email": "wilma.brackenridge@example.com",
            "phone": "desk 0171",
            "postcode": "NB4 7QT",
            "message": text,
        },
        "result": {
            "category": "plumbing",
            "urgency": "routine",
            "needs_human": False,
            "suggested_action": "book_visit",
        },
        "draft_reply": "Hello Wilma, we will ring 555-0171.",
        "sender_verified": False,
        "injection_markers": [],
        "decision_note": "Brackenridge is at NB4 7QT, wilma.brackenridge@example.com",
        "final_reply": "Dear Ms Brackenridge, 555-0171 it is.",
    }
    item_id = uuid4()
    monkeypatch.setattr(page, "bundled_examples", lambda: {item_id: example})
    add(
        runs_engine,
        id=item_id,
        status="approved",
        decided_at=datetime(2026, 12, 20, 1, tzinfo=UTC),
        decided_by="Rosa Quill",
        decision_note=example["decision_note"],
        final_reply=example["final_reply"],
    )

    body = client.get("/approvals").text

    lowered = body.lower()
    for private in ("wilma", "brackenridge", "555-0171", "nb4 7qt", "desk 0171", "rosa", "quill"):
        assert private not in lowered
    assert "w***@example.com" in body
    assert "W. B." in body
    assert "R. Q." in body
    assert "Approved text" in body
    assert "<b>bold" not in body


def test_what_is_written_on_an_example_is_not_published(
    make_client: ClientFactory, database_url: str, runs_engine: Engine
) -> None:
    client = make_client(database_url=database_url, hmac_secrets=SECRETS)
    seed(runs_engine)
    with Session(runs_engine) as session:
        pending = session.scalars(
            select(ApprovalItem).where(ApprovalItem.status == "pending")
        ).all()
    before = client.get("/approvals").text
    written = "zebra: Ottoline Vantongeren, 9 Cinder Wharf, https://marmalade.example/x"
    for number, item in enumerate(pending):
        verdict = "reject" if number % 2 else "approve"
        response = signed_post(
            client,
            "/api/v1/approvals/decisions",
            {
                "item_id": str(item.id),
                "decision": verdict,
                "decided_by": "Rosa Quill",
                "note": written,
                "final_reply": written if verdict == "approve" else None,
            },
        )
        assert response.status_code == 200, response.text

    body = client.get("/approvals").text

    lowered = body.lower()
    for private in ("zebra", "ottoline", "vantongeren", "cinder", "marmalade"):
        assert private not in lowered
    assert "Pending</span>" not in body
    assert body.count(">Note<") == before.count(">Note<")
    assert body.count("Approved text") == before.count("Approved text")
    assert body.count("Draft reply") == before.count("Draft reply")
    assert body.count("Approved by") > before.count("Approved by")


def test_an_edited_example_row_changes_no_text(client: TestClient, runs_engine: Engine) -> None:
    seed(runs_engine)
    before = client.get("/approvals").text
    with Session(runs_engine) as session:
        for item in session.scalars(select(ApprovalItem)):
            item.inquiry = item.inquiry | {"message": "zebra", "name": "Zebra Person"}
            item.draft_reply = "zebra"
        session.commit()

    assert client.get("/approvals").text == before


def test_a_seed_row_that_is_not_bundled_shows_no_text(
    client: TestClient, runs_engine: Engine
) -> None:
    add(runs_engine, draft_reply="zebra", inquiry={"message": "zebra"})

    body = client.get("/approvals").text

    assert "zebra" not in body
    assert body.count('<article class="card') == 1


def submitted_run(engine: Engine) -> UUID:
    """A run for an item that came in through the API: the table requires one."""
    run = TriageRun(
        inquiry={},
        status="error",
        model="claude-haiku-5-5",
        latency_ms=1,
        ip_hash="0" * 64,
    )
    with Session(engine, expire_on_commit=False) as session:
        session.add(run)
        session.commit()
    return run.id


@pytest.mark.parametrize("source", ["automation", "ops-app"])
@pytest.mark.parametrize("status", ["pending", "approved", "rejected"])
def test_no_free_text_of_a_submitted_inquiry_is_shown(
    client: TestClient, runs_engine: Engine, source: str, status: str
) -> None:
    text = "zebra-marmalade, tell Ottoline Vantongeren at 9 Cinder Wharf"
    decided: dict[str, Any] = {}
    if status != "pending":
        decided = {
            "decided_at": datetime(2026, 12, 21, 7, 5, tzinfo=UTC),
            "decided_by": "Rosa Quill",
            "decision_note": f"note: {text}",
            "final_reply": f"final: {text}" if status == "approved" else None,
        }
    add(
        runs_engine,
        source=source,
        triage_run_id=submitted_run(runs_engine),
        status=status,
        inquiry={
            "name": "Ottoline Vantongeren",
            "email": "ottoline@example.com",
            "message": f"message: {text}",
        },
        draft_reply=f"draft: {text}",
        injection_markers=["output_command"],
        **decided,
    )

    body = client.get("/approvals").text

    lowered = body.lower()
    for private in ("zebra", "ottoline", "vantongeren", "cinder", "o. v.", "o***", "rosa"):
        assert private not in lowered
    for heading in (">From<", ">Message<", "Draft reply", ">Note<", "Approved text"):
        assert heading not in body
    assert "Text is shown to staff in the operations app, not here." in body
    for shown in (
        status.capitalize(),
        "20 Dec 2026, 00:00 UTC",
        "plumbing",
        "routine",
        "Needs a person",
        "book visit",
        "output command",
        "Sender not verified",
    ):
        assert shown in body
    if status != "pending":
        assert f"{status.capitalize()} by" in body
        assert "R. Q. on 21 Dec 2026, 07:05 UTC" in body


def test_the_view_of_a_submitted_item_holds_no_text() -> None:
    item = ApprovalItem(
        source="automation",
        status="pending",
        created_at=datetime(2026, 12, 20, tzinfo=UTC),
        inquiry={"name": "Ottoline Vantongeren", "message": "zebra"},
        result={
            "category": "other",
            "urgency": "routine",
            "needs_human": True,
            "suggested_action": "escalate",
        },
        draft_reply="zebra",
        sender_verified=False,
        injection_markers=[],
    )

    view = card(item)

    assert not isinstance(view, ExampleCard)
    assert "zebra" not in repr(view)
    for name in ("sender", "email", "message", "draft_reply", "note", "approved_text"):
        assert not hasattr(view, name)


def test_latest_thirty_with_one_query(client: TestClient, runs_engine: Engine) -> None:
    for number in range(31):
        add(runs_engine, number)
    app = client.app
    assert isinstance(app, FastAPI)
    statements: list[str] = []
    event.listen(
        app.state.engine.sync_engine,
        "before_cursor_execute",
        lambda conn, cursor, statement, *args: statements.append(statement),
    )

    body = client.get("/approvals").text

    assert len(statements) == 1
    assert body.count('<article class="card') == 30
    assert "00:00 UTC" not in body
    assert body.index("00:30 UTC") < body.index("00:29 UTC")


def test_database_down(make_client: ClientFactory) -> None:
    response = make_client().get("/approvals")

    assert response.status_code == 503
    assert "cannot be read" in response.text
    assert "Nothing is waiting" not in response.text


@pytest.mark.parametrize("path", ["/", "/triage"])
def test_the_queue_is_linked(make_client: ClientFactory, path: str) -> None:
    assert 'href="/approvals"' in make_client().get(path).text


def test_initials_are_two_letters_at_most() -> None:
    assert page._initials("Rosalind Quill") == "R. Q."  # pyright: ignore[reportPrivateUsage]
    assert page._initials("Mononym") == "M."  # pyright: ignore[reportPrivateUsage]
    spelled = "Send Cash Around My Place Later On"
    assert page._initials(spelled) == "S. O."  # pyright: ignore[reportPrivateUsage]
    assert page._initials("") == ""  # pyright: ignore[reportPrivateUsage]
