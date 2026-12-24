import json
from datetime import date

import pytest
from pydantic import ValidationError

from ai_desk.documents.checks import run_checks
from ai_desk.documents.files import inspect_file
from ai_desk.documents.samples import (
    SAMPLES_PATH,
    StoredExtraction,
    load_document_samples,
)
from ai_desk.triage.pricing import cost_usd

SAMPLES = load_document_samples()
MAX_SAMPLE_BYTES = 300 * 1024


def test_the_four_samples() -> None:
    assert [(s.media_type, s.pages) for s in SAMPLES.values()] == [
        ("image/png", 1),
        ("image/jpeg", 1),
        ("application/pdf", 2),
        ("image/png", 1),
    ]
    listed = {sample.file for sample in SAMPLES.values()}
    assert {path.name for path in SAMPLES_PATH.parent.iterdir()} == listed | {"samples.json"}


@pytest.mark.parametrize("sample", SAMPLES.values(), ids=SAMPLES.keys())
def test_every_sample_passes_the_upload_validator(sample) -> None:
    data = sample.path.read_bytes()

    document = inspect_file(data)

    assert (document.media_type, document.pages) == (sample.media_type, sample.pages)
    assert len(data) < MAX_SAMPLE_BYTES
    if document.width is not None:
        assert 300 <= document.width <= 2000
        assert document.height is not None and 600 <= document.height <= 2000


@pytest.mark.parametrize("sample", SAMPLES.values(), ids=SAMPLES.keys())
def test_stored_runs_are_recorded_ones_that_add_up(sample) -> None:
    stored = sample.stored_run
    failed = [
        check.name
        for check in run_checks(stored.result, today=date(2026, 12, 24))
        if check.passed is False
    ]

    assert stored.source == "live"
    assert stored.model is not None and stored.usage is not None
    assert stored.cost_usd == cost_usd(stored.model, stored.usage)
    assert failed == (["total_adds_up"] if sample.id == "invoice-wrong-total" else [])


def test_an_example_may_not_carry_measurements() -> None:
    recorded = json.loads(SAMPLES_PATH.read_text())[0]["stored_run"]
    measured = ("model", "usage", "cost_usd", "latency_ms", "recorded_on")
    stored = recorded | dict.fromkeys(measured) | {"source": "example"}
    assert StoredExtraction.model_validate(stored).source == "example"

    with pytest.raises(ValidationError):
        StoredExtraction.model_validate(stored | {"latency_ms": 900})
    with pytest.raises(ValidationError):
        StoredExtraction.model_validate(stored | {"source": "live"})


def test_fictional_contact_details_only() -> None:
    text = SAMPLES_PATH.read_text()

    assert "@" not in text.replace("@example.com", "")
