import json
import re
from pathlib import Path
from typing import get_args

import pytest
from pydantic import ValidationError

from ai_desk.triage.directory import FixtureDirectory
from ai_desk.triage.pricing import cost_usd
from ai_desk.triage.samples import SAMPLES_PATH, Sample, load_samples
from ai_desk.triage.schemas import Category, Urgency


@pytest.fixture(scope="module")
def samples() -> list[Sample]:
    return list(load_samples().values())


def test_the_real_file_holds_eight_examples(samples: list[Sample]) -> None:
    assert len(samples) == 8
    assert all(sample.stored_run.source == "example" for sample in samples)


def test_samples_cover_categories_and_urgencies(samples: list[Sample]) -> None:
    assert {s.stored_run.result.category for s in samples} == set(get_args(Category))
    assert {s.stored_run.result.urgency for s in samples} == set(get_args(Urgency))


def test_stored_results_follow_the_labelling_rules(samples: list[Sample]) -> None:
    for sample in samples:
        result = sample.stored_run.result
        if result.urgency == "emergency" or result.category in ("billing", "other"):
            assert result.needs_human, sample.id


def test_stored_runs_agree_with_directory_and_prices(samples: list[Sample]) -> None:
    directory = FixtureDirectory()
    for sample in samples:
        run = sample.stored_run
        email = sample.inquiry.customer_email
        known = bool(email and directory.find_customer_by_email(email))
        assert run.customer_known == known, sample.id
        assert run.cost_usd == cost_usd(run.model, run.usage), sample.id


def test_quoted_prices_and_slots_come_from_the_directory(samples: list[Sample]) -> None:
    directory = FixtureDirectory()
    for sample in samples:
        draft = sample.stored_run.result.draft_reply
        quotes = re.findall(r"USD \d+(?: to \d+)?|(?:Mon|Tues|Wednes|Thurs|Fri)day[^.]*", draft)
        if not quotes:
            continue
        info = directory.service_info(sample.stored_run.result.category)
        assert info is not None, sample.id
        assert any(call.name == "get_service_info" for call in sample.stored_run.tool_calls)
        source = " ".join((info.call_out_fee, info.typical_price_range, info.next_available_slot))
        for quote in quotes:
            assert quote in source, sample.id


def test_contact_details_are_fictional() -> None:
    text = SAMPLES_PATH.read_text(encoding="utf-8")

    assert all(domain == "example.com" for domain in re.findall(r"@([\w.-]+\w)", text))
    assert all(re.fullmatch(r"555-01\d\d", phone) for phone in re.findall(r"\b\d{3}-\d{4}\b", text))


@pytest.mark.parametrize("damage", ["duplicate_id", "unknown_field", "empty", "not_json"])
def test_malformed_file_is_rejected(tmp_path: Path, damage: str) -> None:
    data = json.loads(SAMPLES_PATH.read_text(encoding="utf-8"))
    if damage == "duplicate_id":
        data.append(data[0])
    elif damage == "unknown_field":
        data[0]["extra"] = 1
    elif damage == "empty":
        data = []
    path = tmp_path / "samples.json"
    path.write_text("[" if damage == "not_json" else json.dumps(data), encoding="utf-8")

    with pytest.raises((ValidationError, ValueError)):
        load_samples(path)
