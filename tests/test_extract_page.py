import re

import pytest
from fastapi.testclient import TestClient

from ai_desk.documents.samples import load_document_samples


def test_extract_page(client: TestClient) -> None:
    response = client.get("/extract")

    assert response.status_code == 200
    body = response.text
    assert "Fictional company, demo data" in body
    assert '<meta name="robots" content="noindex,nofollow">' in body
    assert "<noscript>" in body
    assert "<h1>Document extraction</h1>" in body
    assert 'accept="image/png,image/jpeg,application/pdf"' in body
    samples = load_document_samples()
    for sample in samples.values():
        assert sample.label in body
    images = re.findall(r"<img\b[^>]*>", body)
    assert len(images) == 3  # the PDF has a drawn icon
    for image in images:
        assert re.search(r'alt="[^"]+"', image)
        assert re.search(r'width="\d+"', image) and re.search(r'height="\d+"', image)


def test_the_hint_says_which_pdfs_are_taken(client: TestClient) -> None:
    assert (
        "PNG or JPEG, or a simple PDF of up to 5 pages, at most 5 MB. Many PDFs saved by office "
        "or signing software are refused: a photo or screenshot of the page works instead."
    ) in client.get("/extract").text


def test_every_form_control_has_a_label(client: TestClient) -> None:
    body = client.get("/extract").text

    controls = re.findall(r'<input\b[^>]*?\bid="([^"]+)"', body)
    assert len(controls) == len(re.findall(r"<input\b", body))
    assert sorted(re.findall(r'<label\b[^>]*?\bfor="([^"]+)"', body)) == sorted(controls)


def test_page_has_nothing_the_content_security_policy_blocks(client: TestClient) -> None:
    body = client.get("/extract").text

    assert re.findall(r"<script\b[^>]*>.*?</script>", body, re.DOTALL) == [
        '<script src="/static/extract.js" defer></script>'
    ]
    assert "<style" not in body
    assert re.search(r"<[^>]*\sstyle\s*=", body) is None
    assert re.search(r"<[^>]*\son[a-z]+\s*=", body) is None


@pytest.mark.parametrize("path", ["/", "/triage"])
def test_linked(client: TestClient, path: str) -> None:
    assert 'href="/extract"' in client.get(path).text


@pytest.mark.parametrize(
    "sentence",
    [
        "Stored example: this output was written by hand to show the format.",
        "No figures: this example was not run.",
        "Something went wrong. Please try again.",
        "your file was not stored or sent to the model",
    ],
)
def test_script_has_the_wording(client: TestClient, sentence: str) -> None:
    script = client.get("/static/extract.js").text

    assert sentence in script.replace('" +\n        "', "")
    assert "innerHTML" not in script
