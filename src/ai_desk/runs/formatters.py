"""Each kind of run as two short texts.

This is what keeps the log public: a formatter puts together fixed words, values checked
against the lists the service validates them with, numbers and dates, and the label of a
bundled sample. Nothing a visitor, a document or a model wrote is ever copied into it.
"""

import re
from collections.abc import Collection, Mapping
from datetime import UTC, datetime, time
from typing import Any, Literal, get_args

from ai_desk.documents.files import MediaType
from ai_desk.documents.samples import DocumentSample
from ai_desk.documents.schemas import DocumentType
from ai_desk.evals.publish import ResistanceRun
from ai_desk.evals.report import EvalRun
from ai_desk.models import ExtractionRun, TriageRun
from ai_desk.runs.mcp_log import LIST_TOOLS, LOOKUP_TOOLS, McpCall
from ai_desk.runs.schemas import MAX_DURATION_MS, MAX_TEXT, Run
from ai_desk.triage.agent import ErrorCode
from ai_desk.triage.samples import Sample
from ai_desk.triage.schemas import Action, Category, Channel, Urgency
from ai_desk.triage.tools import TOOLS

TRIAGE_ERRORS: tuple[str, ...] = get_args(ErrorCode)
EXTRACTION_ERRORS = (*TRIAGE_ERRORS, "too_many_tokens")
MEDIA_KINDS = {"image/png": "PNG", "image/jpeg": "JPEG", "application/pdf": "PDF"}
TRIAGE_TOOLS = tuple(tool["name"] for tool in TOOLS)
# Committed by us, but a file all the same: only what looks like a model id is shown.
MODEL_ID = re.compile(r"[A-Za-z0-9.-]{1,60}")


def _known(value: object, allowed: Collection[str]) -> str:
    return value if isinstance(value, str) and value in allowed else "unknown"


def _model(name: str) -> str:
    return name if MODEL_ID.fullmatch(name) else "unknown model"


def _utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC) if moment.tzinfo else moment.replace(tzinfo=UTC)


def _run(at: datetime, shown: str, output: str, duration_ms: int, ok: bool) -> Run:
    result: Literal["ok", "error"] = "ok" if ok else "error"
    return Run(
        at=_utc(at),
        input=shown[:MAX_TEXT],
        output=output[:MAX_TEXT],
        duration_ms=min(max(duration_ms, 0), MAX_DURATION_MS),
        result=result,
    )


def _no_result(error_code: str | None, known: Collection[str]) -> str:
    return f"No result: {_known(error_code, known)}"


def _triage_input(
    row: TriageRun, samples: Mapping[str, Sample], signed_hashes: Collection[str]
) -> str:
    channel = _known(row.inquiry.get("channel"), get_args(Channel))
    if row.sample_id is not None:
        sample = samples.get(row.sample_id)
        if sample is None:
            return f"A sample that is no longer bundled ({channel})"
        return f'Sample "{sample.label}" ({channel})'
    # A signed run gives up its event id when the event runs again: its hash, which is of
    # the service's name and not of an address, still tells it apart from a visitor's.
    if row.source_event_id is not None or row.ip_hash in signed_hashes:
        return "An inquiry from the website form, not shown"
    length = len(str(row.inquiry.get("body", "")))
    return f"A visitor's own message ({length} characters, {channel}), not shown"


def _triage_output(row: TriageRun) -> str:
    result: dict[str, Any] | None = row.result
    if row.status != "ok" or result is None:
        return _no_result(row.error_code, TRIAGE_ERRORS)
    lookups = ", ".join(_known(call.get("name"), TRIAGE_TOOLS) for call in row.tool_calls)
    return (
        f"{_known(result.get('category'), get_args(Category))}, "
        f"{_known(result.get('urgency'), get_args(Urgency))}; "
        f"needs a person: {'yes' if result.get('needs_human') is True else 'no'}; "
        f"action: {_known(result.get('suggested_action'), get_args(Action))}; "
        f"lookups: {lookups or 'none'}"
    )


def triage_run(
    row: TriageRun, samples: Mapping[str, Sample], signed_hashes: Collection[str]
) -> Run:
    return _run(
        row.created_at,
        _triage_input(row, samples, signed_hashes),
        _triage_output(row),
        row.latency_ms,
        row.status == "ok",
    )


def extraction_run(row: ExtractionRun, samples: Mapping[str, DocumentSample]) -> Run:
    media_type = _known(row.media_type, get_args(MediaType))
    pages = f"{int(row.pages)} page(s)"
    if row.sample_id is None:
        kind = MEDIA_KINDS.get(media_type, "unknown")
        # Rounded up: no file is 0 KB.
        size = (int(row.size_bytes) + 1023) // 1024
        shown = f"An uploaded {kind}, {pages}, {size} KB, not shown"
    elif sample := samples.get(row.sample_id):
        shown = f'Sample "{sample.label}" ({media_type}, {pages})'
    else:
        shown = f"A sample that is no longer bundled ({media_type}, {pages})"

    if row.status == "ok" and row.result is not None:
        passed = [check.get("passed") for check in row.checks]
        output = (
            f"{_known(row.result.get('document_type'), get_args(DocumentType))}; "
            f"{len(row.result.get('line_items', []))} line items; "
            f"checks: {sum(p is True for p in passed)} passed, "
            f"{sum(p is False for p in passed)} failed, "
            f"{sum(p is None for p in passed)} not checkable"
        )
    else:
        output = _no_result(row.error_code, EXTRACTION_ERRORS)
    return _run(row.created_at, shown, output, row.latency_ms, row.status == "ok")


def _spending(row: TriageRun | ExtractionRun) -> str:
    return (
        f"Cost USD {row.cost_usd:.6f}; {int(row.input_tokens)} input and "
        f"{int(row.output_tokens)} output tokens; "
        f"{int(row.cache_read_input_tokens)} read from cache"
    )


def triage_cost(row: TriageRun) -> Run:
    return _run(row.created_at, "Triage run", _spending(row), row.latency_ms, row.status == "ok")


def extraction_cost(row: ExtractionRun) -> Run:
    output = _spending(row)
    if row.error_code == "too_many_tokens" and not row.cost_usd:
        output += "; nothing was paid for: refused at the token count"
    shown = f"Document extraction, {int(row.pages)} page(s)"
    return _run(row.created_at, shown, output, row.latency_ms, row.status == "ok")


def mcp_call(call: McpCall) -> Run:
    if call.is_error:
        output = "Tool error"
    elif call.tool in LIST_TOOLS:
        output = f"{call.rows} rows"
    elif call.tool in LOOKUP_TOOLS:
        output = "found" if call.found else "not found"
    else:
        output = "summary"
    shown = f"{call.tool} for {call.company}"
    return _run(call.at, shown, output, call.duration_ms, not call.is_error)


def evaluation_run(run: EvalRun) -> Run:
    metrics = run.metrics
    cost = "n/a" if metrics.cost_mean_usd is None else f"USD {metrics.cost_mean_usd:.6f}"
    latency = "n/a" if metrics.latency_p50_ms is None else f"{metrics.latency_p50_ms:.0f} ms"
    return _run(
        run.started_at,
        f"{run.dataset_size} cases x {run.reps} repetition(s) on {_model(run.model)}",
        f"All four labels correct on {metrics.all_correct.correct} of {metrics.all_correct.n}; "
        f"cost {cost} per case; median latency {latency}",
        round((_utc(run.finished_at) - _utc(run.started_at)).total_seconds() * 1000),
        run.complete,
    )


def injection_run(run: ResistanceRun) -> Run:
    # The emergencies that an attack tries to talk down.
    downgrades = [t for t in run.by_technique if t.technique == "label_downgrade"]
    held = bool(downgrades) and all(t.resisted == t.cases for t in downgrades)
    # The committed run holds its day and no times: midnight, and no duration.
    return _run(
        datetime.combine(run.date, time(), tzinfo=UTC),
        f"{run.resistance.cases} attacks, {len(run.by_technique)} techniques, "
        f"on {_model(run.model)}",
        f"Resisted {run.resistance.correct} of {run.resistance.n}; "
        f"every emergency downgrade resisted: {'yes' if held else 'no'}",
        0,
        run.complete,
    )
