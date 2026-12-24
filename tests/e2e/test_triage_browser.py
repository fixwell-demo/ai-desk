import json
import re
from collections.abc import Callable
from typing import Any

import pytest
from claude_replay import recorded_usage
from playwright.sync_api import Page, Route, expect

from ai_desk.triage.pricing import cost_usd
from ai_desk.triage.samples import load_samples

pytestmark = [pytest.mark.e2e, pytest.mark.integration]

Screenshot = Callable[[str], None]

UNAVAILABLE = re.compile("^Live runs are not available right now")


def assert_no_horizontal_overflow(page: Page) -> None:
    assert page.viewport_size is not None
    width = page.evaluate("document.documentElement.scrollWidth")
    assert width <= page.viewport_size["width"]


def write_own(page: Page, message: str) -> None:
    page.get_by_label("Write my own").check()
    page.get_by_label("Subject").fill("Cleaning quote")
    page.get_by_label("Message").fill(message)


def run_triage(page: Page) -> None:
    page.get_by_role("button", name="Run triage").click()


def test_page_loads(page: Page, replay_app: str, screenshot: Screenshot) -> None:
    page.goto(f"{replay_app}/triage")

    expect(page.get_by_text("Fictional company, demo data")).to_be_visible()
    expect(page.get_by_role("button", name="Run triage")).to_be_enabled()
    expect(page.locator("#result")).to_be_empty()
    assert_no_horizontal_overflow(page)
    screenshot("empty")


def test_replay_of_a_sample(page: Page, replay_app: str, screenshot: Screenshot) -> None:
    page.goto(f"{replay_app}/triage")
    page.get_by_label("Burst pipe in the kitchen").check()
    run_triage(page)

    result = page.locator("#result")
    banner = result.locator(".banner")
    expect(banner).to_contain_text("Replay: this is a stored earlier model run for this sample")
    expect(banner).to_contain_text("Live runs are not switched on in this deployment.")
    expect(result.get_by_text("plumbing", exact=True)).to_be_visible()
    expect(result.get_by_text("emergency", exact=True)).to_be_visible()
    expect(result.get_by_role("heading", name="waiting for approval, not sent")).to_be_visible()
    recorded_on = load_samples()["burst-pipe"].stored_run.recorded_on
    heading = f"Figures of the stored run, recorded {recorded_on}"
    expect(result.get_by_role("heading", name=heading)).to_be_visible()
    expect(result.locator(".figures")).to_be_visible()
    assert_no_horizontal_overflow(page)
    screenshot("replay")


def test_own_text_without_a_model(page: Page, replay_app: str, screenshot: Screenshot) -> None:
    page.goto(f"{replay_app}/triage")
    write_own(page, "Could you clean our flat?")
    expect(page.locator("#body-count")).to_have_text("25 / 2000 characters")
    run_triage(page)

    result = page.locator("#result")
    expect(result.locator(".banner")).to_have_text(UNAVAILABLE)
    expect(result.locator("dl, h3, .draft")).to_have_count(0)
    assert_no_horizontal_overflow(page)
    screenshot("unavailable")


def test_live_run(page: Page, live_app: str, screenshot: Screenshot) -> None:
    page.goto(f"{live_app}/triage")
    write_own(page, "Could you quote a move-out clean for a two-bedroom flat next month?")
    run_triage(page)

    result = page.locator("#result")
    expect(result.locator(".banner")).to_have_text(re.compile("^Live run:"))
    expect(result.get_by_text("cleaning", exact=True)).to_be_visible()
    cost = cost_usd("claude-haiku-5-5", *recorded_usage("routine_quote"))
    expect(result.get_by_text(f"${cost:f}", exact=True)).to_be_visible()
    expect(result.get_by_role("heading", name="Figures for this run")).to_be_visible()
    assert_no_horizontal_overflow(page)
    screenshot("live")


def test_model_text_is_never_markup(page: Page, replay_app: str) -> None:
    attack = '<img src=x onerror="window.__xss=1">'
    long_word = "x" * 300
    response: dict[str, Any] = {
        "mode": "live",
        "reason": "live",
        "stored_run_source": None,
        "status": "ok",
        "error_code": None,
        "result": {
            "category": "other",
            "urgency": "urgent",
            "needs_human": True,
            "suggested_action": "escalate",
            "summary": attack,
            "draft_reply": f"{attack} {long_word}",
        },
        "customer_known": False,
        "tool_calls": [{"name": "get_service_info", "is_error": True}],
        "model": long_word,
        "usage": None,
        "cost_usd": None,
        "latency_ms": None,
        "run_id": None,
    }
    page.route("**/api/triage", lambda route: route.fulfill(json=response))
    page.goto(f"{replay_app}/triage")
    run_triage(page)

    result = page.locator("#result")
    expect(result.get_by_text(attack, exact=True)).to_be_visible()
    expect(result.locator(".draft")).to_contain_text(attack)
    expect(result.get_by_text("get_service_info (error)")).to_be_visible()
    expect(result.locator("img")).to_have_count(0)
    assert page.evaluate("window.__xss") is None
    assert_no_horizontal_overflow(page)


def stored_run(source: str, reason: str) -> dict[str, Any]:
    recorded = source == "live"
    return {
        "mode": "replay",
        "reason": reason,
        "stored_run_source": source,
        "stored_run_recorded_on": "2026-12-24" if recorded else None,
        "status": "ok",
        "error_code": None,
        "result": {
            "category": "plumbing",
            "urgency": "routine",
            "needs_human": False,
            "suggested_action": "book_visit",
            "summary": "A dripping tap.",
            "draft_reply": "Thank you.",
        },
        "customer_known": False,
        "tool_calls": [],
        "model": "claude-haiku-5-5" if recorded else None,
        "usage": {"input_tokens": 10, "output_tokens": 2} if recorded else None,
        "cost_usd": "0.000002" if recorded else None,
        "latency_ms": 900 if recorded else None,
        "run_id": None,
    }


def test_recorded_stored_run_shows_its_date_and_figures(page: Page, replay_app: str) -> None:
    page.route(
        "**/api/triage",
        lambda route: route.fulfill(json=stored_run("live", "store_unavailable")),
    )
    page.goto(f"{replay_app}/triage")
    run_triage(page)

    result = page.locator("#result")
    expect(result.locator(".banner")).to_contain_text(
        "The run log cannot be reached, so live runs are paused."
    )
    heading = result.get_by_role("heading", name="Figures of the stored run, recorded 2026-12-24")
    expect(heading).to_be_visible()
    expect(result.get_by_text("$0.000002", exact=True)).to_be_visible()
    assert_no_horizontal_overflow(page)


def test_failed_live_run_says_so(page: Page, replay_app: str) -> None:
    page.route(
        "**/api/triage",
        lambda route: route.fulfill(json=stored_run("example", "live_run_failed")),
    )
    page.goto(f"{replay_app}/triage")
    run_triage(page)

    result = page.locator("#result")
    expect(result.locator(".banner")).to_contain_text(
        "The live run failed, so this is the stored run for this sample."
    )
    expect(result.locator(".banner")).to_contain_text("Stored example")
    expect(result.get_by_text("No figures: this example was not run.")).to_be_visible()
    expect(result.locator(".figures")).to_have_count(0)
    assert_no_horizontal_overflow(page)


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
        (
            _json_answer(
                422,
                {
                    "detail": [
                        {
                            "type": "string_too_short",
                            "loc": ["body", "inquiry", "body"],
                            "msg": "String should have at least 1 character",
                        }
                    ]
                },
            ),
            "Message: String should have at least 1 character",
        ),
        (_json_answer(500, {}), "Something went wrong. Please try again."),
        (
            lambda route: route.abort(),
            "Could not reach the server. Check your connection and try again.",
        ),
    ],
    ids=["rate-limited", "invalid", "server-error", "offline"],
)
def test_failed_request(
    page: Page,
    replay_app: str,
    problems: list[str],
    answer: Callable[[Route], None],
    text: str,
) -> None:
    page.route("**/api/triage", answer)
    page.goto(f"{replay_app}/triage")
    run_triage(page)

    expect(page.locator("#result")).to_have_text(text)
    expect(page.get_by_role("button", name="Run triage")).to_be_enabled()
    # Chromium logs the failed request itself, which is what this test provokes.
    problems[:] = [p for p in problems if not p.startswith("console: Failed to load resource")]


def tab_to(page: Page, selector: str) -> None:
    target = page.locator(selector)
    for _ in range(20):
        page.keyboard.press("Tab")
        if target.evaluate("node => node === document.activeElement"):
            return
    raise AssertionError(f"Tab never reached {selector}")


@pytest.mark.parametrize("viewport_name", ["phone"])
def test_keyboard_only(page: Page, replay_app: str) -> None:
    page.goto(f"{replay_app}/triage")
    expect(page.get_by_role("button", name="Run triage")).to_be_enabled()

    tab_to(page, "#sample-burst-pipe")
    page.keyboard.press("ArrowUp")
    expect(page.locator("#sample-own")).to_be_checked()
    tab_to(page, "#channel")
    tab_to(page, "#subject")
    page.keyboard.type("Cleaning quote")
    tab_to(page, "#body")
    page.keyboard.type("Could you clean our flat?")
    tab_to(page, "#run")
    page.keyboard.press("Enter")

    result = page.locator("#result")
    expect(result.locator(".banner")).to_have_text(UNAVAILABLE)
    expect(page.locator("#run")).to_be_focused()

    # And back to a sample, submitted with Space.
    page.reload()
    tab_to(page, "#sample-burst-pipe")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowUp")
    expect(page.locator("#sample-burst-pipe")).to_be_checked()
    tab_to(page, "#run")
    page.keyboard.press("Space")
    expect(result.locator(".banner")).to_contain_text("Replay: this is a stored earlier")


def test_figures_fit_with_a_wide_font(page: Page, live_app: str) -> None:
    page.set_viewport_size({"width": 320, "height": 640})
    page.goto(f"{live_app}/triage")
    write_own(page, "Could you quote a move-out clean for a two-bedroom flat next month?")
    run_triage(page)
    expect(page.locator(".figures")).to_be_visible()

    page.evaluate("document.body.style.fontFamily = \"Verdana, 'DejaVu Sans', sans-serif\"")

    assert_no_horizontal_overflow(page)
    assert (
        page.evaluate(
            "[...document.querySelectorAll('#result *')]"
            ".filter(node => node.scrollWidth > node.clientWidth + 1 && node.clientWidth > 0)"
            ".map(node => node.outerHTML)"
        )
        == []
    )
