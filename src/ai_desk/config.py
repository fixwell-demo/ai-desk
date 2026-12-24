from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_core import PydanticUseDefault
from pydantic_settings import BaseSettings, SettingsConfigDict

from ai_desk.triage.pricing import PRICES_PER_MTOK

Environment = Literal["local", "test", "production"]

# `reports/` of a source checkout: an installed package has to be told.
MIN_HMAC_SECRET_LENGTH = 32
REPOSITORY_REPORTS = Path(__file__).resolve().parents[2] / "reports"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        validate_by_name=True,
        validate_by_alias=True,
        # A validation error must not print the database URL, which holds a password.
        hide_input_in_errors=True,
    )

    database_url: str = Field(validation_alias="DATABASE_URL")
    # The login of the MCP server, which may only read its views. Without one there is none.
    mcp_db_readonly_url: SecretStr | None = Field(
        default=None, validation_alias="MCP_DB_READONLY_URL"
    )
    environment: Environment = Field(default="local", validation_alias="APP_ENV")
    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    anthropic_model: str = Field(default="claude-haiku-5-5", validation_alias="ANTHROPIC_MODEL")

    # Caps on what live triage may cost and how often it may be asked for.
    daily_budget_usd: Decimal = Field(
        default=Decimal("0.25"), ge=0, validation_alias="DAILY_BUDGET_USD"
    )
    live_runs_per_hour: int = Field(default=5, ge=0, validation_alias="LIVE_RUNS_PER_HOUR")
    requests_per_minute: int = Field(default=30, ge=1, validation_alias="REQUESTS_PER_MINUTE")
    ip_hash_secret: SecretStr | None = Field(default=None, validation_alias="IP_HASH_SECRET")

    # One per neighbouring service that signs its requests. Without one, it is refused.
    hmac_secret_automation: SecretStr | None = Field(
        default=None, validation_alias="HMAC_SECRET_AUTOMATION"
    )
    hmac_secret_ops_app: SecretStr | None = Field(
        default=None, validation_alias="HMAC_SECRET_OPS_APP"
    )

    # Published evaluation reports, read at startup.
    reports_dir: Path = Field(default=REPOSITORY_REPORTS, validation_alias="REPORTS_DIR")

    @field_validator(
        "anthropic_model",
        "daily_budget_usd",
        "live_runs_per_hour",
        "requests_per_minute",
        "reports_dir",
        mode="before",
    )
    @classmethod
    def _empty_is_the_default(cls, value: object) -> object:
        if value == "":
            raise PydanticUseDefault
        return value

    @field_validator(
        "mcp_db_readonly_url",
        "anthropic_api_key",
        "ip_hash_secret",
        "hmac_secret_automation",
        "hmac_secret_ops_app",
        mode="before",
    )
    @classmethod
    def _empty_key_is_not_set(cls, value: object) -> object:
        # .env.example ships the variable with an empty value.
        return None if value == "" else value

    @field_validator("hmac_secret_automation", "hmac_secret_ops_app")
    @classmethod
    def _long_enough(cls, secret: SecretStr | None) -> SecretStr | None:
        if secret is not None and len(secret.get_secret_value()) < MIN_HMAC_SECRET_LENGTH:
            raise ValueError(f"must be at least {MIN_HMAC_SECRET_LENGTH} characters")
        return secret

    @field_validator("anthropic_model")
    @classmethod
    def _model_has_a_price(cls, model: str) -> str:
        # Without a price no cost can be counted: better found at startup than per request.
        if model not in PRICES_PER_MTOK:
            raise ValueError("ANTHROPIC_MODEL has no entry in the pricing table")
        return model

    @model_validator(mode="after")
    def _each_client_its_own_secret(self) -> Self:
        # A shared one would let either service sign as the other.
        automation = self.hmac_secret_automation
        if automation is not None and automation == self.hmac_secret_ops_app:
            raise ValueError("HMAC_SECRET_AUTOMATION and HMAC_SECRET_OPS_APP must differ")
        return self

    @model_validator(mode="after")
    def _production_needs_a_stable_secret(self) -> Self:
        if self.environment == "production" and self.ip_hash_secret is None:
            raise ValueError("IP_HASH_SECRET must be set in production")
        return self


@lru_cache
def get_settings() -> Settings:
    # Required fields come from the environment, which the type checker cannot see.
    return Settings()  # pyright: ignore[reportCallIssue]
