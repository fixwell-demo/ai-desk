import re

from fastapi.testclient import TestClient

FEATURES = [
    "LLM evaluation suite: accuracy, cost per task, regression gate",
    "Triage agent with tools and a human approval step",
    "MCP server with a read-only, least-privilege database role",
    "Prompt-injection test set and its results",
    "Photos and PDFs extracted into validated JSON",
    "Voice receptionist in the browser with barge-in",
    "Per-visitor and daily spend caps with replay fallback",
]


def test_landing_page(client: TestClient) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    body = response.text
    assert "Fictional company, demo data" in body
    assert '<meta name="robots" content="noindex,nofollow">' in body
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in body
    assert "<script" not in body
    assert "<style" not in body
    assert "style=" not in body
    for feature in FEATURES:
        assert feature in body


def test_static_css_served(client: TestClient) -> None:
    response = client.get("/static/app.css")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/css")


def test_document_extraction_is_marked_as_live(client: TestClient) -> None:
    body = client.get("/").text

    assert re.search(
        r'Photos and PDFs extracted into validated JSON</span> <span class="status">live runs on, '
        "within the daily budget<",
        body,
    )
