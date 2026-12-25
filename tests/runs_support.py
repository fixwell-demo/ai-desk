"""Rows for the run log, and a check of a response against the published contract."""

import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import UnionType
from typing import Annotated, Any, Literal, Union, get_args, get_origin
from uuid import uuid4

from jsonschema import Draft202012Validator
from pydantic import BaseModel, EmailStr

from ai_desk.documents.checks import Check
from ai_desk.documents.schemas import DocumentExtraction
from ai_desk.models import ExtractionRun, TriageRun
from ai_desk.runs.sources import SOURCES
from ai_desk.triage.samples import ToolCallSummary
from ai_desk.triage.schemas import Inquiry, TriageResult

SCHEMA = json.loads(
    (Path(__file__).resolve().parents[1] / "contracts" / "runs.schema.json").read_text("utf-8")
)
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
# From the code, so that a source added later is put through the same tests.
SKILLS = tuple(SOURCES)


def assert_contract(body: dict[str, Any]) -> None:
    """The schema, with its pattern for `at`; `format` needs a parser of its own."""
    Draft202012Validator(SCHEMA).validate(body)
    assert set(body) == {"skill", "runs"}
    for run in body["runs"]:
        assert set(run) == {"at", "input", "output", "duration_ms", "result"}
        assert datetime.fromisoformat(run["at"]).utcoffset() == timedelta(0)


def filled(
    model: type[BaseModel],
    text: Callable[[str], Any],
    *,
    choice: Callable[[str, tuple[Any, ...]], Any] = lambda path, options: options[0],
    flag: Callable[[str], Any] = lambda path: True,
) -> dict[str, Any]:
    """A stored value of `model` with every field filled in, by its declared type.

    `text` gives what goes wherever a string is stored, so that a field added to the model is
    marked without anyone listing it here. A type not handled below raises.
    """

    def value(kind: Any, path: str) -> Any:
        origin = get_origin(kind)
        if origin is Annotated:
            return value(get_args(kind)[0], path)
        if origin in (Union, UnionType):
            present = [option for option in get_args(kind) if option is not type(None)]
            if len(present) == 1:
                return value(present[0], path)
        elif origin is Literal:
            return choice(path, get_args(kind))
        elif origin is list:
            return [value(get_args(kind)[0], path)]
        elif isinstance(kind, type) and issubclass(kind, BaseModel):
            return fields(kind, f"{path}.")
        elif kind in (str, EmailStr, date):
            return text(path)
        elif kind is bool:
            return flag(path)
        raise TypeError(f"do not know how to mark {path}: {kind}")

    def fields(of: type[BaseModel], prefix: str) -> dict[str, Any]:
        return {
            name: value(field.annotation, prefix + name) for name, field in of.model_fields.items()
        }

    return fields(model, f"{model.__name__}.")


def _filler(path: str) -> str:
    return f"XFILL {path}"


def triage_row(**values: Any) -> TriageRun:
    """A visitor's own message that was triaged, unless told otherwise."""
    result = filled(TriageResult, _filler) | {
        "category": "plumbing",
        "urgency": "urgent",
        "needs_human": False,
        "suggested_action": "book_visit",
    }
    inquiry = filled(Inquiry, _filler) | {"channel": "form", "body": "x" * 42}
    defaults: dict[str, Any] = {
        "id": uuid4(),
        "created_at": NOW,
        "sample_id": None,
        "source_event_id": None,
        "inquiry": inquiry,
        "status": "ok",
        "error_code": None,
        "result": result,
        "tool_calls": [filled(ToolCallSummary, _filler) | {"name": "get_service_info"}],
        "model": "claude-haiku-5-5",
        "input_tokens": 724,
        "output_tokens": 482,
        "cache_read_input_tokens": 5322,
        "cache_creation_input_tokens": 0,
        "cost_usd": Decimal("0.000367"),
        "latency_ms": 3280,
        "ip_hash": uuid4().hex * 2,
    }
    values = defaults | values
    if values["status"] != "ok":
        values["result"] = None
    return TriageRun(**values)


def extraction_row(**values: Any) -> ExtractionRun:
    """An uploaded PNG that was read, unless told otherwise."""
    result = filled(DocumentExtraction, _filler) | {"document_type": "invoice"}
    result["line_items"] *= 2
    checks = [filled(Check, _filler) | {"passed": passed} for passed in (True, True, False, None)]
    defaults: dict[str, Any] = {
        "id": uuid4(),
        "created_at": NOW,
        "status": "ok",
        "error_code": None,
        "sample_id": None,
        # Only an upload has a stored file.
        "file_id": None if values.get("sample_id") else uuid4(),
        "media_type": "image/png",
        "size_bytes": 12_000,
        "pages": 1,
        "result": result,
        "checks": checks,
        "model": "claude-haiku-5-5",
        "input_tokens": 2100,
        "output_tokens": 350,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "cost_usd": Decimal("0.000385"),
        "latency_ms": 2500,
        "ip_hash": uuid4().hex * 2,
    }
    values = defaults | values
    if values["status"] != "ok":
        values["result"] = None
        values["checks"] = []
    return ExtractionRun(**values)
