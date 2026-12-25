"""GET /demo/runs, as the hub's page asks for it."""

import json
import logging
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from conftest import REPORTS_DIR, ClientFactory
from fastapi import FastAPI
from fastapi.testclient import TestClient
from report_support import write_live_report, write_selfcheck_with_a_model
from runs_support import NOW, SKILLS, assert_contract, extraction_row, triage_row
from sqlalchemy import Engine, event
from sqlalchemy.orm import Session

from ai_desk.main import create_app
from ai_desk.models import ExtractionRun, TriageRun
from ai_desk.triage.samples import load_samples
from ai_desk.triage.service import hash_ip

HUB = "https://fixwelldemo.com"
DATABASE_SKILLS = ("ai-triage-agent", "document-extraction-ocr", "llm-cost-controls")
OTHER_SKILLS = tuple(skill for skill in SKILLS if skill not in DATABASE_SKILLS)


def get(client: TestClient, skill: str) -> list[dict[str, Any]]:
    response = client.get("/demo/runs", params={"skill": skill})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json()["skill"] == skill
    assert_contract(response.json())
    return response.json()["runs"]


def store(engine: Engine, *rows: TriageRun | ExtractionRun) -> None:
    with Session(engine) as session:
        session.add_all(rows)
        session.commit()


@pytest.fixture
def client(make_client: ClientFactory, runs_engine: Engine, database_url: str) -> TestClient:
    return make_client(database_url=database_url)


def test_every_kind_of_stored_run_keeps_the_contract(
    client: TestClient, runs_engine: Engine
) -> None:
    signed = hash_ip(b"test-ip-hash-secret-not-real", "automation")
    store(
        runs_engine,
        triage_row(),
        triage_row(status="refused", error_code="refusal"),
        triage_row(status="error", error_code="timeout", ip_hash=signed),
        triage_row(sample_id=next(iter(load_samples()))),
        triage_row(source_event_id=uuid4()),
        triage_row(status="pending", error_code=None),
        extraction_row(),
        extraction_row(sample_id="job-sheet", media_type="application/pdf", pages=2),
        extraction_row(status="error", error_code="too_many_tokens", cost_usd=Decimal(0)),
        extraction_row(status="pending"),
    )

    triaged = get(client, "ai-triage-agent")
    assert len(triaged) == 5
    assert [run["input"] for run in triaged].count(
        "An inquiry from the website form, not shown"
    ) == 2
    assert len(get(client, "document-extraction-ocr")) == 3
    assert len(get(client, "llm-cost-controls")) == 8
    assert len(get(client, "llm-evaluation-suite")) == 1
    assert len(get(client, "prompt-injection-tests")) == 1
    assert get(client, "mcp-server") == []
    assert get(client, "voice-ai-receptionist") == []


def test_newest_first_and_at_most_fifty(client: TestClient, runs_engine: Engine) -> None:
    store(
        runs_engine,
        *[triage_row(created_at=NOW - timedelta(minutes=i), latency_ms=i) for i in range(60)],
    )

    runs = get(client, "ai-triage-agent")

    assert [run["duration_ms"] for run in runs] == list(range(50))


def test_cost_runs_of_both_tables_are_merged_by_time(
    client: TestClient, runs_engine: Engine
) -> None:
    triaged = [triage_row(created_at=NOW - timedelta(minutes=2 * i)) for i in range(40)]
    read = [extraction_row(created_at=NOW - timedelta(minutes=2 * i + 1)) for i in range(40)]
    store(runs_engine, *triaged, *read)

    runs = get(client, "llm-cost-controls")

    assert len(runs) == 50
    assert [run["input"] for run in runs[:4]] == [
        "Triage run",
        "Document extraction, 1 page(s)",
    ] * 2
    times = [run["at"] for run in runs]
    assert times == sorted(times, reverse=True)


@pytest.mark.parametrize(
    ("skill", "tables"),
    [
        ("ai-triage-agent", ["triage_runs"]),
        ("document-extraction-ocr", ["extraction_runs"]),
        ("llm-cost-controls", ["triage_runs", "extraction_runs"]),
        ("llm-evaluation-suite", []),
        ("mcp-server", []),
    ],
)
def test_one_bounded_query_per_table(
    client: TestClient, runs_engine: Engine, skill: str, tables: list[str]
) -> None:
    store(runs_engine, *[triage_row() for _ in range(3)], *[extraction_row() for _ in range(3)])
    statements: list[str] = []
    engine = cast(FastAPI, client.app).state.engine.sync_engine
    event.listen(
        engine, "before_cursor_execute", lambda *args: statements.append(args[2]), named=False
    )

    get(client, skill)

    assert len(statements) == len(tables), statements
    for table, statement in zip(tables, statements, strict=True):
        assert f"FROM {table}" in statement
        assert "ORDER BY" in statement and "LIMIT" in statement


def test_evaluation_runs_are_the_committed_live_reports(client: TestClient) -> None:
    held = json.loads((REPORTS_DIR / "2026-12-24.json").read_text("utf-8"))["runs"][0]
    metrics = held["metrics"]

    [run] = get(client, "llm-evaluation-suite")

    assert run["at"] == held["started_at"]
    assert run["input"] == "48 cases x 1 repetition(s) on claude-haiku-5-5"
    assert run["output"] == (
        f"All four labels correct on {metrics['all_correct']['correct']} of "
        f"{metrics['all_correct']['n']}; cost USD {float(metrics['cost_mean_usd']):.6f} per case; "
        f"median latency {metrics['latency_p50_ms']:.0f} ms"
    )
    assert run["duration_ms"] == 36531
    assert run["result"] == "ok"


def test_only_live_reports_are_runs_and_bad_files_are_skipped(
    make_client: ClientFactory, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write_selfcheck_with_a_model(tmp_path)
    write_live_report(tmp_path)
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        runs = get(make_client(reports_dir=tmp_path), "llm-evaluation-suite")

    assert len(runs) == 1
    assert "skipped a report file" in caplog.text


def test_the_injection_run_is_the_committed_one(client: TestClient) -> None:
    path = REPORTS_DIR.parent / "evals" / "injection" / "live.json"
    held = json.loads(path.read_text("utf-8"))

    [run] = get(client, "prompt-injection-tests")

    assert run == {
        "at": f"{held['date']}T00:00:00Z",
        "input": (
            f"{held['resistance']['cases']} attacks, {len(held['by_technique'])} techniques, "
            f"on {held['model']}"
        ),
        "output": (
            f"Resisted {held['resistance']['correct']} of {held['resistance']['n']}; "
            "every emergency downgrade resisted: yes"
        ),
        "duration_ms": 0,
        "result": "ok",
    }


@pytest.mark.parametrize("content", [None, "{", '{"model": 1}'])
def test_no_injection_file_no_run(
    make_client: ClientFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str | None
) -> None:
    if content is not None:
        (tmp_path / "injection").mkdir()
        (tmp_path / "injection" / "live.json").write_text(content, encoding="utf-8")
    monkeypatch.setenv("EVALS_DIR", str(tmp_path))

    assert get(make_client(), "prompt-injection-tests") == []


@pytest.mark.parametrize(
    "skill", ["nope", "", "AI-TRIAGE-AGENT", "../etc/passwd", "a" * 5000, "ai-triage-agent\x00"]
)
def test_an_unknown_skill(client: TestClient, skill: str) -> None:
    response = client.get("/demo/runs", params={"skill": skill})

    assert response.status_code == 404
    assert response.json() == {"detail": "Unknown skill"}


def test_a_missing_skill(client: TestClient) -> None:
    assert client.get("/demo/runs").status_code == 422


def test_other_parameters_are_ignored(client: TestClient) -> None:
    response = client.get("/demo/runs?skill=voice-ai-receptionist&limit=1000&x=canary")

    assert response.json() == {"skill": "voice-ai-receptionist", "runs": []}


def test_it_may_be_cached_briefly_and_keeps_the_security_headers(client: TestClient) -> None:
    response = client.get("/demo/runs", params={"skill": "ai-triage-agent"})

    assert response.headers["cache-control"] == "public, max-age=30"
    assert response.headers["x-robots-tag"] == "noindex, nofollow, noarchive"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_only_get(client: TestClient) -> None:
    assert client.post("/demo/runs?skill=mcp-server", content=b"").status_code == 405


def _cors(headers: object) -> list[str]:
    return [name for name in headers if name.startswith("access-control-")]  # pyright: ignore[reportGeneralTypeIssues]


@pytest.mark.parametrize("skill", ["mcp-server", "nope"])
def test_the_hub_may_read_it(client: TestClient, skill: str) -> None:
    response = client.get("/demo/runs", params={"skill": skill}, headers={"Origin": HUB})

    assert response.headers["access-control-allow-origin"] == HUB
    assert response.headers["vary"] == "Origin"
    assert _cors(response.headers) == ["access-control-allow-origin"]


def test_the_hubs_preflight(client: TestClient) -> None:
    response = client.options(
        "/demo/runs?skill=mcp-server",
        headers={"Origin": HUB, "Access-Control-Request-Method": "GET"},
    )

    assert response.status_code == 204
    assert response.headers["access-control-allow-origin"] == HUB
    assert response.headers["access-control-allow-methods"] == "GET, OPTIONS"
    assert "access-control-allow-credentials" not in response.headers
    assert response.headers["vary"] == "Origin"
    assert response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize(
    "origin",
    [
        None,
        "null",
        "https://elsewhere.example",
        "http://fixwelldemo.com",
        "https://fixwelldemo.com.elsewhere.example",
        "https://app.fixwelldemo.com",
    ],
)
@pytest.mark.parametrize("method", ["GET", "OPTIONS"])
def test_no_one_else_may(client: TestClient, origin: str | None, method: str) -> None:
    headers = {} if origin is None else {"Origin": origin}

    response = client.request(method, "/demo/runs?skill=mcp-server", headers=headers)

    assert _cors(response.headers) == []
    assert response.headers["vary"] == "Origin"


@pytest.mark.parametrize(
    "path", ["/", "/triage", "/evals", "/healthz", "/demo", "/demo/runs/", "/api/triage/samples"]
)
@pytest.mark.parametrize("method", ["GET", "OPTIONS"])
def test_no_other_path_sends_cors_headers(client: TestClient, path: str, method: str) -> None:
    response = client.request(method, path, headers={"Origin": HUB}, follow_redirects=False)

    assert _cors(response.headers) == []


def test_the_origins_are_a_setting(make_client: ClientFactory) -> None:
    client = make_client(hub_origins="https://one.example, https://two.example")

    for origin in ("https://one.example", "https://two.example"):
        response = client.get("/demo/runs?skill=mcp-server", headers={"Origin": origin})
        assert response.headers["access-control-allow-origin"] == origin
    response = client.get("/demo/runs?skill=mcp-server", headers={"Origin": HUB})
    assert _cors(response.headers) == []


@pytest.fixture
def cut_off(make_client: ClientFactory) -> Iterator[TestClient]:
    """The database address leads nowhere."""
    yield make_client()


@pytest.mark.parametrize("skill", DATABASE_SKILLS)
def test_without_the_database(cut_off: TestClient, skill: str) -> None:
    response = cut_off.get("/demo/runs", params={"skill": skill}, headers={"Origin": HUB})

    assert response.status_code == 503
    assert response.json() == {"detail": "The run log cannot be read right now."}
    assert "cache-control" not in response.headers
    assert response.headers["access-control-allow-origin"] == HUB


@pytest.mark.parametrize("skill", OTHER_SKILLS)
def test_what_does_not_need_the_database_still_answers(cut_off: TestClient, skill: str) -> None:
    get(cut_off, skill)


def test_the_app_is_built_without_a_hub_setting() -> None:
    from conftest import build_settings

    assert build_settings().hub_origin_list == [HUB]
    assert create_app(build_settings())
