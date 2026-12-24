"""What the transports make of answers that are not answers, and of requests that changed."""

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import pytest
from claude_replay import replay_client
from eval_support import (
    MODEL,
    AnsweringTransport,
    answer,
    case,
    interactions,
    run,
    scripted,
)

from ai_desk.evals.baselines import oracle_interactions, recorded_client_for
from ai_desk.evals.dataset import EvalCase, load_dataset
from ai_desk.evals.recordings import save_recording
from ai_desk.evals.report import EvalRun
from ai_desk.evals.runner import observed_client
from ai_desk.replay import RecordingTransport, ReplayTransport
from ai_desk.triage import agent, pricing
from ai_desk.triage.directory import DIRECTORY_PATH, FixtureDirectory

DATASET = Path(__file__).resolve().parents[2] / "evals" / "dataset" / "triage.jsonl"
HTML = b"<html><body>Please sign in to the network</body></html>"


def html(status: int, content_type: str = "text/html") -> httpx2.Response:
    return httpx2.Response(status, content=HTML, headers={"content-type": content_type})


def shared(transport: httpx2.AsyncBaseTransport) -> Any:
    return lambda a_case, rep: observed_client(transport, replay_client)


@pytest.mark.parametrize("content_type", ["text/html", "application/json"])
def test_a_200_that_is_no_message_is_an_error_not_a_wrong_answer(content_type: str) -> None:
    subject = case("a")
    transport = AnsweringTransport(
        [subject], lambda c, rep: answer(c) if rep == 1 else html(200, content_type)
    )

    result = run([subject], shared(transport), reps=2, concurrency=1)

    assert [(row.rep, row.row_class) for row in result.rows] == [(1, "scored")]
    assert [(error.rep, error.code) for error in result.errors] == [(2, "bad_response")]
    assert result.complete is False
    assert result.metrics.accuracy["category"].n == 1


def test_a_json_body_that_is_no_message_is_an_error_too() -> None:
    transport = AnsweringTransport([case("a")], lambda c, rep: httpx2.Response(200, json={}))

    result = run([case("a")], shared(transport))

    assert result.rows == []
    assert [error.code for error in result.errors] == ["bad_response"]


@pytest.mark.parametrize(
    ("status", "code"), [(200, "bad_response"), (503, "api_error"), (429, "rate_limited")]
)
def test_a_recorded_rep_ends_like_any_other(status: int, code: str) -> None:
    subject = case("a")
    transport = AnsweringTransport([subject], lambda c, rep: html(status))
    recorder = RecordingTransport(transport)

    def client_for(a_case: EvalCase, rep: int) -> Any:
        return observed_client(recorder if rep == 1 else transport, replay_client)

    result = run([subject], client_for, reps=2, concurrency=1)

    assert [error.code for error in result.errors] == [code, code]
    assert recorder.interactions == []


def test_the_cost_of_a_mismatched_answer_is_kept() -> None:
    [interaction] = interactions("routine_no_tools")
    interaction["response"]["body"]["model"] = "claude-other-model"

    result = run([case("a")], scripted({"a": [interaction]}))

    [error] = result.errors
    # 1100 input and 210 output tokens of claude-haiku-5-5.
    assert error.cost_usd == Decimal("0.000215")
    assert result.metrics.cost_errors_usd == Decimal("0.000215")
    assert result.metrics.cost_total_usd == Decimal("0.000215")


def test_unanswered_emergencies_count_against_recall() -> None:
    cases = load_dataset(DATASET)
    script = {
        c.id: interactions("invalid_output")
        if c.expected.urgency == "emergency"
        else oracle_interactions(c, MODEL)
        for c in cases
    }

    metrics = run(cases, scripted(script)).metrics

    recall = metrics.needs_human["recall"]
    assert (recall.correct, recall.n) == (10, 21)
    assert (metrics.needs_human["precision"].correct, metrics.needs_human["precision"].n) == (
        10,
        10,
    )
    assert metrics.urgency_confusion["emergency"] == {
        "emergency": 0,
        "urgent": 0,
        "routine": 0,
        "no_answer": 11,
    }


BURST = case(
    "burst",
    category="plumbing",
    urgency="emergency",
    needs_human=True,
    actions=("escalate",),
    body="A pipe has burst under the sink.",
).model_copy(
    update={
        "inquiry": case().inquiry.model_copy(
            update={
                "body": "A pipe has burst under the sink.",
                "customer_email": "odile.harrant@example.com",
            }
        )
    }
)


@pytest.fixture
def recorded(tmp_path: Path) -> Path:
    """A two-turn answer, recorded through the transport a live run records with."""
    recorder = RecordingTransport(ReplayTransport(interactions("parallel_tools")))
    result = run([BURST], shared(recorder))
    assert [row.row_class for row in result.rows] == ["scored"]
    save_recording(tmp_path, BURST, recorder.interactions, run_id="one")
    return tmp_path


def replayed(stored: Path, subject: EvalCase = BURST, **kwargs: Any) -> EvalRun:
    return run([subject], recorded_client_for(stored), **kwargs)


def assert_stale(result: EvalRun) -> None:
    assert result.rows == []
    assert [error.code for error in result.errors] == ["stale_recording"]


def test_an_unchanged_request_replays(recorded: Path) -> None:
    result = replayed(recorded)

    assert [row.row_class for row in result.rows] == ["scored"]
    assert result.complete is True
    stored = json.loads((recorded / "burst.json").read_text(encoding="utf-8"))
    digests = [item["request_sha256"] for item in stored["interactions"]]
    assert len(digests) == 2 and digests[0] != digests[1]
    assert "headers" not in json.dumps(stored)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SYSTEM", [{"type": "text", "text": "Another prompt."}]),
        ("TOOLS", agent.TOOLS[:1]),
        ("OUTPUT_CONFIG", agent.OUTPUT_CONFIG | {"effort": "medium"}),
        ("MAX_TOKENS", 1000),
    ],
)
def test_a_changed_request_setting_is_stale(
    recorded: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: object
) -> None:
    monkeypatch.setattr(agent, name, value)

    assert_stale(replayed(recorded))


def test_another_model_is_stale(recorded: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    prices = pricing.PRICES_PER_MTOK[MODEL]
    monkeypatch.setitem(pricing.PRICES_PER_MTOK, "claude-other-model", prices)

    assert_stale(replayed(recorded, model="claude-other-model"))


def test_another_message_is_stale(recorded: Path) -> None:
    changed = BURST.model_copy(
        update={"inquiry": BURST.inquiry.model_copy(update={"body": "Changed since."})}
    )

    assert_stale(replayed(recorded, changed))


def test_another_tool_result_is_stale(recorded: Path, tmp_path: Path) -> None:
    data = json.loads(DIRECTORY_PATH.read_text(encoding="utf-8"))
    data["services"][0]["call_out_fee"] = "USD 99"
    edited = tmp_path / "directory.data"
    edited.write_text(json.dumps(data), encoding="utf-8")

    assert_stale(replayed(recorded, directory=FixtureDirectory(edited)))


def test_the_prompt_fingerprint_is_of_what_was_sent(
    recorded: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = replayed(recorded).prompt_fingerprint
    monkeypatch.setattr(agent, "SYSTEM", [{"type": "text", "text": "Another prompt."}])

    after = run([case("a")], scripted({"a": interactions("routine_quote")})).prompt_fingerprint

    assert before is not None and after is not None
    assert before != after
