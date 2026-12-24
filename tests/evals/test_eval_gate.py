"""Baselines, recordings, the regression gate and the command line."""

import json
import shutil
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import pytest
from eval_support import MODEL, STARTED, AnsweringTransport, answer, case, interactions, run

from ai_desk.evals import cli, grader
from ai_desk.evals.baselines import (
    null_client_for,
    oracle_client_for,
    wrong_client_for,
    wrong_labels,
)
from ai_desk.evals.dataset import EvalCase, load_dataset
from ai_desk.evals.gate import Baseline, baseline_from, check, load_baseline
from ai_desk.evals.grader import CaseGrade
from ai_desk.evals.metrics import FIELDS, Metrics
from ai_desk.evals.publish import Report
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
    assert result.metrics.majority_baseline["all_correct"] is None
    assert len(transport_calls) == len(cases)


def test_the_wrong_answerer_scores_nothing(cases: list[EvalCase]) -> None:
    result = run(cases, wrong_client_for(MODEL), kind="wrong")

    assert result.complete is True
    for field in FIELDS:
        got = result.metrics.accuracy[field]
        assert (got.value, got.n) == (0.0, len(cases)), field
    assert result.metrics.all_correct.value == 0.0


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

    out = capsys.readouterr().out
    assert "Replay of the recordings" in out
    assert "No regression." in out


@pytest.fixture
def record(
    fake_key: str, evals_copy: Path, cases: list[EvalCase], tmp_path: Path
) -> Callable[..., None]:
    """Recordings made the only way the gate takes them: by a live run of the command line."""

    def make(wrong: int = 0) -> None:
        mistaken = {c.id for c in cases[:wrong]}

        def respond(asking: EvalCase, rep: int) -> httpx2.Response:
            if asking.id not in mistaken:
                return answer(asking)
            labels = wrong_labels(asking.expected)
            right = asking.expected.model_dump(exclude={"category", "suggested_action"})
            action = asking.expected.suggested_action[0]
            return answer(asking, labels.model_copy(update=right | {"suggested_action": action}))

        out = str(tmp_path / "recorded-run.json")
        args = ["live", "--max-cost-usd", "1", "--out", out, "--record", "--yes"]
        assert cli.main(args, live_transport=AnsweringTransport(cases, respond)) == 0

    return make


def recording_files(root: Path) -> list[Path]:
    return sorted((root / "recordings").glob("*.json"))


def rewrite(path: Path, **changes: Any) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(data | changes), encoding="utf-8")


def checked(capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    capsys.readouterr()
    code = cli.main(["check"])
    return code, capsys.readouterr().out


def test_check_passes_good_recordings(
    evals_copy: Path, record: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    record()
    write_live_baseline(evals_copy)

    code, out = checked(capsys)

    assert code == 0
    assert "No regression" in out


def test_check_fails_wrong_recordings_and_names_the_field(
    evals_copy: Path, record: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    record(wrong=3)
    write_live_baseline(evals_copy)

    code, out = checked(capsys)

    assert code == 1
    assert "REGRESSION category" in out
    assert "REGRESSION urgency" not in out


def test_recordings_without_a_baseline_fail(
    evals_copy: Path, record: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    record()

    code, out = checked(capsys)

    assert code == 1
    assert "a baseline must be committed with the recordings" in out
    assert "No regression" not in out


@pytest.mark.parametrize("baseline", ["none", "live"])
def test_check_fails_a_stale_recording(
    evals_copy: Path,
    cases: list[EvalCase],
    record: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
    baseline: str,
) -> None:
    record()
    if baseline == "live":
        write_live_baseline(evals_copy)
    path = evals_copy / "recordings" / f"{cases[0].id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["interactions"][0]["request_sha256"] = "0" * 64
    path.write_text(json.dumps(data), encoding="utf-8")

    code, out = checked(capsys)

    assert code == 1
    assert f"{cases[0].id}: stale_recording" in out
    assert "No regression" not in out


@pytest.mark.parametrize("damage", ["hand_written", "no_digest", "no_run_id"])
def test_check_takes_only_recordings_of_real_requests(
    evals_copy: Path,
    record: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
    damage: str,
) -> None:
    record()
    write_live_baseline(evals_copy)
    path = recording_files(evals_copy)[0]
    data = json.loads(path.read_text(encoding="utf-8"))
    if damage == "hand_written":
        data["recorded"] = False
    elif damage == "no_digest":
        del data["interactions"][0]["request_sha256"]
    else:
        del data["run_id"]
    path.write_text(json.dumps(data), encoding="utf-8")

    code, out = checked(capsys)

    assert code == 1
    assert path.name in out
    assert "No regression" not in out


def test_recordings_of_one_pass_share_a_run_id(
    evals_copy: Path, record: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    record()
    write_live_baseline(evals_copy)
    files = recording_files(evals_copy)
    first = {json.loads(p.read_text(encoding="utf-8"))["run_id"] for p in files}
    assert len(first) == 1

    record()
    assert {json.loads(p.read_text(encoding="utf-8"))["run_id"] for p in files} != first
    rewrite(files[0], run_id=first.pop())

    code, out = checked(capsys)

    assert code == 1
    assert "more than one recording run" in out


def test_a_recording_pass_leaves_no_older_file(
    evals_copy: Path, record: Callable[..., None]
) -> None:
    (evals_copy / "recordings").mkdir()
    (evals_copy / "recordings" / "renamed-since.json").write_text("{}", encoding="utf-8")

    record()

    assert "renamed-since.json" not in [path.name for path in recording_files(evals_copy)]


def test_an_incomplete_run_records_nothing(
    fake_key: str,
    evals_copy: Path,
    cases: list[EvalCase],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def respond(asking: EvalCase, rep: int) -> httpx2.Response:
        if asking.id == cases[0].id:
            return httpx2.Response(500, json={"type": "error"})
        return answer(asking)

    out = str(tmp_path / "run.json")
    code = cli.main(
        ["live", "--max-cost-usd", "1", "--out", out, "--record", "--yes"],
        live_transport=AnsweringTransport(cases, respond),
    )

    assert code == 1
    assert recording_files(evals_copy) == []
    assert "Nothing recorded" in capsys.readouterr().out


def test_the_printed_baseline_is_of_the_first_rep_only(
    fake_key: str,
    evals_copy: Path,
    cases: list[EvalCase],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def respond(asking: EvalCase, rep: int) -> httpx2.Response:
        return answer(asking, None if rep == 1 else wrong_labels(asking.expected))

    out = tmp_path / "run.json"
    code = cli.main(
        ["live", "--reps", "2", "--max-cost-usd", "1", "--out", str(out), "--yes"],
        live_transport=AnsweringTransport(cases, respond),
    )

    assert code == 0
    [live] = Report.model_validate_json(out.read_text(encoding="utf-8")).runs
    assert live.metrics.accuracy["category"].value == 0.5
    printed = capsys.readouterr().out
    block = json.loads(printed[printed.index("{") : printed.rindex("}") + 1])
    assert set(block["accuracy"].values()) == {1.0}
    assert block["all_correct"] == 1.0


def test_a_broken_grader_fails_the_self_check(
    evals_copy: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def lenient(expected: object, labels: object) -> CaseGrade:
        return CaseGrade(
            category=True,
            urgency=True,
            needs_human=True,
            suggested_action=True,
            all_correct=True,
        )

    monkeypatch.setattr(grader, "grade_labels", lenient)

    code, out = checked(capsys)

    assert code == 1
    assert "Self-check failed" in out
    assert "wrong category" in out
    assert "null category" in out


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
    # 48 cases x 2 reps x USD 0.010496.
    assert "USD 1.007616" in capsys.readouterr().out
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
    assert (report.kind, len(live.rows), live.complete) == ("live", 96, True)
    markdown = out.with_suffix(".md").read_text(encoding="utf-8")
    assert markdown.startswith("Live run of ")
    assert fake_key not in markdown
    recordings = sorted((evals_copy / "recordings").glob("*.json"))
    assert len(recordings) == 48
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


@pytest.mark.parametrize("kind", ["oracle", "null", "wrong"])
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
    assert report.dataset_size == 48
    assert report.started_at == STARTED
    assert str(REPOSITORY) not in text


def test_replay_run_without_recordings_fails(
    evals_copy: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["run", "--kind", "replay", "--out", str(tmp_path / "r.json")]) == 2
    assert "recordings" in capsys.readouterr().err
