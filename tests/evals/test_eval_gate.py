"""Baselines, recordings, the regression gate and the command line."""

import json
import shutil
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from eval_support import MODEL, STARTED, case, interactions, run

from ai_desk.evals import cli, recordings
from ai_desk.evals.baselines import null_client_for, oracle_client_for, oracle_interactions
from ai_desk.evals.dataset import EvalCase, load_dataset
from ai_desk.evals.gate import Baseline, baseline_from, check, load_baseline
from ai_desk.evals.metrics import FIELDS, Metrics
from ai_desk.evals.publish import Report
from ai_desk.evals.recordings import (
    RecordingError,
    load_recording,
    request_fingerprint,
    save_recording,
)
from ai_desk.evals.report import EvalRun
from ai_desk.replay import ReplayTransport

REPOSITORY = Path(__file__).resolve().parents[2]
DATASET = REPOSITORY / "evals" / "dataset" / "triage.jsonl"


@pytest.fixture(scope="module")
def cases() -> list[EvalCase]:
    return load_dataset(DATASET)


@pytest.fixture
def transport_calls(monkeypatch: pytest.MonkeyPatch) -> list[ReplayTransport]:
    calls: list[ReplayTransport] = []
    handle = ReplayTransport.handle_async_request

    async def counted(self: ReplayTransport, request: Any) -> Any:
        calls.append(self)
        return await handle(self, request)

    monkeypatch.setattr(ReplayTransport, "handle_async_request", counted)
    return calls


@pytest.fixture
def evals_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A private evals directory: the dataset and a baseline, no recordings."""
    root = tmp_path / "evals"
    (root / "dataset").mkdir(parents=True)
    shutil.copy(DATASET, root / "dataset" / "triage.jsonl")
    (root / "baseline.json").write_text('{"kind": "none"}\n', encoding="utf-8")
    monkeypatch.setenv("EVALS_DIR", str(root))
    return root


def test_oracle_scores_everything(
    cases: list[EvalCase], transport_calls: list[ReplayTransport]
) -> None:
    result = run(cases, oracle_client_for(MODEL), kind="oracle")

    assert [result.metrics.accuracy[field].value for field in FIELDS] == [1.0] * 4
    assert result.metrics.all_correct.value == 1.0
    assert result.metrics.accuracy["category"].n == len(cases)
    assert len(transport_calls) == len({id(t) for t in transport_calls}) == len(cases)


def test_null_scores_exactly_the_majority_baseline(
    cases: list[EvalCase], transport_calls: list[ReplayTransport]
) -> None:
    result = run(cases, null_client_for(cases, MODEL), kind="null")

    for field in FIELDS:
        assert result.metrics.accuracy[field].value == result.metrics.majority_baseline[field]
    assert result.metrics.all_correct.value == result.metrics.majority_baseline["all_correct"]
    assert len(transport_calls) == len(cases)


def good_metrics() -> Metrics:
    return run([case("a")], oracle_client_for(MODEL), kind="oracle").metrics


def baseline_of(metrics: Metrics) -> Baseline:
    costed = metrics.model_copy(update={"cost_mean_usd": Decimal("0.001")})
    return baseline_from(costed, MODEL)


def with_accuracy(metrics: Metrics, field: str, value: float) -> Metrics:
    changed = metrics.accuracy[field].model_copy(update={"value": value})
    return metrics.model_copy(update={"accuracy": metrics.accuracy | {field: changed}})


def test_gate_passes_at_the_baseline_and_within_tolerance() -> None:
    metrics = good_metrics().model_copy(update={"cost_mean_usd": Decimal("0.0012")})
    baseline = baseline_of(metrics)

    assert check(metrics, baseline) == []
    assert check(with_accuracy(metrics, "urgency", 0.97), baseline) == []


@pytest.mark.parametrize("field", [*FIELDS, "all_correct"])
def test_gate_fails_on_an_accuracy_drop(field: str) -> None:
    metrics = good_metrics()
    baseline = baseline_of(metrics)
    if field == "all_correct":
        dropped = metrics.all_correct.model_copy(update={"value": 0.96})
        worse = metrics.model_copy(update={"all_correct": dropped})
    else:
        worse = with_accuracy(metrics, field, 0.96)

    [regression] = check(worse, baseline)

    assert regression.metric == field


@pytest.mark.parametrize(
    ("update", "metric"),
    [
        ({"cost_mean_usd": Decimal("0.00121")}, "mean_cost_usd"),
        ({"invalid_rate": 0.03}, "invalid_rate"),
        ({"refused_rate": 0.03}, "refused_rate"),
        ({"truncated_rate": 0.03}, "truncated_rate"),
        ({"complete": False}, "complete"),
    ],
)
def test_gate_fails_on_cost_rates_and_incomplete(update: dict[str, Any], metric: str) -> None:
    metrics = good_metrics()

    [regression] = check(metrics.model_copy(update=update), baseline_of(metrics))

    assert regression.metric == metric


@pytest.mark.parametrize("name", ["invalid_rate", "refused_rate", "truncated_rate"])
def test_gate_allows_a_rate_to_rise_by_the_allowance(name: str) -> None:
    metrics = good_metrics()

    assert check(metrics.model_copy(update={name: 0.02}), baseline_of(metrics)) == []


@pytest.mark.parametrize("name", ["invalid_rate", "refused_rate", "truncated_rate"])
def test_a_live_baseline_needs_every_rate(name: str) -> None:
    data = baseline_of(good_metrics()).model_dump(mode="json")

    with pytest.raises(ValueError):
        Baseline.model_validate(data | {name: None})


def test_without_a_baseline_only_completeness_is_checked() -> None:
    metrics = good_metrics()
    none = Baseline(kind="none")

    assert check(with_accuracy(metrics, "category", 0.0), none) == []
    assert [r.metric for r in check(metrics.model_copy(update={"complete": False}), none)] == [
        "complete"
    ]


def test_a_live_baseline_needs_its_figures(tmp_path: Path) -> None:
    path = tmp_path / "baseline.json"
    path.write_text('{"kind": "live"}', encoding="utf-8")

    with pytest.raises(ValueError):
        load_baseline(path)


def test_fingerprint_covers_the_model_and_the_message() -> None:
    first = request_fingerprint(case("a"), MODEL)

    assert first == request_fingerprint(case("b"), MODEL)
    assert first != request_fingerprint(case("a", body="Something else"), MODEL)
    assert first != request_fingerprint(case("a"), "claude-other")


def test_recording_round_trip_and_staleness(tmp_path: Path) -> None:
    subject = case("a")
    save_recording(tmp_path, subject, MODEL, interactions("routine_quote"))

    assert load_recording(tmp_path, subject, MODEL) == interactions("routine_quote")
    with pytest.raises(RecordingError) as stale:
        load_recording(tmp_path, case("a", body="Changed since"), MODEL)
    assert stale.value.code == "stale_recording"
    with pytest.raises(RecordingError) as missing:
        load_recording(tmp_path, case("b"), MODEL)
    assert missing.value.code == "missing_recording"


def test_hand_written_recording_skips_the_fingerprint(tmp_path: Path) -> None:
    data = {"name": "a", "recorded": False, "interactions": interactions("routine_quote")}
    (tmp_path / "a.json").write_text(json.dumps(data), encoding="utf-8")

    assert load_recording(tmp_path, case("a"), MODEL) == data["interactions"]


def test_edited_fixture_data_makes_a_recording_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    subject = case("a")
    save_recording(tmp_path, subject, MODEL, interactions("routine_quote"))
    before = request_fingerprint(subject, MODEL)
    data = json.loads(recordings.DIRECTORY_PATH.read_text(encoding="utf-8"))
    data["services"][0]["call_out_fee"] = "USD 99"
    edited = tmp_path / "directory-edited.data"
    edited.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(recordings, "DIRECTORY_PATH", edited)

    assert request_fingerprint(subject, MODEL) != before
    with pytest.raises(RecordingError) as stale:
        load_recording(tmp_path, subject, MODEL)
    assert stale.value.code == "stale_recording"


def write_recordings(root: Path, cases: list[EvalCase], wrong: int = 0) -> None:
    """Oracle answers as hand-written recordings; the first `wrong` have another category."""
    directory = root / "recordings"
    directory.mkdir()
    for number, subject in enumerate(cases):
        answers = oracle_interactions(subject, MODEL)
        if number < wrong:
            block = answers[0]["response"]["body"]["content"][0]
            result = json.loads(block["text"])
            result["category"] = "other" if result["category"] != "other" else "billing"
            block["text"] = json.dumps(result)
        data = {"name": subject.id, "recorded": False, "interactions": answers}
        (directory / f"{subject.id}.json").write_text(json.dumps(data), encoding="utf-8")


def write_live_baseline(root: Path) -> None:
    baseline = {
        "kind": "live",
        "model": MODEL,
        "tolerance": 0.03,
        "accuracy": {field: 1.0 for field in FIELDS},
        "all_correct": 1.0,
        "mean_cost_usd": "0",
        "invalid_rate": 0.0,
        "refused_rate": 0.0,
        "truncated_rate": 0.0,
    }
    (root / "baseline.json").write_text(json.dumps(baseline), encoding="utf-8")


def test_check_on_the_repository_as_committed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("EVALS_DIR", raising=False)

    assert cli.main(["check"]) == 0

    assert "No live baseline exists" in capsys.readouterr().out


def test_check_passes_good_recordings(
    evals_copy: Path, cases: list[EvalCase], capsys: pytest.CaptureFixture[str]
) -> None:
    write_recordings(evals_copy, cases)
    write_live_baseline(evals_copy)

    assert cli.main(["check"]) == 0
    assert "No regression" in capsys.readouterr().out


def test_check_fails_wrong_recordings_and_names_the_field(
    evals_copy: Path, cases: list[EvalCase], capsys: pytest.CaptureFixture[str]
) -> None:
    write_recordings(evals_copy, cases, wrong=3)
    write_live_baseline(evals_copy)

    assert cli.main(["check"]) == 1
    out = capsys.readouterr().out
    assert "REGRESSION category" in out
    assert "REGRESSION urgency" not in out


@pytest.mark.parametrize("baseline", ["none", "live"])
def test_check_fails_a_stale_recording(
    evals_copy: Path,
    cases: list[EvalCase],
    capsys: pytest.CaptureFixture[str],
    baseline: str,
) -> None:
    write_recordings(evals_copy, cases)
    if baseline == "live":
        write_live_baseline(evals_copy)
    save_recording(
        evals_copy / "recordings",
        cases[0].model_copy(update={"inquiry": cases[1].inquiry}),
        MODEL,
        oracle_interactions(cases[0], MODEL),
    )

    assert cli.main(["check"]) == 1
    assert f"{cases[0].id}: stale_recording" in capsys.readouterr().out


def test_check_fails_a_live_baseline_without_recordings(
    evals_copy: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_live_baseline(evals_copy)

    assert cli.main(["check"]) == 1
    assert "no recordings" in capsys.readouterr().out


def test_live_without_a_key_stops_before_anything_else(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    # Nothing to read here: reaching the dataset would raise.
    monkeypatch.setenv("EVALS_DIR", str(tmp_path / "missing"))
    out = tmp_path / "report.json"

    code = cli.main(["live", "--max-cost-usd", "1", "--out", str(out), "--yes"])

    assert code == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err
    assert not out.exists()


@pytest.fixture
def fake_key(monkeypatch: pytest.MonkeyPatch) -> str:
    key = "test-key-not-real"
    monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    return key


def test_live_without_yes_does_not_start(
    fake_key: str, evals_copy: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    transport = ReplayTransport([])
    out = tmp_path / "report.json"

    code = cli.main(
        ["live", "--reps", "2", "--max-cost-usd", "1", "--out", str(out)],
        live_transport=transport,
    )

    assert code == 2
    # 43 cases x 2 reps x USD 0.010496.
    assert "USD 0.902656" in capsys.readouterr().out
    assert transport.requests == []
    assert not out.exists()


class Repeating(ReplayTransport):
    """The same answer for every request."""

    async def handle_async_request(self, request: Any) -> Any:
        self.requests.clear()
        return await super().handle_async_request(request)


def test_live_run_writes_report_and_recordings(
    fake_key: str, evals_copy: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "reports" / "run.json"

    code = cli.main(
        ["live", "--reps", "2", "--max-cost-usd", "1", "--out", str(out), "--record", "--yes"],
        live_transport=Repeating(interactions("routine_quote")),
    )

    assert code == 0
    report = Report.model_validate_json(out.read_text(encoding="utf-8"))
    [live] = report.runs
    assert (report.kind, len(live.rows), live.complete) == ("live", 86, True)
    markdown = out.with_suffix(".md").read_text(encoding="utf-8")
    assert markdown.startswith("Live run of ")
    assert fake_key not in markdown
    recordings = sorted((evals_copy / "recordings").glob("*.json"))
    assert len(recordings) == 43
    text = recordings[0].read_text(encoding="utf-8")
    assert json.loads(text)["recorded"] is True
    assert fake_key not in text + out.read_text(encoding="utf-8")
    printed = capsys.readouterr().out
    assert '"kind": "live"' in printed
    assert "evals/baseline.json" in printed
    # The recordings and the printed baseline agree, so the gate passes on them.
    block = printed[printed.index("{") : printed.rindex("}") + 1]
    (evals_copy / "baseline.json").write_text(block, encoding="utf-8")
    assert cli.main(["check"]) == 0


def test_failed_live_run_records_nothing_and_offers_no_baseline(
    fake_key: str, evals_copy: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "run.json"

    code = cli.main(
        ["live", "--max-cost-usd", "1", "--out", str(out), "--record", "--yes"],
        live_transport=Repeating(interactions("server_error")),
    )

    assert code == 1
    assert list((evals_copy / "recordings").glob("*.json")) == []
    assert '"kind": "live"' not in capsys.readouterr().out
    assert out.exists()


@pytest.mark.parametrize("kind", ["oracle", "null"])
def test_run_is_byte_stable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str) -> None:
    monkeypatch.delenv("EVALS_DIR", raising=False)
    monkeypatch.setattr(cli, "utc_now", lambda: STARTED)
    first, second = tmp_path / "first.json", tmp_path / "second.json"

    for out in (first, second):
        assert cli.main(["run", "--kind", kind, "--out", str(out)]) == 0

    assert first.read_bytes() == second.read_bytes()
    text = first.read_text(encoding="utf-8")
    report = EvalRun.model_validate_json(text)
    assert report.kind == kind
    assert report.dataset_size == 43
    assert report.started_at == STARTED
    assert str(REPOSITORY) not in text


def test_replay_run_without_recordings_fails(
    evals_copy: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["run", "--kind", "replay", "--out", str(tmp_path / "r.json")]) == 2
    assert "recordings" in capsys.readouterr().err
