from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from conftest import ClientFactory
from fastapi.testclient import TestClient
from signed import SECRETS, signed_get, signed_post
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from ai_desk.models import ApprovalItem

pytestmark = pytest.mark.integration

LIST = "/api/v1/approvals"
DECIDE = "/api/v1/approvals/decisions"
START = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
INQUIRY = {
    "channel": "form",
    "name": "Wilma Brackenridge",
    "email": "wilma.brackenridge@example.com",
    "phone": "555-0171",
    "service": "cleaning",
    "message": "Please quote a clean.",
    "postcode": "NB4 7QT",
    "preferred_date": "2027-01-12",
}
RESULT = {
    "category": "cleaning",
    "urgency": "routine",
    "needs_human": False,
    "suggested_action": "send_quote",
    "summary": "Quote request.",
    "customer_on_file": False,
}


def add(engine: Engine, minutes: int = 0, **values: Any) -> UUID:
    item = ApprovalItem(
        id=uuid4(),
        created_at=START + timedelta(minutes=minutes),
        source="seed",
        inquiry=INQUIRY,
        result=RESULT,
        draft_reply="Thank you, we will send a quote.",
        **values,
    )
    with Session(engine, expire_on_commit=False) as session:
        session.add(item)
        session.commit()
    return item.id


def row(engine: Engine, item_id: UUID) -> ApprovalItem:
    with Session(engine) as session:
        return session.scalars(select(ApprovalItem).where(ApprovalItem.id == item_id)).one()


@pytest.fixture
def api(make_client: ClientFactory, database_url: str, runs_engine: Engine) -> TestClient:
    return make_client(database_url=database_url, hmac_secrets=SECRETS, requests_per_minute=1000)


def decision(item_id: UUID, verdict: str = "approve", **values: Any) -> dict[str, Any]:
    return {"item_id": str(item_id), "decision": verdict, "decided_by": "Rosa Quill"} | values


def test_only_the_operations_app_may_use_the_queue(api: TestClient, runs_engine: Engine) -> None:
    item_id = add(runs_engine)
    refused = [
        signed_get(api, LIST, by="automation"),
        signed_get(api, f"{LIST}/{item_id}", by="automation"),
        signed_post(api, DECIDE, decision(item_id), by="automation"),
    ]

    for response in refused:
        assert (response.status_code, response.json()) == (403, {"detail": "Forbidden"})
    assert row(runs_engine, item_id).status == "pending"
    assert api.get(LIST).status_code == 401
    assert api.get(f"{LIST}/{item_id}").status_code == 401
    assert api.get(f"{LIST}/not-an-id?limit=0").status_code == 401


def test_get_one(api: TestClient, runs_engine: Engine) -> None:
    item_id = add(runs_engine)

    body = signed_get(api, f"{LIST}/{item_id}").json()

    assert body == {
        "id": str(item_id),
        "created_at": "2026-12-20T08:00:00Z",
        "status": "pending",
        "source": "seed",
        "inquiry": INQUIRY,
        "triage": {k: v for k, v in RESULT.items() if k != "customer_on_file"},
        "customer_on_file": False,
        "draft_reply": "Thank you, we will send a quote.",
        "sender_verified": False,
        "injection_markers": [],
        "decided_at": None,
        "decided_by": None,
        "decision_note": None,
        "final_reply": None,
    }
    assert signed_get(api, f"{LIST}/{uuid4()}").status_code == 404
    assert signed_get(api, f"{LIST}/nonsense").status_code == 422


def test_list_is_newest_first_filtered_and_paged(api: TestClient, runs_engine: Engine) -> None:
    ids = [str(add(runs_engine, minutes)) for minutes in range(5)]
    rejected = add(runs_engine, 9, status="rejected", decided_at=START, decided_by="Rosa Quill")

    def listed(query: str) -> tuple[list[str], str | None]:
        body = signed_get(api, f"{LIST}?{query}").json()
        return [item["id"] for item in body["items"]], body["next_before"]

    assert listed("") == ([str(rejected), *reversed(ids)], None)
    assert listed("status=rejected") == ([str(rejected)], None)
    assert listed("status=approved") == ([], None)
    first, before = listed("status=pending&limit=2")
    assert (first, before) == ([ids[4], ids[3]], "2026-12-20T08:03:00Z")
    second, before = listed(f"status=pending&limit=2&before={before}")
    assert second == [ids[2], ids[1]]
    assert listed(f"status=pending&limit=2&before={before}") == ([ids[0]], None)


@pytest.mark.parametrize(
    "query",
    ["limit=0", "limit=101", "status=done", "before=yesterday", "before=2026-12-20T08:00:00"],
)
def test_list_parameters_are_checked(api: TestClient, query: str) -> None:
    assert signed_get(api, f"{LIST}?{query}").status_code == 422


def test_the_default_page_is_fifty(api: TestClient, runs_engine: Engine) -> None:
    for minutes in range(51):
        add(runs_engine, minutes)

    assert len(signed_get(api, LIST).json()["items"]) == 50
    assert len(signed_get(api, f"{LIST}?limit=100").json()["items"]) == 51


@pytest.mark.parametrize(
    ("values", "status", "final", "note"),
    [
        ({}, "approved", "Thank you, we will send a quote.", None),
        ({"final_reply": None}, "approved", "Thank you, we will send a quote.", None),
        ({"final_reply": "Edited reply.", "note": "shorter"}, "approved", "Edited reply.",
         "shorter"),
        ({"decision": "reject", "note": "Duplicate."}, "rejected", None, "Duplicate."),
    ],
)  # fmt: skip
def test_a_decision_is_recorded(
    api: TestClient,
    runs_engine: Engine,
    values: dict[str, Any],
    status: str,
    final: str | None,
    note: str | None,
) -> None:
    item_id = add(runs_engine)

    response = signed_post(api, DECIDE, decision(item_id) | values)

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["final_reply"], body["decision_note"]) == (status, final, note)
    assert body["decided_by"] == "Rosa Quill"
    assert body["decided_at"] is not None
    stored = row(runs_engine, item_id)
    assert (stored.status, stored.final_reply, stored.decision_note) == (status, final, note)
    assert stored.decided_at is not None


@pytest.mark.parametrize(
    "values",
    [
        {"decision": "reject", "final_reply": "555-0142"},
        {"decision": "send-555-0142"},
        {"decided_by": ""},
        {"decided_by": "a" * 121},
        {"final_reply": ""},
        {"final_reply": "   "},
        {"final_reply": "a" * 4001},
        {"final_reply": "555-0142\x00"},
        {"note": "a" * 1001},
        {"extra_555_0142": True},
        {"item_id": "555-0142"},
    ],
)
def test_invalid_decisions(api: TestClient, runs_engine: Engine, values: dict[str, Any]) -> None:
    item_id = add(runs_engine)

    response = signed_post(api, DECIDE, decision(item_id) | values)

    assert response.status_code == 422, response.text
    assert "555" not in response.text
    assert row(runs_engine, item_id).status == "pending"


def test_a_decision_is_never_changed(api: TestClient, runs_engine: Engine) -> None:
    item_id = add(runs_engine)
    first = signed_post(api, DECIDE, decision(item_id)).json()

    second = signed_post(api, DECIDE, decision(item_id, "reject", decided_by="Someone Else"))

    assert second.status_code == 409
    assert second.json() == {"detail": "already_decided", "item": first}
    assert row(runs_engine, item_id).status == "approved"


def test_an_unknown_item(api: TestClient) -> None:
    assert signed_post(api, DECIDE, decision(uuid4())).status_code == 404


def test_concurrent_approvals(api: TestClient, runs_engine: Engine) -> None:
    for _ in range(5):
        item_id = add(runs_engine)
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [
                pool.submit(signed_post, api, DECIDE, decision(item_id, decided_by=name))
                for name in ("Rosa Quill", "Ben Marlow")
            ]
        responses = sorted((call.result() for call in calls), key=lambda r: r.status_code)

        assert [r.status_code for r in responses] == [200, 409]
        assert responses[1].json()["item"]["decided_by"] == responses[0].json()["decided_by"]
        assert row(runs_engine, item_id).decided_by == responses[0].json()["decided_by"]


def test_database_down(make_client: ClientFactory) -> None:
    api = make_client(hmac_secrets=SECRETS)

    for response in (
        signed_get(api, LIST),
        signed_get(api, f"{LIST}/{uuid4()}"),
        signed_post(api, DECIDE, decision(uuid4())),
    ):
        assert (response.status_code, response.json()) == (503, {"detail": "store_unavailable"})
