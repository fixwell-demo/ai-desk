import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import uvicorn
from anthropic import AsyncAnthropic
from claude_replay import ReplayTransport, replay_client
from conftest import REPORTS_DIR, build_settings
from fastapi import FastAPI
from playwright.sync_api import Page, ViewportSize
from pytest_playwright.pytest_playwright import CreateContextCallback
from sqlalchemy import Engine

from ai_desk.main import create_app

VIEWPORTS: dict[str, ViewportSize] = {
    "phone": {"width": 375, "height": 812},
    "desktop": {"width": 1280, "height": 800},
}


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    # Playwright's sync API leaves an event loop running in the main thread for the rest of
    # the session, which breaks asyncio.run in any test that follows.
    items.sort(key=lambda item: item.get_closest_marker("e2e") is not None)


@contextmanager
def serve(
    database_url: str,
    claude_client: AsyncAnthropic | None,
    *,
    reports_dir: Path = REPORTS_DIR,
    app: FastAPI | None = None,
) -> Iterator[str]:
    """`app`: one that the caller has built, to look into its state or give it other settings."""
    if app is None:
        settings = build_settings(
            database_url=database_url, requests_per_minute=1000, reports_dir=reports_dir
        )
        app = create_app(settings, claude_client=claude_client)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("the app did not start")
            time.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture
def replay_app(runs_engine: Engine, database_url: str) -> Iterator[str]:
    """The app with no Claude client."""
    with serve(database_url, None) as url:
        yield url


@pytest.fixture
def live_app(runs_engine: Engine, database_url: str) -> Iterator[str]:
    """The app with a client that answers from a cassette."""
    transport = ReplayTransport("routine_quote")
    with serve(database_url, replay_client(transport)) as url:
        yield url
    assert transport.violations == []


@pytest.fixture(params=list(VIEWPORTS))
def viewport_name(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def problems() -> list[str]:
    """Script errors, console errors and CSP violations seen by the page."""
    return []


@pytest.fixture
def page(
    new_context: CreateContextCallback, viewport_name: str, problems: list[str]
) -> Iterator[Page]:
    """A page at each viewport that fails the test on any entry left in `problems`."""
    phone = viewport_name == "phone"
    context = new_context(viewport=VIEWPORTS[viewport_name], is_mobile=phone, has_touch=phone)
    page = context.new_page()
    page.on("pageerror", lambda error: problems.append(f"page error: {error}"))
    page.on(
        "console",
        lambda msg: problems.append(f"console: {msg.text}") if msg.type == "error" else None,
    )
    page.expose_function("reportViolation", lambda text: problems.append(f"CSP: {text}"))
    page.add_init_script(
        "document.addEventListener('securitypolicyviolation',"
        " e => window.reportViolation(e.violatedDirective + ' ' + e.blockedURI));"
    )
    yield page
    assert problems == []


@pytest.fixture
def screenshot(page: Page, viewport_name: str) -> Callable[[str], None]:
    directory = os.environ.get("E2E_SCREENSHOT_DIR")

    def save(name: str) -> None:
        if directory:
            page.screenshot(path=Path(directory) / f"{viewport_name}-{name}.png", full_page=True)

    return save
