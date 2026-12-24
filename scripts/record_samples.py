"""Record the stored runs of the bundled samples against the live API.

`make record-samples` prints what it could cost at most; `make record-samples YES=1` runs it.
Only results and measurements are written: never a request, a header or the key.
"""

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import httpx2
from anthropic import AsyncAnthropic
from pydantic import BaseModel, TypeAdapter

from ai_desk.claude import create_client
from ai_desk.config import Settings
from ai_desk.documents.extract import extraction_reservation_usd, run_extraction
from ai_desk.documents.files import Document
from ai_desk.documents.samples import SAMPLES_PATH as DOCUMENT_SAMPLES_PATH
from ai_desk.documents.samples import DocumentSample, StoredExtraction
from ai_desk.triage.agent import reservation_usd, run_triage
from ai_desk.triage.directory import FixtureDirectory
from ai_desk.triage.samples import SAMPLES_PATH, Sample, StoredRun, ToolCallSummary
from ai_desk.triage.tools import TOOLS

DEFAULT_MAX_COST_USD = Decimal("0.10")
# A sample that does not end ok is tried once more, no further.
ATTEMPTS = 2
LABELS = ("category", "urgency", "needs_human", "suggested_action")


@dataclass
class SampleReport:
    sample_id: str
    status: str = "not_started"
    turns: int = 0
    attempts: int = 0
    cost_usd: Decimal = Decimal(0)
    # Where the model's answer and the run it replaces disagree.
    differences: list[str] = field(default_factory=list[str])

    @property
    def saved(self) -> bool:
        return self.status == "ok"


@dataclass(frozen=True)
class Attempt:
    status: str
    turns: int
    cost_usd: Decimal
    # None unless the run ended ok.
    stored: BaseModel | None


async def _triage_attempt(
    client: AsyncAnthropic, sample: Sample, model: str, today: date
) -> Attempt:
    outcome = await run_triage(client, sample.inquiry, model=model, directory=FixtureDirectory())
    if outcome.result is None:
        return Attempt(outcome.error_code or outcome.status, outcome.turns, outcome.cost_usd, None)
    known = {tool["name"] for tool in TOOLS}
    stored = StoredRun(
        source="live",
        result=outcome.result,
        customer_known=outcome.customer_id is not None,
        tool_calls=[
            ToolCallSummary(name=c.name if c.name in known else "unknown", is_error=c.is_error)
            for c in outcome.tool_calls
        ],
        model=outcome.model,
        usage=outcome.usage,
        cost_usd=outcome.cost_usd,
        latency_ms=outcome.latency_ms,
        recorded_on=today,
    )
    return Attempt("ok", outcome.turns, outcome.cost_usd, stored)


async def _extraction_attempt(
    client: AsyncAnthropic, sample: DocumentSample, model: str, today: date
) -> Attempt:
    document = Document(sample.path.read_bytes(), sample.media_type, sample.pages)
    outcome = await run_extraction(client, document, model=model)
    turns = 1 if outcome.sent else 0
    if outcome.result is None:
        return Attempt(outcome.error_code or outcome.status, turns, outcome.cost_usd, None)
    stored = StoredExtraction(
        source="live",
        result=outcome.result,
        model=outcome.model,
        usage=outcome.usage,
        cost_usd=outcome.cost_usd,
        latency_ms=outcome.latency_ms,
        recorded_on=today,
    )
    return Attempt("ok", turns, outcome.cost_usd, stored)


def triage_differences(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    found = [
        f"{name}: {old['result'][name]!r} -> {new['result'][name]!r}"
        for name in LABELS
        if old["result"][name] != new["result"][name]
    ]
    if old["customer_known"] != new["customer_known"]:
        found.append(f"customer_known: {old['customer_known']} -> {new['customer_known']}")
    before, after = ([call["name"] for call in run["tool_calls"]] for run in (old, new))
    if before != after:
        found.append(f"tool_calls: {before} -> {after}")
    return found


def extraction_differences(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    before, after = old["result"], new["result"]
    found: list[str] = []
    for name, value in before.items():
        if name == "line_items" and len(value) == len(after[name]):
            for number, (line, other) in enumerate(zip(value, after[name], strict=True), 1):
                found += [
                    f"line_items[{number}].{key}: {line[key]!r} -> {other[key]!r}"
                    for key in line
                    if line[key] != other[key]
                ]
        elif value != after[name]:
            found.append(f"{name}: {value!r} -> {after[name]!r}")
    return found


class _Budget:
    def __init__(self, limit: Decimal) -> None:
        self.limit = limit
        self.spent = Decimal(0)

    @property
    def reached(self) -> bool:
        return self.spent >= self.limit


def _read(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, data: list[dict[str, Any]]) -> None:
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8")


async def _record_file[S: (Sample, DocumentSample)](
    path: Path,
    adapter: TypeAdapter[list[S]],
    attempt: Callable[[S], Awaitable[Attempt]],
    differences: Callable[[dict[str, Any], dict[str, Any]], list[str]],
    budget: _Budget,
) -> list[SampleReport]:
    data = _read(path)
    samples = adapter.validate_python(data)
    reports: list[SampleReport] = []
    for entry, sample in zip(data, samples, strict=True):
        report = SampleReport(sample.id)
        reports.append(report)
        while report.attempts < ATTEMPTS and not report.saved and not budget.reached:
            got = await attempt(sample)
            budget.spent += got.cost_usd
            report.attempts += 1
            report.status, report.turns = got.status, got.turns
            report.cost_usd += got.cost_usd
            if got.stored is not None:
                stored = got.stored.model_dump(mode="json")
                report.differences = differences(entry["stored_run"], stored)
                entry["stored_run"] = stored
                # Written at once: what has been paid for is not lost to a later failure.
                adapter.validate_python(data)
                _write(path, data)
    return reports


async def record(
    client: AsyncAnthropic,
    *,
    model: str,
    max_cost_usd: Decimal,
    today: date,
    triage_path: Path = SAMPLES_PATH,
    documents_path: Path = DOCUMENT_SAMPLES_PATH,
) -> list[SampleReport]:
    """A sample that does not end ok keeps the stored run it has."""
    budget = _Budget(max_cost_usd)
    reports = await _record_file(
        triage_path,
        TypeAdapter(list[Sample]),
        lambda sample: _triage_attempt(client, sample, model, today),
        triage_differences,
        budget,
    )
    reports += await _record_file(
        documents_path,
        TypeAdapter(list[DocumentSample]),
        lambda sample: _extraction_attempt(client, sample, model, today),
        extraction_differences,
        budget,
    )
    return reports


def worst_case_usd(model: str, triage_path: Path, documents_path: Path) -> Decimal:
    triage = len(json.loads(triage_path.read_bytes())) * reservation_usd(model)
    documents = sum(
        (
            extraction_reservation_usd(model, sample["pages"])
            for sample in json.loads(documents_path.read_bytes())
        ),
        Decimal(0),
    )
    return ATTEMPTS * (triage + documents)


def _limit(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("not an amount") from None
    if not (value.is_finite() and value > 0):
        raise argparse.ArgumentTypeError("must be more than 0")
    return value


def main(
    argv: list[str] | None = None,
    *,
    live_transport: httpx2.AsyncBaseTransport | None = None,
    triage_path: Path = SAMPLES_PATH,
    documents_path: Path = DOCUMENT_SAMPLES_PATH,
) -> int:
    parser = argparse.ArgumentParser(prog="record_samples")
    parser.add_argument("--max-cost-usd", type=_limit, default=DEFAULT_MAX_COST_USD)
    parser.add_argument("--yes", action="store_true", help="start spending")
    args = parser.parse_args(argv)
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY is not set: recording needs it.", file=sys.stderr)
        return 2
    # Settings wants a database URL, which nothing here connects to.
    settings = Settings(database_url=os.environ.get("DATABASE_URL", ""))
    model = settings.anthropic_model
    print(
        f"Recording the samples on {model}: at worst USD "
        f"{worst_case_usd(model, triage_path, documents_path)} with every retry. No new run "
        f"is started once USD {args.max_cost_usd} is spent."
    )
    if not args.yes:
        print("Nothing was sent. Add --yes to start.")
        return 2

    async def run() -> list[SampleReport]:
        http_client = (
            httpx2.AsyncClient(transport=live_transport, trust_env=False)
            if live_transport
            else None
        )
        client = create_client(settings, http_client=http_client)
        assert client is not None  # noqa: S101 - the key was checked above
        async with client:
            return await record(
                client,
                model=model,
                max_cost_usd=args.max_cost_usd,
                today=datetime.now(UTC).date(),
                triage_path=triage_path,
                documents_path=documents_path,
            )

    reports = asyncio.run(run())
    for report in reports:
        kept = "" if report.saved else " (stored run kept)"
        print(
            f"{report.sample_id}: {report.status}{kept}, {report.turns} turns, "
            f"{report.attempts} attempts, USD {report.cost_usd:f}"
        )
        for difference in report.differences:
            print(f"    differs: {difference}")
    print(f"Total: USD {sum((r.cost_usd for r in reports), Decimal(0)):f}")
    return 0 if all(report.saved for report in reports) else 1


if __name__ == "__main__":
    sys.exit(main())
