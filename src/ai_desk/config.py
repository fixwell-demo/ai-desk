import re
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
MIN_MCP_TOKEN_LENGTH = 24
# The characters of a bearer token (RFC 6750): safe in a header and in the command the demo shows.
BEARER_TOKEN = re.compile(r"[A-Za-z0-9._~+/-]+=*")
# A host name or address, with or without a port. No scheme, path or wildcard.
HOST = re.compile(r"(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?")
# An origin: scheme and host, with or without a port, and nothing after them.
BASE_URL = re.compile(rf"(?:https|http)://(?:{HOST.pattern})")
HEADER_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
DEFAULT_PUBLIC_HOSTS = "localhost,127.0.0.1"
DEFAULT_HUB_ORIGINS = "https://fixwelldemo.com"
PACKAGE_DIR = Path(__file__).resolve().parent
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
    # The demo credentials of the MCP server, one per company. Published on its demo page.
    mcp_token_fixwell: SecretStr | None = Field(default=None, validation_alias="MCP_TOKEN_FIXWELL")
    mcp_token_harbourside: SecretStr | None = Field(
        default=None, validation_alias="MCP_TOKEN_HARBOURSIDE"
    )
    # The names the deployment answers to, comma-separated. /mcp refuses any other Host.
    public_hosts: str = Field(default=DEFAULT_PUBLIC_HOSTS, validation_alias="PUBLIC_HOSTS")
    # Where visitors reach the deployment, for the addresses its pages show. Unset: as the
    # request came in, which behind a proxy that ends TLS says http.
    public_base_url: str | None = Field(default=None, validation_alias="PUBLIC_BASE_URL")
    # The origins whose pages may read /demo/runs from a browser, comma-separated.
    hub_origins: str = Field(default=DEFAULT_HUB_ORIGINS, validation_alias="HUB_ORIGINS")
    # The request header in which a proxy in front names the visitor's address. Only for a
    # proxy that overwrites it: a visitor who can set it picks their own rate limit.
    client_ip_header: str | None = Field(default=None, validation_alias="CLIENT_IP_HEADER")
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

    # Where uploaded documents are kept until they are purged.
    upload_dir: Path = Field(default=Path("uploads"), validation_alias="UPLOAD_DIR")

    @field_validator(
        "anthropic_model",
        "daily_budget_usd",
        "live_runs_per_hour",
        "requests_per_minute",
        "reports_dir",
        "upload_dir",
        "public_hosts",
        "hub_origins",
        mode="before",
    )
    @classmethod
    def _empty_is_the_default(cls, value: object) -> object:
        if value == "":
            raise PydanticUseDefault
        return value

    @field_validator(
        "mcp_db_readonly_url",
        "mcp_token_fixwell",
        "mcp_token_harbourside",
        "anthropic_api_key",
        "ip_hash_secret",
        "hmac_secret_automation",
        "hmac_secret_ops_app",
        "public_base_url",
        "client_ip_header",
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

    @field_validator("mcp_token_fixwell", "mcp_token_harbourside")
    @classmethod
    def _usable_token(cls, token: SecretStr | None) -> SecretStr | None:
        if token is None:
            return token
        value = token.get_secret_value()
        if len(value) < MIN_MCP_TOKEN_LENGTH or not BEARER_TOKEN.fullmatch(value):
            raise ValueError(
                f"must be at least {MIN_MCP_TOKEN_LENGTH} characters that a bearer token may hold"
            )
        return token

    @field_validator("public_hosts")
    @classmethod
    def _host_names(cls, hosts: str) -> str:
        names = [name.strip() for name in hosts.split(",") if name.strip()]
        if not names or not all(HOST.fullmatch(name) for name in names):
            raise ValueError("PUBLIC_HOSTS must be host names, comma-separated")
        return ",".join(names)

    @field_validator("hub_origins")
    @classmethod
    def _origins(cls, value: str) -> str:
        # As a browser sends them: lower case, and nothing after the host. No wildcard.
        origins = [origin.strip().lower() for origin in value.split(",") if origin.strip()]
        if not origins or not all(BASE_URL.fullmatch(origin) for origin in origins):
            raise ValueError("HUB_ORIGINS must be origins such as https://<host>, comma-separated")
        return ",".join(origins)

    @field_validator("client_ip_header")
    @classmethod
    def _header_name(cls, name: str | None) -> str | None:
        if name is None:
            return None
        lowered = name.lower()
        if not HEADER_NAME.fullmatch(lowered):
            raise ValueError("CLIENT_IP_HEADER must be the name of a header")
        return lowered

    @field_validator("public_base_url")
    @classmethod
    def _origin(cls, url: str | None) -> str | None:
        if url is not None and not BASE_URL.fullmatch(url):
            raise ValueError("PUBLIC_BASE_URL must be https://<host>, with no path")
        return url

    @model_validator(mode="after")
    def _production_is_served_over_tls(self) -> Self:
        url = self.public_base_url
        if self.environment == "production" and url is not None and url.startswith("http:"):
            raise ValueError("PUBLIC_BASE_URL must be https in production")
        return self

    @property
    def public_host_list(self) -> list[str]:
        return self.public_hosts.split(",")

    @property
    def hub_origin_list(self) -> list[str]:
        return self.hub_origins.split(",")

    @field_validator("upload_dir")
    @classmethod
    def _outside_the_package(cls, directory: Path) -> Path:
        # Nothing uploaded may land where code is imported or static files are served from.
        if directory.resolve().is_relative_to(PACKAGE_DIR):
            raise ValueError("UPLOAD_DIR must be outside the application package")
        return directory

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
    def _each_company_its_own_token(self) -> Self:
        # The token is all that says whose records are read.
        fixwell = self.mcp_token_fixwell
        if fixwell is not None and fixwell == self.mcp_token_harbourside:
            raise ValueError("MCP_TOKEN_FIXWELL and MCP_TOKEN_HARBOURSIDE must differ")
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
