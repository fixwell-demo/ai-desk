"""Whom the limits and the address hashes count, with and without a proxy in front."""

from typing import Any

import pytest
from claude_replay import ReplayTransport, replay_client
from conftest import ClientFactory
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from starlette.types import Scope

from ai_desk.models import TriageRun
from ai_desk.security import client_key
from ai_desk.triage.service import hash_ip

HEADER = "cf-connecting-ip"
PROXY = "172.18.0.2"


def scope(peer: str = PROXY, **headers: str) -> Scope:
    raw = [(name.replace("_", "-").encode(), value.encode()) for name, value in headers.items()]
    return {"type": "http", "client": (peer, 40000), "headers": raw}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("198.51.100.23", "198.51.100.23"),
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
        ("::ffff:198.51.100.23", "198.51.100.23"),
        ("", "unknown"),
        ("not an address", "unknown"),
        ("198.51.100.23, 203.0.113.9", "unknown"),
        ("198.51.100.23:443", "unknown"),
    ],
)
def test_the_key_is_the_address_in_the_header(value: str, expected: str) -> None:
    assert client_key(scope(cf_connecting_ip=value), HEADER) == expected


def test_a_missing_header_does_not_fall_back_to_the_proxy() -> None:
    assert client_key(scope(), HEADER) == "unknown"


def test_a_forged_forwarded_for_says_nothing() -> None:
    forged = scope(x_forwarded_for="192.0.2.1", cf_connecting_ip="198.51.100.23")

    assert client_key(forged, HEADER) == "198.51.100.23"
    assert client_key(scope(x_forwarded_for="192.0.2.1"), HEADER) == "unknown"
    assert client_key(scope(x_forwarded_for="192.0.2.1")) == PROXY


def test_without_the_setting_the_peer_is_used() -> None:
    assert client_key(scope(cf_connecting_ip="198.51.100.23")) == PROXY


def post(client: Any, address: str) -> Any:
    return client.post("/api/triage", json={"sample_id": "no-such"}, headers={HEADER: address})


def test_two_visitors_behind_one_proxy_have_limits_of_their_own(
    make_client: ClientFactory,
) -> None:
    client = make_client(client_ip=PROXY, client_ip_header=HEADER, requests_per_minute=1)

    assert post(client, "198.51.100.1").status_code == 404
    assert post(client, "198.51.100.2").status_code == 404
    assert post(client, "198.51.100.1").status_code == 429
    forged = client.post(
        "/api/triage",
        json={"sample_id": "no-such"},
        headers={HEADER: "198.51.100.1", "x-forwarded-for": "192.0.2.77"},
    )
    assert forged.status_code == 429


def test_without_the_setting_the_header_gives_no_second_allowance(
    make_client: ClientFactory,
) -> None:
    client = make_client(client_ip=PROXY, requests_per_minute=1)

    assert post(client, "198.51.100.1").status_code == 404
    assert post(client, "198.51.100.2").status_code == 429


@pytest.mark.integration
def test_two_visitors_behind_one_proxy_have_hashes_of_their_own(
    make_client: ClientFactory, database_url: str, runs_engine: Engine
) -> None:
    transport = ReplayTransport("routine_quote")
    transport.interactions = transport.interactions * 2
    client = make_client(
        database_url=database_url,
        client_ip=PROXY,
        client_ip_header=HEADER,
        claude_client=replay_client(transport),
    )
    inquiry = {"channel": "form", "subject": "Quote", "body": "Could you quote a clean?"}

    for address in ("198.51.100.1", "198.51.100.2"):
        response = client.post("/api/triage", json={"inquiry": inquiry}, headers={HEADER: address})
        assert response.json()["mode"] == "live", response.text

    with Session(runs_engine) as session:
        hashes = set(session.scalars(select(TriageRun.ip_hash)))
    secret = b"test-ip-hash-secret-not-real"
    assert hashes == {hash_ip(secret, "198.51.100.1"), hash_ip(secret, "198.51.100.2")}
