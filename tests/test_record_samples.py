"""The writing and checking of the samples' stored runs, against replayed responses."""

import asyncio
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import record_samples
from claude_replay import DUMMY_API_KEY, ReplayTransport, recorded_usage, replay_client
from documents_support import cassette

from ai_desk.documents.samples import SAMPLES_PATH as DOCUMENT_SAMPLES_PATH
from ai_desk.documents.samples import StoredExtraction
from ai_desk.replay import ReplayTransport as Interactions
from ai_desk.triage.pricing import cost_usd
from ai_desk.triage.samples import SAMPLES_PATH, load_samples

MODEL = "claude-haiku-5-5"
TODAY = date(2026, 12, 24)


@pytest.fixture
def files(tmp_path: Path) -> tuple[Path, Path]:
    """Two inquiries and one document, each with a stored run to be replaced."""
    paths: list[Path] = []
    for source, count, name in ((SAMPLES_PATH, 2, "a"), (DOCUMENT_SAMPLES_PATH, 1, "b")):
        data = json.loads(source.read_text(encoding="utf-8"))[:count]
        for entry in data:
            stored = entry["stored_run"]
            stored.update(source="example", model=None, usage=None, cost_usd=None)
            stored.update(latency_ms=None, recorded_on=None)
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        paths.append(path)
    return paths[0], paths[1]


def answers(*cassettes: str) -> list[dict[str, Any]]:
    triage = [item for name in cassettes for item in ReplayTransport(name).interactions]
    return triage + cassette("extraction_ok")


def stored(path: Path) -> list[dict[str, Any]]:
    return [entry["stored_run"] for entry in json.loads(path.read_text(encoding="utf-8"))]


def run(
    files: tuple[Path, Path], interactions: list[dict[str, Any]], limit: str = "0.10"
) -> tuple[list[record_samples.SampleReport], Interactions]:
    transport = Interactions(interactions)

    async def call() -> list[record_samples.SampleReport]:
        async with replay_client(transport) as client:
            return await record_samples.record(
                client,
                model=MODEL,
                max_cost_usd=Decimal(limit),
                today=TODAY,
                triage_path=files[0],
                documents_path=files[1],
            )

    reports = asyncio.run(call())
    assert transport.violations == []
    return reports, transport


def test_stored_runs_become_recorded_ones(files: tuple[Path, Path]) -> None:
    reports, _ = run(files, answers("routine_no_tools", "routine_no_tools"))

    assert [(r.status, r.turns, r.attempts) for r in reports] == [("ok", 1, 1)] * 3
    triage = load_samples(files[0])
    [usage] = recorded_usage("routine_no_tools")
    for sample, report in zip(triage.values(), reports, strict=False):
        saved = sample.stored_run
        assert (saved.source, saved.model, saved.recorded_on) == ("live", MODEL, TODAY)
        assert saved.usage == usage
        assert saved.cost_usd == report.cost_usd == cost_usd(MODEL, usage)
        assert saved.result.category == "cleaning"
        assert saved.tool_calls == []
    # The answer is for a cleaning quote, the samples are not.
    assert any(d.startswith("category: 'plumbing' -> 'cleaning'") for d in reports[0].differences)
    [document] = stored(files[1])
    assert StoredExtraction.model_validate(document).source == "live"
    assert document["recorded_on"] == "2026-12-24"


def test_the_file_is_written_in_a_fixed_key_order(files: tuple[Path, Path]) -> None:
    run(files, answers("routine_no_tools", "routine_no_tools"))

    assert list(stored(files[0])[0]) == list(record_samples.StoredRun.model_fields)
    assert list(stored(files[1])[0]) == list(StoredExtraction.model_fields)
    text = files[0].read_text(encoding="utf-8")
    assert text.endswith("]\n")
    for never in (DUMMY_API_KEY, "x-api-key", "request_sha256", "<inquiry>"):
        assert never not in text


def test_a_failed_run_is_tried_once_more_and_keeps_what_is_stored(
    files: tuple[Path, Path],
) -> None:
    before = stored(files[0])[0]

    reports, transport = run(files, answers("refusal", "refusal", "routine_no_tools"))

    assert [(r.status, r.attempts) for r in reports] == [("refusal", 2), ("ok", 1), ("ok", 1)]
    assert stored(files[0])[0] == before
    assert stored(files[0])[1]["source"] == "live"
    assert reports[0].cost_usd == 2 * cost_usd(MODEL, *recorded_usage("refusal"))
    assert len(transport.requests) == len(transport.interactions)


def test_nothing_is_started_once_the_limit_is_spent(files: tuple[Path, Path]) -> None:
    reports, transport = run(files, answers("routine_no_tools"), limit="0.000001")

    assert [r.status for r in reports] == ["ok", "not_started", "not_started"]
    assert len(transport.requests) == 1
    assert [entry["source"] for entry in stored(files[0])] == ["live", "example"]
    assert stored(files[1])[0]["source"] == "example"


@pytest.mark.parametrize(
    ("key", "argv", "message"),
    [
        ("", ["--yes"], "ANTHROPIC_API_KEY is not set"),
        (DUMMY_API_KEY, [], "Nothing was sent"),
    ],
)
def test_it_sends_nothing_without_a_key_and_a_yes(
    files: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    key: str,
    argv: list[str],
    message: str,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    transport = Interactions([])

    code = record_samples.main(
        argv, live_transport=transport, triage_path=files[0], documents_path=files[1]
    )

    assert code == 2
    assert transport.requests == []
    captured = capsys.readouterr()
    assert message in captured.out + captured.err
