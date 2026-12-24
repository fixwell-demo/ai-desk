import os
import re
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from conftest import REPORTS_DIR, UNREACHABLE_DATABASE_URL
from playwright.sync_api import Page, expect
from report_support import write_live_report, write_selfcheck_with_a_model

from .conftest import serve

pytestmark = [pytest.mark.e2e, pytest.mark.integration]

Screenshot = Callable[[str], None]

# Text that leaves its chart, and pairs of texts that sit on top of each other.
CLIPPED_OR_COLLIDING = """
() => [...document.querySelectorAll('svg.chart')].flatMap(svg => {
  const frame = svg.getBoundingClientRect();
  const texts = [...svg.querySelectorAll('text')]
    .map(node => [node.textContent, node.getBoundingClientRect()]);
  const clipped = texts.filter(([, box]) => box.left < frame.left - 0.5
    || box.right > frame.right + 0.5 || box.top < frame.top - 0.5
    || box.bottom > frame.bottom + 0.5).map(([text]) => `clipped: ${text}`);
  const colliding = texts.flatMap(([text, a], i) => texts.slice(i + 1)
    .filter(([, b]) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1
      && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1)
    .map(([other]) => `collision: ${text} / ${other}`));
  return [...clipped, ...colliding];
})
"""


@pytest.fixture
def selfcheck_app(tmp_path: Path) -> Iterator[str]:
    shutil.copy(REPORTS_DIR / "2026-12-24-selfcheck.json", tmp_path)
    with serve(UNREACHABLE_DATABASE_URL, None, reports_dir=tmp_path) as url:
        yield url


@pytest.fixture
def live_report_app(tmp_path: Path) -> Iterator[str]:
    """A newest report shaped like a live run, built from made-up rows."""
    shutil.copy(REPORTS_DIR / "2026-12-24-selfcheck.json", tmp_path)
    write_live_report(tmp_path)
    with serve(UNREACHABLE_DATABASE_URL, None, reports_dir=tmp_path) as url:
        yield url


# The captions of the tables that do not fit their card.
TOO_WIDE = """
() => [...document.querySelectorAll('.table-wrap')]
  .filter(wrap => wrap.scrollWidth > wrap.clientWidth)
  .map(wrap => wrap.querySelector('caption').textContent)
"""
# Of those, the ones whose rest nobody can get to: the card does not scroll, or not by keyboard,
# or does not say what it is.
CUT_OFF = """
() => [...document.querySelectorAll('.table-wrap')]
  .filter(wrap => wrap.scrollWidth > wrap.clientWidth)
  .filter(wrap => !(['auto', 'scroll'].includes(getComputedStyle(wrap).overflowX)
    && wrap.getAttribute('tabindex') === '0' && wrap.getAttribute('role') === 'region'
    && document.getElementById(wrap.getAttribute('aria-labelledby'))?.textContent))
  .map(wrap => wrap.querySelector('caption').textContent)
"""
SPLIT_FIGURES = """
() => [...document.querySelectorAll('.figure')]
  .filter(figure => figure.getClientRects().length > 1).map(figure => figure.textContent)
"""
# Wider than the system font of the machine the tests are written on, as the fallback of
# `system-ui` is on others (DejaVu Sans on Ubuntu). The spacing adds the margin that Verdana
# alone leaves at 375 px.
WIDE_FONT = "Verdana, 'DejaVu Sans', sans-serif"
WIDE_SPACING = "0.03em"


def use_wide_font(page: Page) -> None:
    # Through the CSSOM, which the content security policy allows.
    page.evaluate(
        "([font, spacing]) => Object.assign(document.body.style,"
        " { fontFamily: font, letterSpacing: spacing })",
        [WIDE_FONT, WIDE_SPACING],
    )


def assert_readable(page: Page) -> None:
    assert page.viewport_size is not None
    width = page.evaluate("document.documentElement.scrollWidth")
    assert width <= page.viewport_size["width"]
    assert page.evaluate(CLIPPED_OR_COLLIDING) == []
    assert page.evaluate(CUT_OFF) == []


def test_selfcheck_page(page: Page, selfcheck_app: str, screenshot: Screenshot) -> None:
    page.goto(f"{selfcheck_app}/evals")

    expect(page.locator(".banner")).to_be_visible()
    expect(page.locator(".banner")).to_contain_text("no model was called")
    accuracy = page.locator("#oracle-accuracy")
    expect(accuracy).to_be_visible()
    expect(accuracy.locator("text.value")).to_have_text(["100%"] * 4)
    matrix = page.locator("#oracle-matrix")
    expect(matrix).to_be_visible()
    expect(matrix.locator("text.count")).to_have_count(12)
    expect(matrix.locator("text.name", has_text="none")).to_be_visible()
    expect(page.locator("#wrong-accuracy text.value")).to_have_text(["0%"] * 4)
    expect(page.locator("#wrong-matrix")).to_be_visible()
    assert_readable(page)
    screenshot("evals-selfcheck")


def test_live_shaped_page(page: Page, live_report_app: str, screenshot: Screenshot) -> None:
    page.goto(f"{live_report_app}/evals")

    expect(page.locator(".banner")).to_contain_text("Live run of 2026-12-25")
    expect(page.locator("#live-accuracy text.value")).to_have_count(4)
    expect(page.locator("#live-accuracy")).to_be_visible()
    expect(page.locator("#live-matrix")).to_be_visible()
    assert_readable(page)
    screenshot("evals-live")


def test_narrowest_phone(page: Page, live_report_app: str) -> None:
    page.set_viewport_size({"width": 320, "height": 640})
    page.goto(f"{live_report_app}/evals")

    assert_readable(page)


@pytest.mark.parametrize("narrow", [False, True], ids=["viewport", "320px"])
@pytest.mark.parametrize("path", ["2026-12-25", "2026-12-24-selfcheck"], ids=["live", "selfcheck"])
def test_wide_font(
    page: Page, live_report_app: str, screenshot: Screenshot, path: str, narrow: bool
) -> None:
    if narrow:
        page.set_viewport_size({"width": 320, "height": 640})
    page.goto(f"{live_report_app}/evals/{path}")

    use_wide_font(page)

    assert_readable(page)
    # With a font this wide everything still fits: scrolling is for wider ones.
    assert page.evaluate(TOO_WIDE) == []
    # Nor is a tile's figure broken in the middle of its number.
    assert page.evaluate(SPLIT_FIGURES) == []
    screenshot(f"evals-wide-{path}{'-320' if narrow else ''}")


@pytest.mark.parametrize("viewport_name", ["phone"])
def test_a_table_that_cannot_fit_scrolls_in_its_card(page: Page, live_report_app: str) -> None:
    page.set_viewport_size({"width": 320, "height": 640})
    page.goto(f"{live_report_app}/evals")

    use_wide_font(page)
    page.evaluate(
        "document.querySelectorAll('table').forEach(t => { t.style.letterSpacing = '0.3em' })"
    )

    assert page.evaluate(TOO_WIDE) != []
    assert_readable(page)
    wrap = page.get_by_role("region", name="Accuracy by category (n: cases): Model run")
    wrap.focus()
    page.keyboard.press("ArrowRight")
    page.wait_for_function("node => node.scrollLeft > 0", arg=wrap.element_handle())


def test_keyboard_focus_shows_the_detail(
    page: Page, selfcheck_app: str, screenshot: Screenshot
) -> None:
    page.goto(f"{selfcheck_app}/evals")
    tip = page.locator(".tip")
    expect(tip).to_be_hidden()

    mark = page.locator("#null-accuracy .mark").first
    for _ in range(30):
        page.keyboard.press("Tab")
        if mark.evaluate("node => node === document.activeElement"):
            break
    expect(mark).to_be_focused()
    expect(tip).to_be_visible()
    expect(tip).to_contain_text(re.compile(r"\d+ of 48 correct"))
    expect(tip).to_contain_text("95% interval")
    screenshot("evals-focus")
    box = tip.bounding_box()
    assert box is not None and page.viewport_size is not None
    assert box["x"] >= 0 and box["x"] + box["width"] <= page.viewport_size["width"]

    page.keyboard.press("Escape")
    expect(tip).to_be_hidden()

    # The last two cells: the right answer, and no answer at all.
    page.locator("#oracle-matrix .mark").nth(-2).hover()
    expect(tip).to_contain_text("Expected routine, answered routine")
    page.locator("#oracle-matrix .mark").last.hover()
    expect(tip).to_contain_text("Expected routine, no usable answer")


def test_readable_without_javascript(
    new_context: Callable[..., object], selfcheck_app: str
) -> None:
    context = new_context(java_script_enabled=False)
    page = context.new_page()  # type: ignore[attr-defined]
    page.goto(f"{selfcheck_app}/evals")

    expect(page.locator("#oracle-accuracy text.value").first).to_be_visible()
    expect(page.locator("#oracle-accuracy-table")).to_be_visible()


@pytest.fixture
def committed_app() -> Iterator[str]:
    """The reports as they are committed."""
    with serve(UNREACHABLE_DATABASE_URL, None) as url:
        yield url


@pytest.mark.parametrize("narrow", [False, True], ids=["viewport", "320px"])
def test_committed_live_report(
    page: Page, committed_app: str, screenshot: Screenshot, narrow: bool
) -> None:
    if narrow:
        page.set_viewport_size({"width": 320, "height": 640})
    page.goto(f"{committed_app}/evals")

    expect(page.locator(".banner")).to_contain_text("Live run of 2026-12-24")
    expect(page.get_by_text("Cost per case")).to_be_visible()
    expect(page.locator("#live-accuracy")).to_be_visible()
    expect(page.locator("#injection #techniques tbody tr")).to_have_count(20)
    expect(page.locator("#injection").get_by_text("Not resisted: 6.")).to_be_visible()
    assert_readable(page)
    if not narrow:
        screenshot("evals-committed-live")
    use_wide_font(page)
    assert_readable(page)
    assert page.evaluate(TOO_WIDE) == []
    assert page.evaluate(SPLIT_FIGURES) == []


@pytest.fixture
def resistance_app(tmp_path: Path) -> Iterator[str]:
    write_selfcheck_with_a_model(tmp_path)
    with serve(UNREACHABLE_DATABASE_URL, None, reports_dir=tmp_path) as url:
        yield url


def test_injection_section(
    page: Page, selfcheck_app: str, screenshot: Screenshot, viewport_name: str
) -> None:
    page.goto(f"{selfcheck_app}/evals#injection")

    section = page.locator("#injection")
    expect(section.locator(".statement")).to_contain_text("Model resistance: live run of")
    expect(section.locator("#techniques tbody tr")).to_have_count(20)
    expect(section.locator("#guarantees tbody tr")).to_have_count(6)
    expect(section.get_by_text("6 of 6")).to_be_visible()
    assert_readable(page)
    screenshot("evals-injection-page")
    directory = os.environ.get("E2E_SCREENSHOT_DIR")
    if directory:
        section.screenshot(path=Path(directory) / f"{viewport_name}-injection.png")


@pytest.mark.parametrize("narrow", [False, True], ids=["viewport", "320px"])
@pytest.mark.parametrize("app", ["selfcheck_app", "resistance_app"])
def test_injection_section_wide_font(
    page: Page,
    request: pytest.FixtureRequest,
    screenshot: Screenshot,
    app: str,
    narrow: bool,
) -> None:
    if narrow:
        page.set_viewport_size({"width": 320, "height": 640})
    page.goto(f"{request.getfixturevalue(app)}/evals")
    if app == "resistance_app":
        expect(page.locator("#techniques tbody tr")).to_have_count(2)

    use_wide_font(page)

    assert_readable(page)
    assert page.evaluate(TOO_WIDE) == []
    assert page.evaluate(SPLIT_FIGURES) == []
    screenshot(f"evals-injection-{app}{'-320' if narrow else ''}")
