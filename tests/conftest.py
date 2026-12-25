import ipaddress
import os
import socket
import tempfile
import time
from collections.abc import Callable, Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from anthropic import AsyncAnthropic
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, make_url, text

from ai_desk.config import Environment, Settings
from ai_desk.main import create_app
from ai_desk.tenants.login_role import ensure_login_role
from ai_desk.tenants.seed import seed

# Demo tokens of the MCP server, for tests only.
FIXWELL_TOKEN = "test-only-token-fixwell-00000000"  # noqa: S105
HARBOURSIDE_TOKEN = "test-only-token-harbourside-0000"  # noqa: S105
# Roles belong to the whole cluster: not the name a development setup or another test uses.
MCP_ROLE = "ai_desk_mcp_app_test"
MCP_ROLE_PASSWORD = "test-only-mcp-password"  # noqa: S105

# Nothing listens on port 1, so tests built on this URL never reach a database.
UNREACHABLE_DATABASE_URL = "postgresql+psycopg://x:x@127.0.0.1:1/x"
ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"
REPORTS_DIR = Path(__file__).resolve().parents[1] / "reports"

# Outside the checkout. Tests that store a file give a directory of their own.
UNUSED_UPLOAD_DIR = Path(tempfile.gettempdir()) / "ai-desk-test-uploads"

ClientFactory = Callable[..., TestClient]


class NetworkBlocked(RuntimeError):
    pass


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


@pytest.fixture(autouse=True, scope="session")
def no_way_to_spend_money() -> Iterator[None]:
    """No credentials from the environment, and no connection that leaves this machine."""
    connect = socket.socket.connect
    connect_ex = socket.socket.connect_ex
    getaddrinfo = socket.getaddrinfo

    def check(sock: socket.socket, address: Any) -> None:
        internet = sock.family in (socket.AF_INET, socket.AF_INET6)
        if internet and not _is_loopback(address[0]):
            raise NetworkBlocked(f"tests may not connect to {address[0]}")

    def guarded_connect(sock: socket.socket, address: Any) -> None:
        check(sock, address)
        connect(sock, address)

    def guarded_connect_ex(sock: socket.socket, address: Any) -> int:
        check(sock, address)
        return connect_ex(sock, address)

    def guarded_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        # Looking a name up already leaves the machine.
        name = host.decode() if isinstance(host, bytes) else host
        if name is not None and not _is_loopback(name) and not _is_address(name):
            raise NetworkBlocked(f"tests may not look up {name}")
        return getaddrinfo(host, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        for name in list(os.environ):
            if name.startswith("ANTHROPIC_") or name.upper().endswith("_PROXY"):
                patch.delenv(name)
        patch.setattr(socket.socket, "connect", guarded_connect)
        patch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
        patch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
        yield


def build_settings(
    environment: Environment = "test",
    database_url: str = UNREACHABLE_DATABASE_URL,
    *,
    daily_budget_usd: Decimal = Decimal("0.25"),
    live_runs_per_hour: int = 5,
    requests_per_minute: int = 30,
    reports_dir: Path = REPORTS_DIR,
    hmac_secrets: dict[str, str] | None = None,
    mcp_db_readonly_url: str | None = None,
    mcp_token_fixwell: str | None = None,
    mcp_token_harbourside: str | None = None,
    public_hosts: str = "localhost,127.0.0.1",
    upload_dir: Path = UNUSED_UPLOAD_DIR,
    client_ip_header: str | None = None,
    public_base_url: str | None = None,
    hub_origins: str = "",
) -> Settings:
    secrets = {name: SecretStr(value) for name, value in (hmac_secrets or {}).items()}
    # Every value that .env could supply is pinned. Above all the key: no test may
    # build a client that reaches the live API.
    return Settings(
        database_url=database_url,
        mcp_db_readonly_url=SecretStr(mcp_db_readonly_url) if mcp_db_readonly_url else None,
        mcp_token_fixwell=SecretStr(mcp_token_fixwell) if mcp_token_fixwell else None,
        mcp_token_harbourside=SecretStr(mcp_token_harbourside) if mcp_token_harbourside else None,
        public_hosts=public_hosts,
        client_ip_header=client_ip_header,
        public_base_url=public_base_url,
        hub_origins=hub_origins,
        environment=environment,
        anthropic_api_key=None,
        anthropic_model="claude-haiku-5-5",
        daily_budget_usd=daily_budget_usd,
        live_runs_per_hour=live_runs_per_hour,
        requests_per_minute=requests_per_minute,
        ip_hash_secret=SecretStr("test-ip-hash-secret-not-real"),
        reports_dir=reports_dir,
        upload_dir=upload_dir,
        hmac_secret_automation=secrets.get("automation"),
        hmac_secret_ops_app=secrets.get("ops-app"),
    )


@pytest.fixture
def make_client(tmp_path: Path) -> Iterator[ClientFactory]:
    clients: list[TestClient] = []

    def factory(
        environment: Environment = "test",
        database_url: str = UNREACHABLE_DATABASE_URL,
        *,
        claude_client: AsyncAnthropic | None = None,
        client_ip: str = "203.0.113.7",
        daily_budget_usd: Decimal = Decimal("0.25"),
        live_runs_per_hour: int = 5,
        requests_per_minute: int = 30,
        reports_dir: Path = REPORTS_DIR,
        hmac_secrets: dict[str, str] | None = None,
        clock: Callable[[], float] = time.time,
        upload_dir: Path = tmp_path / "uploads",
        client_ip_header: str | None = None,
        public_base_url: str | None = None,
        hub_origins: str = "",
        **mcp: str | None,
    ) -> TestClient:
        settings = build_settings(
            environment,
            database_url,
            daily_budget_usd=daily_budget_usd,
            live_runs_per_hour=live_runs_per_hour,
            requests_per_minute=requests_per_minute,
            reports_dir=reports_dir,
            hmac_secrets=hmac_secrets,
            upload_dir=upload_dir,
            client_ip_header=client_ip_header,
            public_base_url=public_base_url,
            hub_origins=hub_origins,
            **mcp,  # pyright: ignore[reportArgumentType]
        )
        client = TestClient(
            create_app(settings, claude_client=claude_client, clock=clock),
            raise_server_exceptions=False,
            client=(client_ip, 50000),
        )
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def client(make_client: ClientFactory) -> TestClient:
    return make_client()


@pytest.fixture
def database_url() -> str:
    # A missing variable must fail the run, never skip it.
    return os.environ["DATABASE_URL"]


@pytest.fixture
def runs_engine(database_url: str) -> Iterator[Engine]:
    """A migrated database with empty run tables."""
    command.upgrade(Config(ALEMBIC_INI), "head")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE triage_runs, extraction_runs CASCADE"))
    yield engine
    engine.dispose()


def role_url(database_url: str, role: str = MCP_ROLE, password: str = MCP_ROLE_PASSWORD) -> str:
    url = make_url(database_url).set(username=role, password=password)
    return url.render_as_string(hide_password=False)


@pytest.fixture
def tenants_engine(database_url: str) -> Iterator[Engine]:
    """The migrating user, on a migrated database seeded with both tenants."""
    command.upgrade(Config(ALEMBIC_INI), "head")
    engine = create_engine(database_url)
    seed(engine, reset=True)
    yield engine
    engine.dispose()


@pytest.fixture
def mcp_db_url(tenants_engine: Engine, database_url: str) -> Iterator[str]:
    """The URL of the read-only login, as the MCP server gets it."""
    url = role_url(database_url)
    ensure_login_role(tenants_engine, url)
    yield url
    with tenants_engine.begin() as connection:
        connection.execute(text(f"DROP ROLE {MCP_ROLE}"))
