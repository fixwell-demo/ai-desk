from collections.abc import Callable, Iterator

import pytest
from mcp_support import serve_mcp
from playwright.sync_api import Page, expect

from .test_evals_browser import assert_readable, use_wide_font

pytestmark = [pytest.mark.e2e, pytest.mark.integration]

Screenshot = Callable[[str], None]

# Anything that sticks out of the page or is cut off inside its own box.
STICKS_OUT = """
() => [...document.querySelectorAll('main *')]
  .filter(node => node.getClientRects().length)
  .filter(node => node.getBoundingClientRect().right > document.documentElement.clientWidth + 0.5
    || (['TD', 'TH', 'PRE', 'BUTTON', 'P'].includes(node.tagName)
      && node.scrollWidth > node.clientWidth + 1))
  .map(node => node.tagName + ' ' + node.textContent.slice(0, 40))
"""


@pytest.fixture
def mcp_url(database_url: str, mcp_db_url: str) -> Iterator[str]:
    with serve_mcp(database_url, mcp_db_url) as (url, _):
        yield url


def assert_fits(page: Page) -> None:
    assert_readable(page)
    assert page.evaluate(STICKS_OUT) == []


def run_tool(page: Page, company: str, tool: str) -> None:
    page.get_by_label("Company").select_option(company)
    page.get_by_label("Tool", exact=True).select_option(tool)
    page.get_by_role("button", name="Call the tool").click()


def test_try_a_tool_for_each_company(page: Page, mcp_url: str, screenshot: Screenshot) -> None:
    page.goto(f"{mcp_url}/mcp-demo")
    result = page.locator("#call-result")

    run_tool(page, "fixwell", "list_jobs")
    expect(result.get_by_role("table")).to_contain_text("Replace the kitchen tap")
    expect(result.locator("pre").first).to_contain_text('"method": "tools/call"')
    assert_fits(page)
    screenshot("mcp-fixwell-jobs")

    run_tool(page, "harbourside", "find_customers")
    expect(result.get_by_role("table")).to_contain_text("Elowen Pardee")
    expect(result.get_by_role("table")).not_to_contain_text("Marta Velling")
    assert_fits(page)
    screenshot("mcp-harbourside-customers")

    run_tool(page, "harbourside", "get_job")
    expect(result).to_contain_text("Not found.")
    assert_fits(page)


def test_the_arguments_follow_the_tool(page: Page, mcp_url: str) -> None:
    page.goto(f"{mcp_url}/mcp-demo")
    expect(page.get_by_label("Status")).to_be_visible()
    expect(page.get_by_label("Job id")).to_be_hidden()

    page.get_by_label("Tool", exact=True).select_option("get_job")

    expect(page.get_by_label("Job id")).to_be_visible()
    expect(page.get_by_label("Status")).to_be_hidden()


def test_the_proof(page: Page, mcp_url: str, screenshot: Screenshot) -> None:
    page.goto(f"{mcp_url}/mcp-demo")
    result = page.locator("#proof-result")

    page.get_by_role("button", name="Run the attempts").click()

    expect(result).to_contain_text("9 of 9 as expected.")
    expect(result.get_by_text("Refused, as expected", exact=True)).to_have_count(6)
    expect(result.get_by_text("Allowed, as expected", exact=True)).to_have_count(3)
    expect(result.get_by_text("NOT as expected")).to_have_count(0)
    assert_fits(page)
    screenshot("mcp-proof")


def test_by_keyboard_alone(page: Page, mcp_url: str) -> None:
    page.goto(f"{mcp_url}/mcp-demo")
    expect(page.get_by_role("button", name="Call the tool")).to_be_enabled()
    page.get_by_label("Company").focus()

    page.keyboard.press("Tab")
    expect(page.get_by_label("Tool", exact=True)).to_be_focused()
    # Typing a select's option name picks it.
    page.keyboard.type("get_customer")
    page.keyboard.press("Tab")
    expect(page.get_by_label("Customer id")).to_be_focused()
    page.keyboard.press("Enter")

    expect(page.locator("#call-result")).to_contain_text("Marta Velling")


@pytest.mark.parametrize("narrow", [False, True], ids=["viewport", "320px"])
def test_wide_font(page: Page, mcp_url: str, screenshot: Screenshot, narrow: bool) -> None:
    if narrow:
        page.set_viewport_size({"width": 320, "height": 640})
    page.goto(f"{mcp_url}/mcp-demo")
    use_wide_font(page)
    for summary in page.get_by_text("Configuration as JSON").all():
        summary.click()

    run_tool(page, "fixwell", "list_jobs")
    expect(page.locator("#call-result table")).to_be_visible()
    page.get_by_role("button", name="Run the attempts").click()
    expect(page.locator("#proof-result")).to_contain_text("9 of 9")

    assert_fits(page)
    screenshot(f"mcp-wide{'-320' if narrow else ''}")


def test_readable_without_javascript(new_context: Callable[..., object], mcp_url: str) -> None:
    context = new_context(java_script_enabled=False)
    page = context.new_page()  # type: ignore[attr-defined]
    page.goto(f"{mcp_url}/mcp-demo")

    # Chromium does not render <noscript> when scripts are switched off this way.
    expect(page.get_by_role("button", name="Call the tool")).to_be_disabled()
    expect(page.get_by_text(f"{mcp_url}/mcp", exact=True)).to_be_visible()


@pytest.mark.parametrize(
    ("status", "detail", "said"),
    [
        (429, "Too many requests", "Too many requests. Try again shortly."),
        (504, "The MCP server took too long to answer.", "The call took too long."),
    ],
)
def test_a_call_that_does_not_come_back(
    page: Page, mcp_url: str, problems: list[str], status: int, detail: str, said: str
) -> None:
    page.route(
        "**/api/mcp-demo/call",
        lambda route: route.fulfill(status=status, json={"detail": detail}),
    )
    page.goto(f"{mcp_url}/mcp-demo")

    page.get_by_role("button", name="Call the tool").click()

    expect(page.locator("#call-result .banner")).to_contain_text(said)
    # The browser's own note of the failed request, which is the point of this test.
    assert [p for p in problems if str(status) not in p] == []
    problems.clear()
