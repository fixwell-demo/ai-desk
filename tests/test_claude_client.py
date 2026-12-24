import json
from pathlib import Path

import httpx2
import pytest
from claude_replay import CASSETTE_DIR, DUMMY_API_KEY, serialise_interaction
from conftest import UNREACHABLE_DATABASE_URL
from pydantic import SecretStr
from scenarios import SCENARIOS

from ai_desk.claude import create_client
from ai_desk.config import Settings
from ai_desk.triage.pricing import PRICES_PER_MTOK


def make_settings(**kwargs: str) -> Settings:
    return Settings.model_validate({"database_url": UNREACHABLE_DATABASE_URL, **kwargs})


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)


def test_settings_defaults() -> None:
    settings = make_settings()

    assert settings.anthropic_api_key is None
    assert settings.anthropic_model == "claude-haiku-5-5"


def test_settings_read_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", DUMMY_API_KEY)
    monkeypatch.setitem(PRICES_PER_MTOK, "another-model", PRICES_PER_MTOK["claude-haiku-5-5"])
    monkeypatch.setenv("ANTHROPIC_MODEL", "another-model")
    settings = make_settings()

    assert settings.anthropic_api_key == SecretStr(DUMMY_API_KEY)
    assert settings.anthropic_model == "another-model"
    assert DUMMY_API_KEY not in repr(settings)


@pytest.mark.parametrize("values", [{}, {"ANTHROPIC_API_KEY": ""}])
def test_no_client_without_key(values: dict[str, str]) -> None:
    assert create_client(make_settings(**values)) is None


def test_client_with_key() -> None:
    client = create_client(make_settings(ANTHROPIC_API_KEY=DUMMY_API_KEY))

    assert client is not None
    assert client.api_key == DUMMY_API_KEY
    assert client.timeout == 30.0
    assert client.max_retries == 0


def test_client_uses_the_given_http_client() -> None:
    http_client = httpx2.AsyncClient()

    client = create_client(make_settings(ANTHROPIC_API_KEY=DUMMY_API_KEY), http_client=http_client)

    assert client is not None
    assert client._client is http_client


def test_serialised_interaction_has_no_headers() -> None:
    response = httpx2.Response(
        200,
        json={"id": "msg_1"},
        headers={"x-api-key": DUMMY_API_KEY, "set-cookie": "session=1", "request-id": "req_1"},
    )

    serialised = serialise_interaction(response)

    assert serialised == {"response": {"status": 200, "body": {"id": "msg_1"}}}


def test_every_scenario_has_a_cassette_without_headers() -> None:
    files = sorted(path.stem for path in CASSETTE_DIR.glob("*.json"))

    assert files == sorted(scenario.name for scenario in SCENARIOS)
    for path in Path(CASSETTE_DIR).glob("*.json"):
        cassette = json.loads(path.read_text(encoding="utf-8"))
        assert cassette["name"] == path.stem
        for interaction in cassette["interactions"]:
            assert set(interaction.get("response", {})) <= {"status", "body"}
