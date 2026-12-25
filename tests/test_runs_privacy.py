"""Nothing that a visitor typed or uploaded, and no name or address, comes out of the run log."""

import asyncio
from uuid import uuid4

import httpx2
import pytest
from mcp_support import Call, call_all, serve_mcp
from runs_support import SKILLS, assert_contract, extraction_row, triage_row
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from ai_desk.models import ApprovalItem

pytestmark = pytest.mark.integration

PRIVATE = {
    "name": "Quillon Fernsby",
    "address": "14 Larkspur Terrace",
    "email": "quillon.fernsby@example.com",
    "phone": "555-0188",
}
FIELDS = (
    "subject",
    "body",
    "summary",
    "draft",
    "vendor",
    "customer",
    "notes",
    "line",
    "detail",
    "error",
    "filename",
    "argument",
)


def marked(field: str) -> str:
    return f"XMARK{field} {' '.join(PRIVATE.values())}"


def test_nothing_private_comes_out(database_url: str, mcp_db_url: str, runs_engine: Engine) -> None:
    inquiry = {
        "channel": "email",
        "subject": marked("subject"),
        "body": marked("body"),
        "customer_email": PRIVATE["email"],
    }
    result = {
        "category": "plumbing",
        "urgency": "routine",
        "needs_human": True,
        "suggested_action": "escalate",
        "summary": marked("summary"),
        "draft_reply": marked("draft"),
    }
    extracted = {
        "document_type": "invoice",
        "vendor_name": marked("vendor"),
        "customer_name": marked("customer"),
        "notes": marked("notes"),
        "line_items": [{"description": marked("line")}],
        "unreadable": [marked("detail")],
    }
    stored = {
        "inquiry": inquiry,
        "tool_calls": [{"name": marked("error"), "is_error": True, "input": marked("argument")}],
    }
    checks = [{"name": marked("detail"), "passed": True, "detail": marked("detail")}]
    triaged = triage_row(result=result, **stored)
    pending = triage_row(status="pending", latency_ms=987654, **stored)
    with Session(runs_engine) as session:
        session.add_all(
            [
                triaged,
                triage_row(result=result, source_event_id=uuid4(), **stored),
                triage_row(status="error", error_code=marked("error"), **stored),
                pending,
                extraction_row(result=extracted, checks=checks, file_id=uuid4()),
                extraction_row(status="error", error_code=marked("error"), file_id=uuid4()),
                extraction_row(status="pending", latency_ms=987654),
            ]
        )
        session.flush()
        session.add(
            ApprovalItem(
                triage_run_id=triaged.id,
                source="ops-app",
                source_event_id=uuid4(),
                inquiry=inquiry,
                result=result,
                draft_reply=marked("draft"),
                status="approved",
                final_reply=marked("draft"),
                decided_by=PRIVATE["name"],
                decision_note=marked("notes"),
                decided_at=triaged.created_at,
            )
        )
        session.commit()

    with serve_mcp(database_url, mcp_db_url) as (url, _):
        calls: list[Call] = [
            ("find_customers", {"name_contains": marked("argument")[:80]}),
            ("get_job", {"job_id": marked("argument")}),
            ("list_jobs", {"status": marked("argument")}),
            (marked("argument"), {marked("argument"): marked("argument")}),
            ("find_customers", {"name_contains": "a"}),
            ("get_customer", {"customer_id": "cus_001"}),
        ]
        found = asyncio.run(call_all(url, calls))
        bodies = {
            skill: httpx2.get(f"{url}/demo/runs", params={"skill": skill}) for skill in SKILLS
        }

    real_names = [c["name"] for c in found[4].structured_content["customers"]]
    assert real_names
    assert len(bodies["mcp-server"].json()["runs"]) == len(calls)
    assert len(bodies["ai-triage-agent"].json()["runs"]) == 3
    assert len(bodies["document-extraction-ocr"].json()["runs"]) == 2
    assert len(bodies["llm-cost-controls"].json()["runs"]) == 5
    forbidden = [
        "XMARK",
        *PRIVATE.values(),
        *[word for value in PRIVATE.values() for word in value.split() if len(word) > 3],
        "fernsby",
        "0188",
        *real_names,
        "987654",
        *[f"XMARK{field}" for field in FIELDS],
    ]
    for skill, response in bodies.items():
        assert response.status_code == 200, response.text
        assert_contract(response.json())
        text = response.text.lower()
        for value in forbidden:
            assert value.lower() not in text, (skill, value)
