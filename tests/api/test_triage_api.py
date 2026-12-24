import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from claude_replay import ReplayTransport, recorded_usage, replay_client
from conftest import UNREACHABLE_DATABASE_URL, ClientFactory
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from ai_desk.config import Settings
from ai_desk.main import create_app
from ai_desk.models import TriageRun
from ai_desk.security import SECURITY_HEADERS
from ai_desk.triage import service
from ai_desk.triage.pricing import cost_usd
from ai_desk.triage.samples import StoredRun, load_samples

pytestmark = pytest.mark.integration

SAMPLES = load_samples()
SAMPLE_ID = "burst-pipe"
OWN = {
    "inquiry": {
        "channel": "form",
        "subject": "Cleaning quote",
        "body": "Quote a move-out clean? Ring 555-0142 or write to other.person@example.com.",
        "customer_email": "jane.roe@example.com",
    }
}


class Api:
    def __init__(self, make_client: ClientFactory, database_url: str, engine: Engine) -> None:
        self.make_client = make_client
        self.database_url = database_url
        self.engine = engine
        self.transports: list[ReplayTransport] = []

    def client(self, cassette: str | None = None, **options: Any) -> TestClient:
        claude = None
        if cassette is not None:
            transport = ReplayTransport(cassette)
            self.transports.append(transport)
            claude = replay_client(transport)
        return self.make_client(database_url=self.database_url, claude_client=claude, **options)

    def rows(self) -> list[TriageRun]:
        with Session(self.engine) as session:
            return list(session.scalars(select(TriageRun).order_by(TriageRun.created_at)))

    def add_run(self, **values: Any) -> None:
        defaults: dict[str, Any] = {
            "inquiry": {"body": "seeded"},
            "status": "error",
            "model": "claude-haiku-5-5",
            "latency_ms": 1,
            "ip_hash": "0" * 64,
        }
        with Session(self.engine) as session:
            session.add(TriageRun(**(defaults | values)))
            session.commit()

    @property
    def claude_requests(self) -> int:
        return sum(len(transport.requests) for transport in self.transports)


@pytest.fixture
def api(make_client: ClientFactory, database_url: str, runs_engine: Engine) -> Iterator[Api]:
    api = Api(make_client, database_url, runs_engine)
    yield api
    for transport in api.transports:
        assert transport.violations == []


def post(client: TestClient, payload: object, **kwargs: Any) -> Any:
    return client.post("/api/triage", json=payload, **kwargs)


def app_of(client: TestClient) -> FastAPI:
    assert isinstance(client.app, FastAPI)
    return client.app


def assert_security_headers(response: Any) -> None:
    for name, value in SECURITY_HEADERS.items():
        assert response.headers[name] == value
    assert not [name for name in response.headers if name.startswith("access-control-")]


# Replay and unavailable


def test_no_key_replays_a_sample(api: Api) -> None:
    response = post(api.client(), {"sample_id": SAMPLE_ID})

    stored = SAMPLES[SAMPLE_ID].stored_run
    assert response.status_code == 200
    assert response.json() == {
        "mode": "replay",
        "reason": "no_api_key",
        "stored_run_source": "live",
        "status": "ok",
        "error_code": None,
        "result": stored.result.model_dump(),
        "customer_known": stored.customer_known,
        "tool_calls": [call.model_dump() for call in stored.tool_calls],
        "model": stored.model,
        "usage": stored.usage.model_dump() if stored.usage else None,
        "cost_usd": f"{stored.cost_usd:.6f}",
        "latency_ms": stored.latency_ms,
        "run_id": None,
        "stored_run_recorded_on": str(stored.recorded_on),
    }
    assert api.rows() == []


def test_no_key_and_own_text_is_unavailable(api: Api) -> None:
    response = post(api.client(), OWN)

    assert response.status_code == 200
    assert response.json() == {
        "mode": "unavailable",
        "reason": "no_api_key",
        "stored_run_source": None,
        "status": None,
        "error_code": None,
        "result": None,
        "customer_known": False,
        "tool_calls": [],
        "model": None,
        "usage": None,
        "cost_usd": None,
        "latency_ms": None,
        "run_id": None,
        "stored_run_recorded_on": None,
    }
    assert api.rows() == []


def test_an_example_stored_run_is_replayed_without_figures(api: Api) -> None:
    client = api.client()
    samples = app_of(client).state.samples
    measured = ("model", "usage", "cost_usd", "latency_ms", "recorded_on")
    stored = StoredRun.model_validate(
        samples[SAMPLE_ID].stored_run.model_dump() | dict.fromkeys(measured) | {"source": "example"}
    )
    samples[SAMPLE_ID] = samples[SAMPLE_ID].model_copy(update={"stored_run": stored})

    body = post(client, {"sample_id": SAMPLE_ID}).json()

    assert (body["mode"], body["stored_run_source"]) == ("replay", "example")
    assert [body[key] for key in (*measured[:4], "stored_run_recorded_on")] == [None] * 5


def test_recorded_stored_run_is_replayed_with_its_figures(api: Api) -> None:
    client = api.client()
    samples = app_of(client).state.samples
    stored = StoredRun.model_validate(
        samples[SAMPLE_ID].stored_run.model_dump()
        | {
            "source": "live",
            "model": "claude-haiku-5-5",
            "usage": {"input_tokens": 10, "output_tokens": 2},
            "cost_usd": "0.000002",
            "latency_ms": 900,
            "recorded_on": "2026-12-24",
        }
    )
    samples[SAMPLE_ID] = samples[SAMPLE_ID].model_copy(update={"stored_run": stored})

    body = post(client, {"sample_id": SAMPLE_ID}).json()

    assert body["stored_run_source"] == "live"
    assert body["stored_run_recorded_on"] == "2026-12-24"
    assert (body["cost_usd"], body["latency_ms"]) == ("0.000002", 900)
    assert body["usage"]["input_tokens"] == 10


# Live


def test_live_run_is_returned_and_stored(api: Api) -> None:
    response = post(api.client("routine_quote"), OWN)

    body = response.json()
    assert response.status_code == 200
    assert (body["mode"], body["reason"], body["status"]) == ("live", "live", "ok")
    assert body["stored_run_source"] is None
    assert body["result"]["category"] == "cleaning"
    [row] = api.rows()
    assert UUID(body["run_id"]) == row.id
    assert row.sample_id is None
    assert row.status == "ok"
    assert row.model == body["model"]
    assert row.latency_ms == body["latency_ms"]
    assert f"{row.cost_usd:.6f}" == body["cost_usd"]
    assert row.cost_usd > 0
    assert body["usage"] == {
        "input_tokens": row.input_tokens,
        "output_tokens": row.output_tokens,
        "cache_read_input_tokens": row.cache_read_input_tokens,
        "cache_creation_input_tokens": row.cache_creation_input_tokens,
    }
    assert row.inquiry["customer_email"] == "j***@example.com"
    stored = json.dumps({c.key: str(getattr(row, c.key)) for c in TriageRun.__table__.columns})
    for raw in ("jane.roe", "other.person", "555-0142", "203.0.113.7"):
        assert raw not in stored
    assert re.fullmatch(r"[0-9a-f]{64}", row.ip_hash)


def test_live_run_of_a_sample_with_tools(api: Api) -> None:
    body = post(api.client("burst_pipe"), {"sample_id": SAMPLE_ID}).json()

    assert body["mode"] == "live"
    assert body["customer_known"] is True
    assert body["tool_calls"] == [
        {"name": "get_customer_context", "is_error": False},
        {"name": "get_service_info", "is_error": False},
    ]
    [row] = api.rows()
    assert row.sample_id == SAMPLE_ID
    assert row.tool_calls == body["tool_calls"]


def test_stored_result_is_masked_but_the_response_is_not(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = service.run_triage

    async def leaky(*args: Any, **kwargs: Any) -> Any:
        outcome = await real(*args, **kwargs)
        assert outcome.result is not None
        outcome.result.summary = "Call 555-0142.\x00"
        outcome.result.draft_reply = "We wrote to jane.roe@example.com."
        return outcome

    monkeypatch.setattr(service, "run_triage", leaky)

    body = post(api.client("routine_quote"), OWN).json()

    assert body["result"]["draft_reply"] == "We wrote to jane.roe@example.com."
    [row] = api.rows()
    assert row.result is not None
    # A NUL, which Postgres cannot hold, must not stop the run from being counted.
    assert row.result["summary"] == "Call ***-**42."
    assert row.result["draft_reply"] == "We wrote to j***@example.com."


@pytest.mark.parametrize(
    ("cassette", "status", "error_code"),
    [("refusal", "refused", "refusal"), ("server_error", "error", "api_error")],
)
def test_runs_without_a_result_are_stored(
    api: Api, cassette: str, status: str, error_code: str
) -> None:
    client = api.client(cassette)

    body = post(client, OWN).json()

    assert (body["mode"], body["status"], body["error_code"]) == ("live", status, error_code)
    assert body["result"] is None
    [row] = api.rows()
    assert row.status == status
    assert row.result is None
    assert f"{row.cost_usd:.6f}" == body["cost_usd"]
    assert (row.cost_usd > 0) == (cassette == "refusal")
    assert app_of(client).state.live_slots.in_flight == 0


def break_commit(monkeypatch: pytest.MonkeyPatch, *, after: int) -> None:
    """Commits fail once `after` of them have gone through."""
    real = AsyncSession.commit
    done = 0

    async def commit(self: AsyncSession) -> None:
        nonlocal done
        if done >= after:
            raise OperationalError("SQL", {"secret": "parameter"}, Exception("driver detail"))
        done += 1
        await real(self)

    monkeypatch.setattr(AsyncSession, "commit", commit)


def test_the_cost_is_reserved_before_claude_is_called(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = service.run_triage
    seen: list[tuple[str, Decimal]] = []

    async def look_first(*args: Any, **kwargs: Any) -> Any:
        seen.extend((row.status, row.cost_usd) for row in api.rows())
        return await real(*args, **kwargs)

    monkeypatch.setattr(service, "run_triage", look_first)

    post(api.client("routine_no_tools"), OWN)

    assert seen == [("pending", Decimal("0.010496"))]
    [row] = api.rows()
    assert row.status == "ok"
    assert row.cost_usd == cost_usd(row.model, *recorded_usage("routine_no_tools"))


@pytest.mark.parametrize(
    ("payload", "mode"), [({"sample_id": SAMPLE_ID}, "replay"), (OWN, "unavailable")]
)
def test_no_live_run_without_a_reservation(
    api: Api, monkeypatch: pytest.MonkeyPatch, payload: object, mode: str
) -> None:
    break_commit(monkeypatch, after=0)
    client = api.client("routine_quote")

    body = post(client, payload).json()

    assert (body["mode"], body["reason"]) == (mode, "store_unavailable")
    assert api.claude_requests == 0
    assert app_of(client).state.live_slots.in_flight == 0


def test_failure_to_record_a_paid_run_fails_the_request(
    api: Api, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    break_commit(monkeypatch, after=1)
    client = api.client("routine_quote")

    response = post(client, OWN)

    assert response.status_code == 500
    assert "cleaning" not in response.text
    assert_security_headers(response)
    assert "OperationalError" in caplog.text
    assert "driver detail" not in caplog.text
    assert "parameter" not in caplog.text
    assert app_of(client).state.live_slots.in_flight == 0
    [row] = api.rows()
    assert (row.status, row.cost_usd) == ("pending", Decimal("0.010496"))


def test_pending_rows_count_toward_both_caps(api: Api) -> None:
    api.add_run(status="pending", cost_usd=Decimal("0.25"))
    assert post(api.client("routine_quote"), OWN).json()["reason"] == "daily_budget_reached"

    client = api.client("routine_quote", live_runs_per_hour=1, daily_budget_usd=Decimal(1))
    state = app_of(client).state
    ip_hash = service.hash_ip(state.ip_hash_secret, "203.0.113.7")
    api.add_run(status="pending", ip_hash=ip_hash)

    assert post(client, OWN).json()["reason"] == "visitor_limit_reached"


@pytest.mark.parametrize(
    ("payload", "mode"), [({"sample_id": SAMPLE_ID}, "replay"), (OWN, "unavailable")]
)
def test_database_down_means_not_live(
    make_client: ClientFactory, payload: object, mode: str
) -> None:
    transport = ReplayTransport("routine_quote")
    client = make_client(claude_client=replay_client(transport))

    response = post(client, payload)

    assert response.status_code == 200
    assert (response.json()["mode"], response.json()["reason"]) == (mode, "store_unavailable")
    assert transport.requests == []


@pytest.mark.parametrize(
    ("cassette", "error_code"),
    [("server_error", "api_error"), ("rate_limited", "rate_limited"), ("timeout", "timeout")],
)
def test_failed_live_run_of_a_sample_replays_the_stored_one(
    api: Api, cassette: str, error_code: str
) -> None:
    body = post(api.client(cassette), {"sample_id": SAMPLE_ID}).json()

    assert (body["mode"], body["reason"]) == ("replay", "live_run_failed")
    assert body["status"] == "ok"
    assert body["result"] == SAMPLES[SAMPLE_ID].stored_run.result.model_dump()
    [row] = api.rows()
    assert (row.status, row.error_code) == ("error", error_code)
    assert UUID(body["run_id"]) == row.id
    assert (row.cost_usd > 0) == (error_code == "timeout")


def test_refused_live_run_of_a_sample_is_shown_as_such(api: Api) -> None:
    body = post(api.client("refusal"), {"sample_id": SAMPLE_ID}).json()

    assert (body["mode"], body["status"]) == ("live", "refused")


def test_slot_is_released_when_the_run_raises(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(service, "run_triage", boom)
    client = api.client("routine_quote")

    assert post(client, OWN).status_code == 500
    assert app_of(client).state.live_slots.in_flight == 0


# Caps


def today() -> datetime:
    return datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


@pytest.mark.parametrize(
    ("payload", "mode"), [({"sample_id": SAMPLE_ID}, "replay"), (OWN, "unavailable")]
)
def test_daily_budget_reached(api: Api, payload: object, mode: str) -> None:
    api.add_run(cost_usd=Decimal("0.200000"))
    api.add_run(cost_usd=Decimal("0.050000"), created_at=today())

    body = post(api.client("routine_quote"), payload).json()

    assert (body["mode"], body["reason"]) == (mode, "daily_budget_reached")
    assert api.claude_requests == 0
    assert len(api.rows()) == 2


def test_yesterday_and_an_almost_spent_budget_stay_live(api: Api) -> None:
    api.add_run(cost_usd=Decimal(5), created_at=today() - timedelta(seconds=1))
    api.add_run(cost_usd=Decimal("0.249999"))

    assert post(api.client("routine_quote"), OWN).json()["mode"] == "live"


def test_visitor_limit(api: Api) -> None:
    first = api.client("routine_no_tools", live_runs_per_hour=1)
    assert post(first, OWN).json()["mode"] == "live"

    limited = api.client("routine_no_tools", live_runs_per_hour=1)
    body = post(limited, OWN).json()
    assert (body["mode"], body["reason"]) == ("unavailable", "visitor_limit_reached")
    assert post(limited, {"sample_id": SAMPLE_ID}).json()["mode"] == "replay"

    other = api.client("routine_no_tools", live_runs_per_hour=1, client_ip="198.51.100.9")
    assert post(other, OWN).json()["mode"] == "live"
    assert api.claude_requests == 2


def test_runs_older_than_an_hour_do_not_count(api: Api) -> None:
    client = api.client("routine_quote", live_runs_per_hour=1)
    assert post(client, OWN).json()["mode"] == "live"
    with Session(api.engine) as session:
        row = session.scalars(select(TriageRun)).one()
        row.created_at = datetime.now(UTC) - timedelta(minutes=61)
        session.commit()

    again = api.client("routine_quote", live_runs_per_hour=1)

    assert post(again, OWN).json()["mode"] == "live"


def test_busy(api: Api) -> None:
    client = api.client("routine_quote")
    slots = app_of(client).state.live_slots
    assert slots.try_acquire()
    assert slots.try_acquire()

    body = post(client, {"sample_id": SAMPLE_ID}).json()

    assert (body["mode"], body["reason"]) == ("replay", "busy")
    assert api.claude_requests == 0
    slots.release()
    assert post(client, OWN).json()["mode"] == "live"
    assert slots.in_flight == 1


def test_limits_are_read_again_once_a_slot_is_held(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = api.client("routine_quote")
    slots = app_of(client).state.live_slots
    acquire = slots.try_acquire

    def spend_then_acquire() -> bool:
        # Another request stores its run between this one's check and its slot.
        api.add_run(cost_usd=Decimal(1))
        return acquire()

    monkeypatch.setattr(slots, "try_acquire", spend_then_acquire)

    assert post(client, OWN).json()["reason"] == "daily_budget_reached"
    assert api.claude_requests == 0
    assert slots.in_flight == 0


def test_requests_per_minute(api: Api) -> None:
    client = api.client(requests_per_minute=2)
    payload = {"sample_id": SAMPLE_ID}
    assert post(client, payload).status_code == 200
    # Refused requests count too, down to unparseable ones.
    bad = client.post("/api/triage", content="{", headers={"content-type": "application/json"})
    assert bad.status_code == 422

    limited = post(client, payload)

    assert limited.status_code == 429
    assert 1 <= int(limited.headers["retry-after"]) <= 60
    assert_security_headers(limited)
    assert client.get("/api/triage/samples").status_code == 200
    other = api.client(requests_per_minute=2, client_ip="198.51.100.9")
    assert post(other, payload).status_code == 200


# Visitors are told apart by network


def visitor(app: FastAPI, address: str) -> TestClient:
    # The same running app, seen from another address.
    return TestClient(app, client=(address, 50000))


@pytest.mark.parametrize(
    "addresses",
    [
        [f"2001:db8:1:2:{n}::{n}" for n in range(1, 6)],
        ["198.51.100.9", "::ffff:198.51.100.9", "::ffff:c633:6409"],
        ["not-an-address", "also-not"],
    ],
    ids=["one-slash-64", "ipv4-mapped", "unparseable"],
)
def test_addresses_of_one_visitor_share_a_limit(api: Api, addresses: list[str]) -> None:
    app = app_of(api.client(requests_per_minute=1))
    payload = {"sample_id": SAMPLE_ID}

    codes = [post(visitor(app, address), payload).status_code for address in addresses]

    assert codes == [200] + [429] * (len(addresses) - 1)


def test_two_networks_have_their_own_limits(api: Api) -> None:
    app = app_of(api.client(requests_per_minute=1))

    for address in ("2001:db8:1:2::1", "2001:db8:1:3::1", "198.51.100.1", "198.51.100.2"):
        assert post(visitor(app, address), {"sample_id": SAMPLE_ID}).status_code == 200


def test_the_stored_hash_is_of_the_network(api: Api) -> None:
    client = api.client("routine_quote", client_ip="2001:db8:1:2:3:4:5:6")

    post(client, OWN)

    [row] = api.rows()
    secret = app_of(client).state.ip_hash_secret
    assert row.ip_hash == service.hash_ip(secret, "2001:db8:1:2::/64")


# Validation


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        ({"sample_id": SAMPLE_ID, "inquiry": OWN["inquiry"]}, 422),
        ({}, 422),
        ({"sample_id": "no-such-sample"}, 404),
        ({"sample_id": SAMPLE_ID, "extra": 1}, 422),
        ({"inquiry": OWN["inquiry"] | {"extra": 1}}, 422),
        ({"inquiry": OWN["inquiry"] | {"body": "a" * 2001}}, 422),
        ({"inquiry": OWN["inquiry"] | {"body": "a\x00b"}}, 422),
        ({"inquiry": OWN["inquiry"] | {"subject": "a\x00b"}}, 422),
        ([], 422),
    ],
)
def test_invalid_requests(api: Api, payload: object, status: int) -> None:
    response = post(api.client("routine_quote"), payload)

    assert response.status_code == status
    assert_security_headers(response)
    assert api.claude_requests == 0


@pytest.mark.parametrize("field", ["subject", "body", "customer_email"])
def test_lone_surrogate_is_rejected(api: Api, field: str) -> None:
    payload = {"inquiry": OWN["inquiry"] | {field: "a\ud800b@example.com"}}

    response = api.client("routine_quote").post(
        "/api/triage",
        content=json.dumps(payload),
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 422
    assert_security_headers(response)
    assert api.claude_requests == 0


def test_surrogate_in_a_field_name_is_rejected(api: Api) -> None:
    response = api.client("routine_quote").post(
        "/api/triage",
        content=r'{"\ud800": 1, "sample_id": "burst-pipe"}',
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 422
    assert_security_headers(response)


def test_validation_errors_do_not_repeat_the_input(api: Api) -> None:
    response = post(api.client(), {"inquiry": OWN["inquiry"] | {"channel": "555-0142"}})

    assert response.status_code == 422
    assert "555-0142" not in response.text
    assert response.json()["detail"][0]["loc"] == ["body", "inquiry", "channel"]


def test_body_too_large(api: Api) -> None:
    response = post(api.client("routine_quote"), {"sample_id": "a" * 20_000})

    assert response.status_code == 413
    assert_security_headers(response)


def test_post_without_content_length(api: Api) -> None:
    response = api.client("routine_quote").post(
        "/api/triage",
        content=iter([b'{"sample_id": "burst-pipe"}']),
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 411
    assert_security_headers(response)


@pytest.mark.parametrize(
    "origin", ["https://evil.example", "http://testserver:8080", "null", "http://["]
)
def test_cross_origin_is_refused(api: Api, origin: str) -> None:
    client = api.client("routine_quote")

    response = post(client, OWN, headers={"origin": origin})

    assert response.status_code == 403
    assert_security_headers(response)
    assert api.claude_requests == 0


def test_same_origin_is_allowed(api: Api) -> None:
    response = post(api.client(), {"sample_id": SAMPLE_ID}, headers={"origin": "http://testserver"})

    assert response.status_code == 200
    assert_security_headers(response)


@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded", None])
def test_only_json_is_accepted(api: Api, content_type: str | None) -> None:
    headers = {} if content_type is None else {"content-type": content_type}

    response = api.client("routine_quote").post(
        "/api/triage", content=json.dumps(OWN), headers=headers
    )

    assert 400 <= response.status_code < 500
    assert_security_headers(response)
    assert api.claude_requests == 0


# Samples


def test_samples_are_listed_without_stored_runs(api: Api) -> None:
    response = api.client().get("/api/triage/samples")

    assert response.status_code == 200
    assert_security_headers(response)
    listed = response.json()
    assert [item["id"] for item in listed] == list(SAMPLES)
    assert len(listed) == 8
    assert all(set(item) == {"id", "label", "inquiry"} for item in listed)


# Wiring


def test_app_closes_the_client_it_built() -> None:
    settings = Settings(
        database_url=UNREACHABLE_DATABASE_URL,
        environment="test",
        anthropic_api_key=SecretStr("test-key-not-real"),
    )
    app = create_app(settings)

    with TestClient(app):
        claude = app.state.claude_client
        assert claude is not None
        assert not claude.is_closed()

    assert claude.is_closed()
