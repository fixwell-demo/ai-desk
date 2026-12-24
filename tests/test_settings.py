from decimal import Decimal

import pytest
from pydantic import ValidationError

from ai_desk.config import Settings

VARIABLES = (
    "APP_ENV",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_MODEL",
    "DAILY_BUDGET_USD",
    "LIVE_RUNS_PER_HOUR",
    "REQUESTS_PER_MINUTE",
    "IP_HASH_SECRET",
    "REPORTS_DIR",
    "HMAC_SECRET_AUTOMATION",
    "HMAC_SECRET_OPS_APP",
    "MCP_DB_READONLY_URL",
    "CLIENT_IP_HEADER",
    "PUBLIC_BASE_URL",
)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:db-password-not-real@h/d")


def _settings() -> Settings:
    return Settings()  # pyright: ignore[reportCallIssue]


def test_defaults() -> None:
    settings = _settings()

    assert settings.daily_budget_usd == Decimal("0.25")
    assert settings.live_runs_per_hour == 5
    assert settings.requests_per_minute == 30
    assert settings.ip_hash_secret is None
    assert settings.mcp_db_readonly_url is None
    assert (settings.reports_dir / "2026-12-24-selfcheck.json").is_file()


def test_environment_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DAILY_BUDGET_USD", "1.5")
    monkeypatch.setenv("LIVE_RUNS_PER_HOUR", "2")
    monkeypatch.setenv("REQUESTS_PER_MINUTE", "7")
    monkeypatch.setenv("IP_HASH_SECRET", "secret-not-real")

    settings = _settings()

    assert settings.daily_budget_usd == Decimal("1.5")
    assert settings.live_runs_per_hour == 2
    assert settings.requests_per_minute == 7
    assert settings.ip_hash_secret is not None
    assert settings.ip_hash_secret.get_secret_value() == "secret-not-real"


def test_empty_strings_mean_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in VARIABLES[1:]:
        monkeypatch.setenv(name, "")

    settings = _settings()

    assert settings.anthropic_api_key is None
    assert settings.daily_budget_usd == Decimal("0.25")
    assert settings.live_runs_per_hour == 5
    assert settings.requests_per_minute == 30
    assert settings.ip_hash_secret is None
    assert settings.mcp_db_readonly_url is None


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("DAILY_BUDGET_USD", "-1"),
        ("DAILY_BUDGET_USD", "Infinity"),
        ("LIVE_RUNS_PER_HOUR", "-1"),
        ("REQUESTS_PER_MINUTE", "0"),
    ],
)
def test_nonsense_limits_are_rejected(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError):
        _settings()


@pytest.mark.parametrize("secret", [None, ""])
def test_production_needs_an_ip_hash_secret(
    monkeypatch: pytest.MonkeyPatch, secret: str | None
) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "api-key-not-real")
    if secret is not None:
        monkeypatch.setenv("IP_HASH_SECRET", secret)

    with pytest.raises(ValidationError) as error:
        _settings()

    message = str(error.value)
    assert "IP_HASH_SECRET" in message
    assert "api-key-not-real" not in message
    assert "db-password-not-real" not in message


def test_empty_model_is_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "")

    assert _settings().anthropic_model == "claude-haiku-5-5"


def test_unpriced_model_fails_at_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "some-other-model")

    with pytest.raises(ValidationError, match="ANTHROPIC_MODEL"):
        _settings()


def test_signing_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _settings().hmac_secret_automation is None
    monkeypatch.setenv("HMAC_SECRET_AUTOMATION", "")
    monkeypatch.setenv("HMAC_SECRET_OPS_APP", "test-secret-not-real-0000000000000000")

    settings = _settings()

    assert settings.hmac_secret_automation is None
    assert settings.hmac_secret_ops_app is not None
    assert "test-secret" not in repr(settings)


@pytest.mark.parametrize("name", ["HMAC_SECRET_AUTOMATION", "HMAC_SECRET_OPS_APP"])
def test_a_short_signing_secret_fails_at_startup(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv(name, "short-secret-not-real-000000000")

    with pytest.raises(ValidationError) as error:
        _settings()

    assert name in str(error.value)
    assert "short-secret" not in str(error.value)


def test_the_two_signing_secrets_must_differ(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HMAC_SECRET_AUTOMATION", "HMAC_SECRET_OPS_APP"):
        monkeypatch.setenv(name, "test-secret-not-real-0000000000000000")

    with pytest.raises(ValidationError) as error:
        _settings()

    assert "test-secret" not in str(error.value)


def test_the_read_only_url_is_kept_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "postgresql+psycopg://reader:mcp-password-not-real@h/d"
    monkeypatch.setenv("MCP_DB_READONLY_URL", url)

    settings = _settings()

    assert settings.mcp_db_readonly_url is not None
    assert settings.mcp_db_readonly_url.get_secret_value() == url
    assert "mcp-password-not-real" not in repr(settings)


@pytest.mark.parametrize("name", ["CLIENT_IP_HEADER", "PUBLIC_BASE_URL"])
def test_proxy_settings_are_unset_when_empty(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv(name, "")

    assert _settings().client_ip_header is None
    assert _settings().public_base_url is None


def test_client_ip_header_is_lower_cased(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLIENT_IP_HEADER", "Cf-Connecting-IP")

    assert _settings().client_ip_header == "cf-connecting-ip"


@pytest.mark.parametrize("value", ["two words", "name:", "a,b", "-leading", "naïve"])
def test_client_ip_header_is_a_header_name(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("CLIENT_IP_HEADER", value)

    with pytest.raises(ValidationError, match="CLIENT_IP_HEADER"):
        _settings()


@pytest.mark.parametrize(
    ("environment", "value"),
    [
        ("production", "https://ai.example.com"),
        ("production", "https://ai.example.com:8443"),
        ("local", "http://localhost:8600"),
    ],
)
def test_public_base_url(monkeypatch: pytest.MonkeyPatch, environment: str, value: str) -> None:
    monkeypatch.setenv("APP_ENV", environment)
    monkeypatch.setenv("IP_HASH_SECRET", "secret-not-real")
    monkeypatch.setenv("PUBLIC_BASE_URL", value)

    assert _settings().public_base_url == value


@pytest.mark.parametrize(
    ("environment", "value"),
    [
        ("production", "http://ai.example.com"),
        ("local", "ai.example.com"),
        ("local", "https://ai.example.com/"),
        ("local", "https://ai.example.com/mcp"),
        ("local", "https://user@ai.example.com"),
        ("local", "ftp://ai.example.com"),
    ],
)
def test_public_base_url_is_an_origin(
    monkeypatch: pytest.MonkeyPatch, environment: str, value: str
) -> None:
    monkeypatch.setenv("APP_ENV", environment)
    monkeypatch.setenv("IP_HASH_SECRET", "secret-not-real")
    monkeypatch.setenv("PUBLIC_BASE_URL", value)

    with pytest.raises(ValidationError, match="PUBLIC_BASE_URL"):
        _settings()
