from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from playwright.sync_api import Page, expect
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from ai_desk.approvals.seed import seed
from ai_desk.models import ApprovalItem, TriageRun

from .conftest import serve
from .test_evals_browser import assert_readable, use_wide_font

pytestmark = [pytest.mark.e2e, pytest.mark.integration]

Screenshot = Callable[[str], None]

# Elements that reach past the window, or whose content is wider than their box.
CLIPPED = """
() => [...document.querySelectorAll('body *')]
  .filter(node => node.getClientRects().length && (
    node.getBoundingClientRect().right > document.documentElement.clientWidth + 0.5
    || (node.clientWidth > 0 && node.scrollWidth > node.clientWidth + 1)))
  .map(node => node.tagName + ' ' + node.textContent.slice(0, 60))
"""


@pytest.fixture
def queue_app(runs_engine: Engine, database_url: str) -> Iterator[str]:
    seed(runs_engine)
    # The most to fit on one card: the longest labels and every marker.
    with Session(runs_engine) as session:
        session.add(
            ApprovalItem(
                source="seed",
                inquiry={},
                result={
                    "category": "appliance_repair",
                    "urgency": "emergency",
                    "needs_human": True,
                    "suggested_action": "ask_for_details",
                },
                draft_reply="Not bundled.",
                injection_markers=[
                    "instruction_override",
                    "markup",
                    "output_command",
                    "prompt_request",
                    "role_claim",
                ],
            )
        )
        # And one as submitted through the API, which is shown without its text.
        run = TriageRun(
            inquiry={}, status="error", model="claude-haiku-5-5", latency_ms=1, ip_hash="0" * 64
        )
        session.add(run)
        session.flush()
        session.add(
            ApprovalItem(
                source="automation",
                triage_run_id=run.id,
                source_event_id=uuid4(),
                inquiry={"message": "Not shown."},
                result={
                    "category": "appliance_repair",
                    "urgency": "emergency",
                    "needs_human": True,
                    "suggested_action": "ask_for_details",
                },
                draft_reply="Not shown.",
                status="rejected",
                decided_at=datetime(2026, 12, 21, tzinfo=UTC),
                decided_by="Rosa Quill",
            )
        )
        session.commit()
    with serve(database_url, None) as url:
        yield url


def test_queue_page(page: Page, queue_app: str, screenshot: Screenshot) -> None:
    page.goto(f"{queue_app}/approvals")

    expect(page.locator("article")).to_have_count(10)
    expect(page.get_by_text("Approved", exact=True)).to_have_count(2)
    assert_readable(page)
    assert page.evaluate(CLIPPED) == []
    screenshot("approvals")


@pytest.mark.parametrize("viewport_name", ["phone"])
def test_queue_page_wide_font_at_320(page: Page, queue_app: str, screenshot: Screenshot) -> None:
    page.set_viewport_size({"width": 320, "height": 640})
    page.goto(f"{queue_app}/approvals")

    use_wide_font(page)

    assert_readable(page)
    assert page.evaluate(CLIPPED) == []
    screenshot("approvals-wide-320")
