import json
import logging
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError
from report_support import LIVE_DATE, live_report, live_run, write_live_report

from ai_desk.evals import cli
from ai_desk.evals.publish import (
    SELFCHECK_NOTE,
    Report,
    load_reports,
    percent,
    render_markdown,
    write_report,
)

DATE = "2026-12-24"


@pytest.fixture(autouse=True)
def repository_evals(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVALS_DIR", raising=False)


def _selfcheck(out: Path) -> tuple[Path, Path]:
    assert cli.main(["report", "--kind", "selfcheck", "--date", DATE, "--out", str(out)]) == 0
    return out / f"{DATE}-selfcheck.json", out / f"{DATE}-selfcheck.md"


def test_selfcheck_report_holds_the_three_synthetic_runs(tmp_path: Path) -> None:
    json_path, markdown_path = _selfcheck(tmp_path)

    report = Report.model_validate_json(json_path.read_text(encoding="utf-8"))

    assert (report.date, report.kind) == (date(2026, 12, 24), "selfcheck")
    assert [run.kind for run in report.runs] == ["oracle", "null", "wrong"]
    assert report.dataset.size == 48
    assert report.dataset.digest == report.runs[0].dataset_digest
    assert report.note == SELFCHECK_NOTE
    for run in report.runs:
        assert run.started_at == run.finished_at
        assert run.started_at.isoformat() == "2026-12-24T00:00:00+00:00"
    assert markdown_path.exists()


def test_selfcheck_report_is_byte_stable(tmp_path: Path) -> None:
    first = _selfcheck(tmp_path / "first")
    second = _selfcheck(tmp_path / "second")

    for a, b in zip(first, second, strict=True):
        assert a.read_bytes() == b.read_bytes()


def test_selfcheck_markdown_matches_the_json(tmp_path: Path) -> None:
    json_path, markdown_path = _selfcheck(tmp_path)
    report = Report.model_validate_json(json_path.read_text(encoding="utf-8"))

    text = markdown_path.read_text(encoding="utf-8")

    assert text.splitlines()[0] == (
        "Pipeline self-check: no model was called. Three synthetic answerers were sent through "
        "the full pipeline: the reference answers, a majority-class one and a deliberately "
        "wrong one."
    )
    assert f"48 cases, digest `{report.dataset.digest}`" in text
    assert "## Reference answers (oracle)" in text
    assert "## Majority-class answerer (null baseline)" in text
    assert "## Deliberately wrong answerer" in text
    assert "| All four labels | 100% | 48/48 | 48 |" in text
    assert re.search(r"\| All four labels \|.*\| n/a \|", text)
    assert "no single constant answer is a sensible baseline" in text.lower()
    assert "no answer" in text
    assert "95% interval over cases" in text
    null = report.runs[1].metrics
    got = null.accuracy["category"]
    assert got.low is not None and got.high is not None and got.value is not None
    assert (
        f"| Category | {percent(got.value)} | {got.correct}/{got.n} | {got.cases} | "
        f"{percent(got.low)} to {percent(got.high)} | "
        f"{percent(null.majority_baseline['category'])} |"
    ) in text
    assert "| Scored | 48 |" in text
    assert "Latency" not in text
    assert "Cost per case" not in text


def test_report_command_needs_a_real_date(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        cli.main(["report", "--kind", "selfcheck", "--date", "tomorrow", "--out", str(tmp_path)])


def test_live_report_has_cost_and_latency(tmp_path: Path) -> None:
    path = write_live_report(tmp_path)
    report = Report.model_validate_json(path.read_text(encoding="utf-8"))
    metrics = report.runs[0].metrics

    text = path.with_suffix(".md").read_text(encoding="utf-8")

    assert text.splitlines()[0] == (
        f"Live run of {LIVE_DATE}: claude-haiku-5-5, 48 cases x 1 repetition. "
        "Incomplete run: 1 case runs ended in an error."
    )
    assert f"- Cost per case: USD {metrics.cost_mean_usd:.6f}" in text
    assert "- Tokens per case: 2000 input, 300 output, 1500 cache read, 0 cache write" in text
    assert metrics.latency_p50_ms is not None and metrics.latency_p95_ms is not None
    assert (
        f"- Latency: p50 {metrics.latency_p50_ms:.0f} ms, p95 {metrics.latency_p95_ms:.0f} ms"
    ) in text
    assert f"- Total cost: USD {metrics.cost_total_usd:.6f}\n" in text
    assert "ended as errors" not in text
    assert "| Refused | 1 |" in text
    assert "| Invalid output | 1 |" in text
    assert "| Infrastructure errors | 1 |" in text


def test_money_spent_on_errors_is_published() -> None:
    run = live_run()
    spent = run.metrics.model_copy(update={"cost_errors_usd": Decimal("0.002624")})
    report = live_report().model_copy(update={"runs": [run.model_copy(update={"metrics": spent})]})

    assert "(USD 0.002624 of it on attempts that ended as errors)" in render_markdown(report)


def test_a_run_with_no_rows_still_renders() -> None:
    run = live_run()
    empty = run.model_copy(
        update={"rows": [], "metrics": run.metrics.model_copy(update={"cost_mean_usd": None})}
    )
    report = live_report().model_copy(update={"runs": [empty]})

    assert "Cost per case" not in render_markdown(report)


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "selfcheck"},
        {"runs": []},
        {"dataset": {"size": 1, "digest": "other"}},
    ],
    ids=["live-run-as-selfcheck", "no-runs", "other-dataset"],
)
def test_a_report_must_be_consistent(change: dict[str, object]) -> None:
    data = live_report().model_dump(mode="json") | change

    with pytest.raises(ValidationError):
        Report.model_validate(data)


def test_markdown_never_shares_the_json_path(tmp_path: Path) -> None:
    path = tmp_path / "run.md"

    markdown = write_report(live_report(), path)

    assert markdown != path
    Report.model_validate_json(path.read_text(encoding="utf-8"))


def test_reports_are_loaded_newest_first_and_bad_files_skipped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _selfcheck(tmp_path)
    write_live_report(tmp_path)
    (tmp_path / "broken.json").write_text('{"secret-looking": ', encoding="utf-8")
    (tmp_path / "other.json").write_text(json.dumps({"date": DATE}), encoding="utf-8")
    (tmp_path / "binary.json").write_bytes(b"\xff\xfe")
    (tmp_path / "folder.json").mkdir()

    with caplog.at_level(logging.WARNING):
        reports = load_reports(tmp_path)

    assert [item.name for item in reports] == [LIVE_DATE, f"{DATE}-selfcheck"]
    assert len(caplog.records) == 4
    assert "secret-looking" not in caplog.text


def test_missing_reports_directory_is_empty(tmp_path: Path) -> None:
    assert load_reports(tmp_path / "nowhere") == []
