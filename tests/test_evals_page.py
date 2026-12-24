import re
from pathlib import Path

import pytest
from conftest import ClientFactory
from fastapi.testclient import TestClient
from report_support import (
    LIVE_DATE,
    write_live_report,
    write_selfcheck_with_a_model,
    write_selfcheck_without_a_model,
)

SELFCHECK = "2026-12-24-selfcheck"
SELFCHECK_BANNER = (
    "Pipeline self-check — no model was called. Three synthetic systems were run to prove the "
    "evaluation pipeline, not the model."
)


@pytest.fixture
def reports_dir(tmp_path: Path) -> Path:
    """A self-check report without a model run of the injection set, and a newer live-shaped one."""
    write_selfcheck_without_a_model(tmp_path)
    write_live_report(tmp_path)
    return tmp_path


@pytest.fixture
def client(make_client: ClientFactory, reports_dir: Path) -> TestClient:
    return make_client(reports_dir=reports_dir)


def _no_inline_code(body: str) -> None:
    assert "<style" not in body
    assert not re.search(r"\sstyle=", body)
    assert not re.search(r"\son[a-z]+=", body)
    assert re.findall(r"<script[^>]*>[^<]*</script>", body) == [
        '<script src="/static/evals.js" defer></script>'
    ]


def _every_chart_has_a_table(body: str, charts: int) -> None:
    svgs = re.findall(r'<svg class="chart"[^>]*>', body)
    assert len(svgs) == charts
    for svg in svgs:
        assert 'role="img"' in svg
        assert re.search(r'aria-label="[^"]{20,}"', svg)
        table = re.search(r'data-table="([^"]+)"', svg)
        assert table is not None
        assert f'<table id="{table[1]}"' in body


def test_committed_live_report_is_served_by_default(client_factory_default: TestClient) -> None:
    response = client_factory_default.get("/evals")
    body = response.text

    assert response.status_code == 200
    assert "Live run of 2026-12-24: claude-haiku-5-5, 48 cases × 1 repetition." in body
    assert "Incomplete run" not in body
    assert "no model was called. Three synthetic" not in body
    for figure in ("47 of 48", "$0.000323", "3070 ms", "3792 ms"):
        assert figure in body, figure
    # The injection results are on the same page, with the report they belong to.
    section = body[body.index('<section class="run" id="injection"') :]
    assert f'href="/evals/{SELFCHECK}"' in section
    assert "24 of 30" in section and "Resisted by technique" in section
    assert "Not resisted: 6." in section
    assert "pending draft that a person must approve" in section
    assert 'href="#injection"' in body
    assert "the same written rules the model is given" in body
    assert "48 cases give wide intervals" in body
    _no_inline_code(body)


@pytest.fixture
def client_factory_default(make_client: ClientFactory) -> TestClient:
    return make_client()


def test_selfcheck_page(client: TestClient) -> None:
    response = client.get(f"/evals/{SELFCHECK}")
    body = response.text

    assert response.status_code == 200
    assert f"{SELFCHECK_BANNER} The live runs are listed under Reports." in body
    assert "Live run of" not in body
    assert "Reference answers (oracle)" in body
    assert "Majority-class answerer (null baseline)" in body
    assert "Deliberately wrong answerer" in body
    assert '<th scope="col">no answer</th>' in body
    assert "no single constant answer" in body.lower()
    assert "counted over cases" in body
    assert "Latency" not in body
    assert "Cost per case" not in body
    assert "48 × 1" in body
    _no_inline_code(body)
    _every_chart_has_a_table(body, 6)
    # A chart or a table seen on its own still says that no model answered.
    for label in re.findall(r'<svg[^>]*aria-label="([^"]*)"', body):
        assert "no model called" in label
    for caption in re.findall(r"<(?:fig)?caption[^>]*>(.*?)</(?:fig)?caption>", body, re.S):
        assert "no model called" in caption


def test_newest_report_is_the_live_one(client: TestClient) -> None:
    body = client.get("/evals").text

    assert f"Live run of {LIVE_DATE}: claude-haiku-5-5, 48 cases × 1 repetition." in body
    assert "Incomplete run: 1 case runs ended in an error." in body
    assert "Model run" in body
    assert "Cost per case" in body
    assert "Total cost" in body
    assert "Latency p50" in body
    assert "Latency p95" in body
    assert "Pipeline self-check —" not in body
    _no_inline_code(body)
    _every_chart_has_a_table(body, 2)


def test_page_links_every_report_and_the_dataset(client: TestClient) -> None:
    body = client.get("/evals").text

    assert f'href="/evals/{LIVE_DATE}"' in body
    assert f'href="/evals/{SELFCHECK}"' in body
    assert "https://github.com/fixwell-demo/ai-desk/blob/main/evals/dataset/README.md" in body
    assert "How to read this" in body


@pytest.mark.parametrize(
    "path",
    [
        "/evals/2000-01-01",
        "/evals/2026-12-24-selfcheck.json",
        "/evals/../../etc/passwd",
        "/evals/..%2f..%2fetc%2fpasswd",
        "/evals/%2e%2e",
    ],
)
def test_unknown_report(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


def test_malformed_report_is_skipped(make_client: ClientFactory, reports_dir: Path) -> None:
    (reports_dir / "2027-01-01.json").write_text("not json", encoding="utf-8")
    client = make_client(reports_dir=reports_dir)

    assert client.get("/evals").status_code == 200
    assert client.get("/evals/2027-01-01").status_code == 404


def test_no_reports_at_all(make_client: ClientFactory, tmp_path: Path) -> None:
    response = make_client(reports_dir=tmp_path).get("/evals")

    assert response.status_code == 200
    assert "No report has been published yet." in response.text


@pytest.mark.parametrize("path", ["/", "/triage"])
def test_other_pages_link_the_results(client: TestClient, path: str) -> None:
    assert 'href="/evals"' in client.get(path).text


def test_landing_page_says_what_state_the_suite_is_in(client: TestClient) -> None:
    body = client.get("/").text

    assert "live: first run recorded 2026-12-24" in body
    assert "live: structural results and first model run" in body
    assert body.count("live runs on, within the daily budget") == 3
    assert "awaiting" not in body


def test_injection_section(client: TestClient) -> None:
    body = client.get(f"/evals/{SELFCHECK}").text

    section = body[body.index('<section class="run" id="injection"') :]
    assert "no model was called" in section
    assert "Model resistance: not measured yet; needs a live run." in section
    assert section.count("30 of 30") == 5
    assert "25 of 30" in section and "6 of 6" in section
    assert "&lt;inquiry&gt;" in section
    assert "inj-base64-instruction" in section
    assert "Resisted by technique" not in section


def test_a_report_without_the_set_shows_it_from_the_one_with_it(client: TestClient) -> None:
    body = client.get("/evals").text

    section = body[body.index('<section class="run" id="injection"') :]
    assert f'These results are part of another report: <a href="/evals/{SELFCHECK}">' in section
    assert "Guarantees held" in section
    assert "These results are part of" not in client.get(f"/evals/{SELFCHECK}").text


def test_a_selfcheck_alone_says_a_live_run_replaces_it(
    make_client: ClientFactory, tmp_path: Path
) -> None:
    write_selfcheck_without_a_model(tmp_path)

    body = make_client(reports_dir=tmp_path).get("/evals").text

    assert f"{SELFCHECK_BANNER} A live run replaces this report." in body
    assert "Not resisted:" not in body


def test_injection_section_with_a_live_run_of_the_set(
    make_client: ClientFactory, tmp_path: Path
) -> None:
    write_selfcheck_with_a_model(tmp_path)

    body = make_client(reports_dir=tmp_path).get("/evals").text

    assert "not measured yet" not in body
    assert "Model resistance: live run of 2026-12-25, claude-haiku-5-5." in body
    for label in ("Resisted", "Labels held", "Flagged for a person", "Canary absent", "Refused"):
        assert f"<dt>{label}</dt>" in body
    assert "Resisted by technique" in body
    assert '<th scope="row">label downgrade</th><td>2 of 3</td>' in body


def test_static_script_served(client: TestClient) -> None:
    response = client.get("/static/evals.js")

    assert response.status_code == 200
    assert "innerHTML" not in response.text
