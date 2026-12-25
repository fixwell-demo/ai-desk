"""Nothing that a visitor typed or uploaded, and no name or address, comes out of the run log."""

import asyncio
import json
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from mcp_support import Call, call_all, serve_mcp
from pydantic import BaseModel
from runs_support import SKILLS, assert_contract, extraction_row, filled, triage_row
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from ai_desk.documents.checks import Check
from ai_desk.documents.schemas import DocumentExtraction
from ai_desk.models import ApprovalItem, ExtractionRun, TriageRun
from ai_desk.triage.samples import ToolCallSummary, load_samples
from ai_desk.triage.schemas import Inquiry, TriageResult

pytestmark = pytest.mark.integration

PRIVATE = {
    "name": "Quillon Fernsby",
    "address": "14 Larkspur Terrace",
    "email": "quillon.fernsby@example.com",
    "phone": "555-0188",
}


def marked(field: str) -> str:
    return f"XMARK{field} {' '.join(PRIVATE.values())}"


def stored(model: type[BaseModel]) -> dict[str, Any]:
    """Every string field of the model holds private text; every enum a real value."""
    return filled(model, marked)


def identifiers(row: TriageRun | ExtractionRun | ApprovalItem) -> list[str]:
    """What names a stored row, its file, its visitor or its event."""
    names = ("id", "file_id", "ip_hash", "source_event_id", "triage_run_id")
    values = [value for name in names if (value := getattr(row, name, None)) is not None]
    return [text for value in values for text in (str(value), getattr(value, "hex", str(value)))]


def without_times(body: dict[str, Any]) -> str:
    """Everything but `at`, whose microseconds could hold any short run of digits."""
    runs = [{key: value for key, value in run.items() if key != "at"} for run in body["runs"]]
    return json.dumps(body | {"runs": runs}).lower()


def test_nothing_private_comes_out(database_url: str, mcp_db_url: str, runs_engine: Engine) -> None:
    inquiry = stored(Inquiry) | {"customer_email": PRIVATE["email"]}
    result = stored(TriageResult)
    extracted = stored(DocumentExtraction)
    triage = {
        "inquiry": inquiry,
        "result": result,
        "tool_calls": [stored(ToolCallSummary) | {"input": marked("argument")}],
    }
    reading = {"result": extracted, "checks": [stored(Check)]}
    triage_sample, document_sample = next(iter(load_samples())), "job-sheet"
    triaged = triage_row(**triage, model=marked("model"))
    pending = triage_row(**triage, status="pending", latency_ms=987654)
    rows: list[TriageRun | ExtractionRun] = [
        triaged,
        triage_row(**triage, source_event_id=uuid4()),
        triage_row(**triage, sample_id=triage_sample),
        triage_row(
            **triage, status="error", error_code=marked("error"), sample_id=marked("sample")
        ),
        pending,
        extraction_row(**reading, model=marked("model")),
        extraction_row(**reading, sample_id=document_sample),
        extraction_row(status="error", error_code=marked("error")),
        extraction_row(status="pending", latency_ms=987654),
    ]
    with Session(runs_engine, expire_on_commit=False) as session:
        session.add_all(rows)
        session.flush()
        approval = ApprovalItem(
            triage_run_id=triaged.id,
            source="ops-app",
            source_event_id=uuid4(),
            inquiry=inquiry,
            result=result,
            draft_reply=marked("draft"),
            injection_markers=[marked("marker")],
            status="approved",
            final_reply=marked("final"),
            decided_by=marked("decider"),
            decision_note=marked("note"),
            decided_at=triaged.created_at,
        )
        session.add(approval)
        session.commit()
    ids = [value for row in [*rows, approval] for value in identifiers(row)]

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
        responses = {
            skill: httpx2.get(f"{url}/demo/runs", params={"skill": skill}) for skill in SKILLS
        }

    real_names = [c["name"] for c in found[4].structured_content["customers"]]
    assert real_names
    forbidden = [
        "XMARK",
        "XFILL",
        *PRIVATE.values(),
        *[word for value in PRIVATE.values() for word in value.split() if len(word) > 3],
        "fernsby",
        "0188",
        *real_names,
        *ids,
        "987654",
    ]
    for skill, response in responses.items():
        assert response.status_code == 200, response.text
        assert_contract(response.json())
        text = without_times(response.json())
        for value in forbidden:
            assert value.lower() not in text, (skill, value)
    # So that the above was not satisfied by there being nothing to read.
    counts = {skill: len(response.json()["runs"]) for skill, response in responses.items()}
    assert counts["mcp-server"] == len(calls)
    assert counts["ai-triage-agent"] == 4
    assert counts["document-extraction-ocr"] == 3
    assert counts["llm-cost-controls"] == 7
