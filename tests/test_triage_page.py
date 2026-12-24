import re

import pytest
from fastapi.testclient import TestClient

from ai_desk.triage.samples import load_samples


def test_triage_page(client: TestClient) -> None:
    response = client.get("/triage")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    body = response.text
    assert "Fictional company, demo data" in body
    assert '<meta name="robots" content="noindex,nofollow">' in body
    assert "<noscript>" in body
    assert 'href="/"' in body
    samples = load_samples()
    assert len(samples) == 8
    for sample in samples.values():
        assert sample.label in body


def test_every_form_control_has_a_label(client: TestClient) -> None:
    body = client.get("/triage").text

    controls = re.findall(r'<(?:input|select|textarea)\b[^>]*?\bid="([^"]+)"', body)
    assert len(controls) == len(re.findall(r"<(?:input|select|textarea)\b", body))
    assert len(controls) == len(set(controls))
    assert sorted(re.findall(r'<label\b[^>]*?\bfor="([^"]+)"', body)) == sorted(controls)


def test_page_has_nothing_the_content_security_policy_blocks(client: TestClient) -> None:
    body = client.get("/triage").text

    assert re.findall(r"<script\b[^>]*>.*?</script>", body, re.DOTALL) == [
        '<script src="/static/triage.js" defer></script>'
    ]
    assert "<style" not in body
    assert re.search(r"<[^>]*\sstyle\s*=", body) is None
    assert re.search(r"<[^>]*\son[a-z]+\s*=", body) is None


def test_script_served_as_javascript(client: TestClient) -> None:
    response = client.get("/static/triage.js")

    assert response.status_code == 200
    assert "javascript" in response.headers["content-type"]


def test_landing_page_links_to_triage(client: TestClient) -> None:
    assert 'href="/triage"' in client.get("/").text


@pytest.mark.parametrize(
    "sentence",
    [
        "The run log cannot be reached, so live runs are paused.",
        "The live run failed, so this is the stored run for this sample.",
        "No figures: this example was not run.",
        "Something went wrong. Please try again.",
    ],
)
def test_script_has_the_wording(client: TestClient, sentence: str) -> None:
    script = client.get("/static/triage.js").text

    assert sentence in script
    assert "innerHTML" not in script
