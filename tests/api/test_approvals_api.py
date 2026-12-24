import base64
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from conftest import ClientFactory
from fastapi.testclient import TestClient
from signed import SECRETS, headers, signed_get, signed_post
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


def listed(api: TestClient, query: str) -> tuple[list[str], str | None]:
    response = signed_get(api, f"{LIST}?{query}")
    assert response.status_code == 200, response.text
    body = response.json()
    return [item["id"] for item in body["items"]], body["next_cursor"]


def test_list_is_newest_first_filtered_and_paged(api: TestClient, runs_engine: Engine) -> None:
    ids = [str(add(runs_engine, minutes)) for minutes in range(5)]
    rejected = add(runs_engine, 9, status="rejected", decided_at=START, decided_by="Rosa Quill")

    assert listed(api, "") == ([str(rejected), *reversed(ids)], None)
    assert listed(api, "status=rejected") == ([str(rejected)], None)
    assert listed(api, "status=approved") == ([], None)
    first, cursor = listed(api, "status=pending&limit=2")
    assert first == [ids[4], ids[3]]
    second, cursor = listed(api, f"status=pending&limit=2&cursor={cursor}")
    assert second == [ids[2], ids[1]]
    assert listed(api, f"status=pending&limit=2&cursor={cursor}") == ([ids[0]], None)


def test_items_of_one_moment_are_each_listed_once(api: TestClient, runs_engine: Engine) -> None:
    same = sorted((str(add(runs_engine, 3)) for _ in range(5)), reverse=True)
    older = str(add(runs_engine, 1))
    seen: list[str] = []
    cursor: str | None = ""

    while cursor is not None:
        page, cursor = listed(api, "limit=2" + (f"&cursor={cursor}" if cursor else ""))
        seen += page

    assert seen == [*same, older]


def encoded(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode()


@pytest.mark.parametrize(
    "query",
    [
        "limit=0",
        "limit=101",
        "status=done",
        "cursor=555-0142",
        "cursor=" + encoded("555-0142"),
        "cursor=" + encoded("2026-12-20T08:00:00+00:00|555-0142"),
        "cursor=" + encoded(f"2026-12-20T08:00:00|{uuid4()}"),
        "cursor=" + "a" * 201,
        "cursor=",
    ],
)
def test_list_parameters_are_checked(api: TestClient, query: str) -> None:
    response = signed_get(api, f"{LIST}?{query}")

    assert response.status_code == 422
    assert "555" not in response.text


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


@pytest.mark.parametrize("character", ["a", "\u00e9", "\U0001f527"])
def test_the_longest_decision_fits_however_it_is_escaped(
    api: TestClient, runs_engine: Engine, character: str
) -> None:
    item_id = add(runs_engine)
    sent = decision(
        item_id,
        final_reply=character * 4000,
        note=character * 1000,
        decided_by=character * 120,
    )
    body = json.dumps(sent).encode()
    assert len(body) <= 64 * 1024

    response = api.post(DECIDE, content=body, headers=headers("ops-app", body))

    assert response.status_code == 200, response.text
    assert row(runs_engine, item_id).final_reply == character * 4000


def test_a_decision_over_the_cap(api: TestClient, runs_engine: Engine) -> None:
    body = json.dumps(decision(add(runs_engine))).encode()
    body += b" " * (64 * 1024 + 1 - len(body))

    response = api.post(DECIDE, content=body, headers=headers("ops-app", body))

    assert response.status_code == 413


def test_the_public_endpoint_keeps_its_cap(api: TestClient) -> None:
    body = b" " * (16 * 1024 + 1)

    assert api.post("/api/triage", content=body).status_code == 413


INVISIBLE = ["\u200b", " \u200b\ufeff ", "\u2060\u00ad", "\x07\x1b", "\u3164", "\ufe0f", "\u2800"]


@pytest.mark.parametrize("text", INVISIBLE)
@pytest.mark.parametrize("field", ["final_reply", "decided_by", "note"])
def test_text_nobody_can_see_is_not_text(
    api: TestClient, runs_engine: Engine, field: str, text: str
) -> None:
    item_id = add(runs_engine)

    response = signed_post(api, DECIDE, decision(item_id) | {field: text})

    assert response.status_code == 422, response.text
    assert row(runs_engine, item_id).status == "pending"


def test_an_empty_note_is_not_a_note(api: TestClient, runs_engine: Engine) -> None:
    item_id = add(runs_engine)

    assert signed_post(api, DECIDE, decision(item_id, note="")).status_code == 422


def test_invisible_characters_among_others_are_kept(api: TestClient, runs_engine: Engine) -> None:
    reply = "Thank you \U0001f469\u200d\U0001f527\nSee you."

    response = signed_post(api, DECIDE, decision(add(runs_engine), final_reply=reply))

    assert response.json()["final_reply"] == reply
