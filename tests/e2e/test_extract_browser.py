import importlib.util
import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from claude_replay import replay_client
from conftest import build_settings
from documents_support import cassette, counted, make_pdf
from playwright.sync_api import Browser, Page, Route, expect
from sqlalchemy import Engine

from ai_desk.documents.files import inspect_file
from ai_desk.documents.samples import load_document_samples
from ai_desk.main import create_app
from ai_desk.replay import ReplayTransport

from .conftest import serve

pytestmark = [pytest.mark.e2e, pytest.mark.integration]

Screenshot = Callable[[str], None]

SAMPLES = load_document_samples()
SCAN = SAMPLES["subcontractor-invoice"].path
SUBMIT = "Extract fields"


@pytest.fixture
def cassette_app(runs_engine: Engine, database_url: str, tmp_path: Path) -> Iterator[str]:
    """The app with a client that answers one upload from a cassette."""
    transport = ReplayTransport(cassette("extraction_ok"))
    settings = build_settings(
        database_url=database_url, requests_per_minute=1000, upload_dir=tmp_path / "uploads"
    )
    app = create_app(settings, claude_client=replay_client(transport))
    with serve(database_url, None, app=app) as url:
        yield url
    assert transport.violations == []


def assert_fits(page: Page) -> None:
    assert page.viewport_size is not None
    width = page.evaluate("document.documentElement.scrollWidth")
    assert width <= page.viewport_size["width"]
    clipped = page.evaluate(
        "[...document.querySelectorAll('main *')]"
        ".filter(node => node.scrollWidth > node.clientWidth + 1 && node.clientWidth > 0)"
        ".map(node => node.outerHTML.slice(0, 200))"
    )
    assert clipped == []


def submit(page: Page) -> None:
    page.get_by_role("button", name=SUBMIT).click()


def assert_image_shown(page: Page) -> None:
    image = page.locator("#result .document img")
    expect(image).to_be_visible()
    page.wait_for_function(
        "() => { const i = document.querySelector('#result .document img');"
        " return i.complete && i.naturalWidth > 0; }"
    )
    box = image.bounding_box()
    column = page.locator("#result .document").bounding_box()
    assert box and column
    assert box["width"] > 100
    assert box["x"] + box["width"] <= column["x"] + column["width"] + 1


def test_page_loads(page: Page, replay_app: str, screenshot: Screenshot) -> None:
    page.goto(f"{replay_app}/extract")

    expect(page.get_by_text("Fictional company, demo data")).to_be_visible()
    expect(page.get_by_role("button", name=SUBMIT)).to_be_enabled()
    expect(page.locator("#file")).to_be_hidden()
    expect(page.locator("#result")).to_be_empty()
    for image in page.locator("form img").all():
        assert image.get_attribute("alt")
        assert image.evaluate("node => node.complete && node.naturalWidth > 0")
    assert_fits(page)
    screenshot("extract-empty")


@pytest.mark.parametrize("sample_id", list(SAMPLES))
def test_replay_of_a_sample(
    page: Page, replay_app: str, screenshot: Screenshot, sample_id: str
) -> None:
    sample = SAMPLES[sample_id]
    result = sample.stored_run.result
    page.goto(f"{replay_app}/extract")
    page.get_by_label(sample.label).check()
    submit(page)

    shown = page.locator("#result")
    expect(shown.locator(".banner")).to_contain_text("Replay: this is a stored earlier model run")
    if sample.media_type == "application/pdf":
        link = shown.get_by_role("link", name="Open the PDF")
        expect(link).to_have_attribute("href", f"/sample-documents/{sample_id}")
        expect(shown.get_by_text("2 pages")).to_be_visible()
    else:
        assert_image_shown(page)
    assert result.vendor_name is not None
    expect(shown.locator(".fields").get_by_text(result.vendor_name, exact=True)).to_be_visible()
    expect(shown.locator(".records tbody tr")).to_have_count(len(result.line_items))
    expect(shown.locator(".checks li")).to_have_count(6)
    failed = shown.locator(".checks li", has_text="Failed")
    if sample_id == "invoice-wrong-total":
        expect(failed).to_have_count(1)
        expect(failed).to_contain_text("the printed total is 232.00")
    else:
        expect(failed).to_have_count(0)
    if sample_id == "job-sheet":
        expect(shown.locator(".fields").get_by_text("not found").first).to_be_visible()
        expect(shown.locator(".checks li", has_text="Not checkable").first).to_be_visible()
    heading = f"Figures of the stored run, recorded {sample.stored_run.recorded_on}"
    expect(shown.get_by_role("heading", name=heading)).to_be_visible()
    assert_fits(page)
    screenshot(f"extract-{sample_id}")


def test_a_stored_example_says_so_and_has_no_figures(page: Page, replay_app: str) -> None:
    sample = SAMPLES["subcontractor-invoice"]
    answer = {
        "mode": "replay",
        "reason": "no_api_key",
        "stored_run_source": "example",
        "stored_run_recorded_on": None,
        "status": "ok",
        "document": {
            "url": f"/sample-documents/{sample.id}",
            "media_type": sample.media_type,
            "pages": 1,
            "size_bytes": 1,
        },
        "result": sample.stored_run.result.model_dump(mode="json"),
        "checks": [],
        "model": None,
        "usage": None,
        "cost_usd": None,
        "latency_ms": None,
    }
    page.route("**/api/extract", lambda route: route.fulfill(json=answer))
    page.goto(f"{replay_app}/extract")
    page.get_by_label(sample.label).check()
    submit(page)

    shown = page.locator("#result")
    expect(shown.locator(".banner")).to_contain_text("Stored example")
    expect(shown.get_by_text("No figures: this example was not run.")).to_be_visible()
    assert_fits(page)


def test_live_upload(page: Page, cassette_app: str, screenshot: Screenshot) -> None:
    page.goto(f"{cassette_app}/extract")
    page.get_by_label("Upload my own").check()
    page.get_by_label("Your document").set_input_files(SCAN)
    submit(page)

    shown = page.locator("#result")
    expect(shown.locator(".banner")).to_have_text(re.compile("^Live run:"))
    assert_image_shown(page)
    assert (shown.locator(".document img").get_attribute("src") or "").startswith("/documents/")
    expect(shown.get_by_role("heading", name="Figures for this run")).to_be_visible()
    expect(shown.get_by_text("$0.000400", exact=True)).to_be_visible()
    assert_fits(page)
    screenshot("extract-live")


def test_upload_without_a_model(page: Page, replay_app: str, screenshot: Screenshot) -> None:
    page.goto(f"{replay_app}/extract")
    page.get_by_label("Upload my own").check()
    page.get_by_label("Your document").set_input_files(SCAN)
    submit(page)

    shown = page.locator("#result")
    expect(shown.locator(".banner")).to_have_text(
        re.compile("^Live runs are not available right now")
    )
    expect(shown.locator("img, dl, table")).to_have_count(0)
    assert_fits(page)
    screenshot("extract-unavailable")


def test_rejected_upload(
    page: Page, cassette_app: str, problems: list[str], screenshot: Screenshot
) -> None:
    page.goto(f"{cassette_app}/extract")
    page.get_by_label("Upload my own").check()
    page.get_by_label("Your document").set_input_files(
        {"name": "notes.png", "mimeType": "image/png", "buffer": b"just some words"}
    )
    submit(page)

    expect(page.locator("#result")).to_have_text("Only PNG, JPEG and PDF files can be read.")
    expect(page.get_by_role("button", name=SUBMIT)).to_be_enabled()
    assert_fits(page)
    screenshot("extract-rejected")
    problems[:] = [p for p in problems if not p.startswith("console: Failed to load resource")]


def test_rejected_pdf(
    page: Page, cassette_app: str, problems: list[str], screenshot: Screenshot
) -> None:
    page.goto(f"{cassette_app}/extract")
    page.get_by_label("Upload my own").check()
    page.get_by_label("Your document").set_input_files(
        {"name": "a.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.7\nbroken\n%%EOF"}
    )
    submit(page)

    expect(page.locator("#result")).to_contain_text("The file could not be read")
    expect(page.locator("#result")).to_contain_text(
        "Try a photo or screenshot of the page instead."
    )
    assert_fits(page)
    screenshot("extract-rejected-pdf")
    problems[:] = [p for p in problems if not p.startswith("console: Failed to load resource")]


@pytest.mark.parametrize("viewport_name", ["phone"])
def test_upload_hint_fits_with_a_wide_font(page: Page, replay_app: str) -> None:
    page.set_viewport_size({"width": 320, "height": 640})
    page.goto(f"{replay_app}/extract")
    page.get_by_label("Upload my own").check()
    expect(page.locator("#file-hint")).to_contain_text("a simple PDF of up to 5 pages")

    page.evaluate("document.body.style.fontFamily = \"Verdana, 'DejaVu Sans', sans-serif\"")

    assert_fits(page)


def test_no_file_chosen(page: Page, cassette_app: str) -> None:
    page.goto(f"{cassette_app}/extract")
    page.get_by_label("Upload my own").check()
    submit(page)

    expect(page.locator("#result")).to_have_text("Choose a file first.")


@pytest.fixture
def oversize_app(runs_engine: Engine, database_url: str, tmp_path: Path) -> Iterator[str]:
    """The count comes back over the allowance, so nothing more is asked."""
    transport = ReplayTransport([counted(999_999)])
    settings = build_settings(
        database_url=database_url, requests_per_minute=1000, upload_dir=tmp_path / "uploads"
    )
    app = create_app(settings, claude_client=replay_client(transport))
    with serve(database_url, None, app=app) as url:
        yield url
    assert transport.violations == []


def test_a_document_over_the_allowance(
    page: Page, oversize_app: str, screenshot: Screenshot
) -> None:
    page.goto(f"{oversize_app}/extract")
    page.get_by_label("Upload my own").check()
    page.get_by_label("Your document").set_input_files(SCAN)
    submit(page)

    expect(page.locator("#result")).to_have_text("This document is larger than the demo allows.")
    assert_fits(page)
    screenshot("extract-too-many-tokens")


def _generator() -> ModuleType:
    script = Path(__file__).resolve().parents[2] / "scripts" / "make_sample_documents.py"
    spec = importlib.util.spec_from_file_location("make_sample_documents", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("pages", [1, 5])
def test_a_pdf_printed_by_the_browser_is_accepted(browser: Browser, pages: int) -> None:
    generator = _generator()
    sheets = "".join(
        f"<div class=paper style='break-after:page'><h1>Sheet {number}</h1>"
        "<p><a href='https://example.com/'>a link</a></p></div>"
        for number in range(1, pages + 1)
    )
    context = browser.new_context()
    sheet = context.new_page()
    sheet.set_content(generator.page(sheets, generator.JOB_SHEET_STYLE))
    data = sheet.pdf(format="A5", print_background=True)
    context.close()

    assert inspect_file(data).pages == pages


def hostile_response(url: str) -> dict[str, Any]:
    attack = '<img src=x onerror="window.__xss=1">'
    long_word = "x" * 110
    stored = SAMPLES["subcontractor-invoice"].stored_run.result.model_dump(mode="json")
    stored |= {
        "vendor_name": attack,
        "customer_name": long_word,
        "notes": f"{attack} {long_word}",
        "total": "-999999999.99",
        "unreadable": [attack],
        "line_items": [
            {
                "description": f"{attack}{long_word}",
                "quantity": "999999999.99",
                "unit_price": "999999999.99",
                "amount": "999999999.99",
            }
        ],
    }
    return {
        "mode": "live",
        "reason": "live",
        "status": "ok",
        "document": {"url": url, "media_type": "image/png", "pages": 1, "size_bytes": 1},
        "result": stored,
        "checks": [{"name": "total_adds_up", "passed": False, "detail": attack}],
        "model": long_word,
        "usage": None,
        "cost_usd": None,
        "latency_ms": None,
    }


@pytest.mark.parametrize(
    "url", ["/sample-documents/till-receipt", "https://evil.example/a.png", "javascript:alert(1)"]
)
def test_model_text_is_never_markup(page: Page, replay_app: str, url: str) -> None:
    page.route("**/api/extract", lambda route: route.fulfill(json=hostile_response(url)))
    page.goto(f"{replay_app}/extract")
    submit(page)

    shown = page.locator("#result")
    attack = '<img src=x onerror="window.__xss=1">'
    expect(shown.locator(".fields").get_by_text(attack, exact=True).first).to_be_visible()
    own = url.startswith("/sample-documents/")
    expect(shown.locator("img")).to_have_count(1 if own else 0)
    assert page.evaluate("window.__xss") is None
    assert_fits(page)


def _json_answer(status: int, body: Any, headers: dict[str, str] | None = None) -> Any:
    def answer(route: Route) -> None:
        route.fulfill(
            status=status,
            headers=headers or {},
            content_type="application/json",
            body=json.dumps(body),
        )

    return answer


@pytest.mark.parametrize(
    ("answer", "text"),
    [
        (
            _json_answer(429, {"detail": "Too many requests"}, {"Retry-After": "42"}),
            "Too many requests. Try again in 42 seconds.",
        ),
        (_json_answer(413, {"detail": "Request body too large"}), "The file is larger than 5 MB."),
        (_json_answer(500, {}), "Something went wrong. Please try again."),
        (
            lambda route: route.abort(),
            "Could not reach the server. Check your connection and try again.",
        ),
    ],
    ids=["rate-limited", "too-large", "server-error", "offline"],
)
def test_failed_request(
    page: Page,
    replay_app: str,
    problems: list[str],
    answer: Callable[[Route], None],
    text: str,
) -> None:
    page.route("**/api/extract", answer)
    page.goto(f"{replay_app}/extract")
    submit(page)

    expect(page.locator("#result")).to_have_text(text)
    expect(page.get_by_role("button", name=SUBMIT)).to_be_enabled()
    problems[:] = [p for p in problems if not p.startswith("console: Failed to load resource")]


def tab_to(page: Page, selector: str) -> None:
    target = page.locator(selector)
    for _ in range(20):
        page.keyboard.press("Tab")
        if target.evaluate("node => node === document.activeElement"):
            return
    raise AssertionError(f"Tab never reached {selector}")


@pytest.mark.parametrize("viewport_name", ["phone"])
def test_keyboard_only(page: Page, cassette_app: str) -> None:
    page.goto(f"{cassette_app}/extract")
    expect(page.get_by_role("button", name=SUBMIT)).to_be_enabled()

    tab_to(page, "#sample-subcontractor-invoice")
    page.keyboard.press("ArrowUp")
    expect(page.locator("#sample-own")).to_be_checked()
    tab_to(page, "#file")
    # The file dialog itself belongs to the system, so the file is given to the input.
    page.locator("#file").set_input_files(
        {"name": "sheet.pdf", "mimeType": "application/pdf", "buffer": make_pdf()}
    )
    tab_to(page, "#run")
    page.keyboard.press("Enter")

    result = page.locator("#result")
    expect(result.locator(".banner")).to_contain_text("Live run:")
    expect(page.locator("#run")).to_be_focused()
    expect(result.get_by_role("link", name="Open the PDF")).to_be_visible()


@pytest.mark.parametrize("viewport_name", ["phone"])
@pytest.mark.parametrize("sample_id", ["subcontractor-invoice", "invoice-wrong-total", "job-sheet"])
def test_fits_with_a_wide_font(page: Page, replay_app: str, sample_id: str) -> None:
    page.set_viewport_size({"width": 320, "height": 640})
    page.goto(f"{replay_app}/extract")
    page.get_by_label(SAMPLES[sample_id].label).check()
    submit(page)
    expect(page.locator(".checks")).to_be_visible()

    page.evaluate("document.body.style.fontFamily = \"Verdana, 'DejaVu Sans', sans-serif\"")

    assert_fits(page)
