import os
from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from ai_desk.config import Environment, Settings
from ai_desk.main import create_app

# Nothing listens on port 1, so tests built on this URL never reach a database.
UNREACHABLE_DATABASE_URL = "postgresql+psycopg://x:x@127.0.0.1:1/x"

ClientFactory = Callable[..., TestClient]


@pytest.fixture
def make_client() -> Iterator[ClientFactory]:
    clients: list[TestClient] = []

    def factory(
        environment: Environment = "test", database_url: str = UNREACHABLE_DATABASE_URL
    ) -> TestClient:
        settings = Settings(database_url=database_url, environment=environment)
        client = TestClient(create_app(settings), raise_server_exceptions=False)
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
