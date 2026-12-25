"""Rows for the run log, and a check of a response against the published contract."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from jsonschema import Draft202012Validator

from ai_desk.models import ExtractionRun, TriageRun

SCHEMA = json.loads(
    (Path(__file__).resolve().parents[1] / "contracts" / "runs.schema.json").read_text("utf-8")
)
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
SKILLS = (
    "llm-evaluation-suite",
    "ai-triage-agent",
    "mcp-server",
    "prompt-injection-tests",
    "document-extraction-ocr",
    "voice-ai-receptionist",
    "llm-cost-controls",
)


def assert_contract(body: dict[str, Any]) -> None:
    """The schema, with its pattern for `at`; `format` needs a parser of its own."""
    Draft202012Validator(SCHEMA).validate(body)
    assert set(body) == {"skill", "runs"}
    for run in body["runs"]:
        assert set(run) == {"at", "input", "output", "duration_ms", "result"}
        assert datetime.fromisoformat(run["at"]).utcoffset() == timedelta(0)


def triage_row(**values: Any) -> TriageRun:
    """A visitor's own message that was triaged, unless told otherwise."""
    defaults: dict[str, Any] = {
        "id": uuid4(),
        "created_at": NOW,
        "sample_id": None,
        "source_event_id": None,
        "inquiry": {"channel": "form", "subject": "Tap", "body": "x" * 42, "customer_email": None},
        "status": "ok",
        "error_code": None,
        "result": {
            "category": "plumbing",
            "urgency": "urgent",
            "needs_human": False,
            "suggested_action": "book_visit",
            "summary": "A tap.",
            "draft_reply": "Hello.",
        },
        "tool_calls": [{"name": "get_service_info", "is_error": False}],
        "model": "claude-haiku-5-5",
        "input_tokens": 724,
        "output_tokens": 482,
        "cache_read_input_tokens": 5322,
        "cache_creation_input_tokens": 0,
        "cost_usd": Decimal("0.000367"),
        "latency_ms": 3280,
        "ip_hash": "0" * 64,
    }
    values = defaults | values
    if values["status"] != "ok":
        values["result"] = None
    return TriageRun(**values)


def extraction_row(**values: Any) -> ExtractionRun:
    """An uploaded PNG that was read, unless told otherwise."""
    defaults: dict[str, Any] = {
        "id": uuid4(),
        "created_at": NOW,
        "status": "ok",
        "error_code": None,
        "sample_id": None,
        "file_id": None,
        "media_type": "image/png",
        "size_bytes": 12_000,
        "pages": 1,
        "result": {
            "document_type": "invoice",
            "vendor_name": "A vendor",
            "customer_name": "A customer",
            "notes": "Pay soon",
            "line_items": [{"description": "Pipe"}, {"description": "Tap"}],
        },
        "checks": [
            {"name": "a", "passed": True, "detail": "d"},
            {"name": "b", "passed": True, "detail": "d"},
            {"name": "c", "passed": False, "detail": "d"},
            {"name": "d", "passed": None, "detail": "d"},
        ],
        "model": "claude-haiku-5-5",
        "input_tokens": 2100,
        "output_tokens": 350,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "cost_usd": Decimal("0.000385"),
        "latency_ms": 2500,
        "ip_hash": "0" * 64,
    }
    values = defaults | values
    if values["status"] != "ok":
        values["result"] = None
        values["checks"] = []
    return ExtractionRun(**values)
