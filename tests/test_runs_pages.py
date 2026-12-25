"""Each page that has a run log links to it."""

import re

import pytest
from fastapi.testclient import TestClient


@pytest.mark.parametrize(
    ("path", "skills"),
    [
        ("/triage", ["ai-triage-agent"]),
        ("/extract", ["document-extraction-ocr"]),
        ("/mcp-demo", ["mcp-server"]),
        ("/evals", ["prompt-injection-tests", "llm-evaluation-suite"]),
    ],
)
def test_the_page_links_to_its_runs(client: TestClient, path: str, skills: list[str]) -> None:
    body = client.get(path).text

    found = re.findall(r'<a class="tap" href="/demo/runs\?skill=([a-z-]+)">([^<]+)</a>', body)

    assert found == [(skill, "Last runs (JSON)") for skill in skills]
