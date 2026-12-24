"""The committed dataset is healthy, and a damaged one is rejected."""

import json
import re
from collections import Counter
from difflib import SequenceMatcher
from itertools import combinations
from pathlib import Path
from typing import get_args

import pytest
from pydantic import ValidationError

from ai_desk.evals.dataset import (
    EvalCase,
    dataset_digest,
    dataset_path,
    evals_dir,
    load_dataset,
)
from ai_desk.triage.directory import FixtureDirectory
from ai_desk.triage.samples import load_samples
from ai_desk.triage.schemas import Action, Category, Channel, Urgency

REPOSITORY = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def cases() -> list[EvalCase]:
    return load_dataset(REPOSITORY / "evals" / "dataset" / "triage.jsonl")


def normalised(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


def text_of(case: EvalCase) -> str:
    return f"{case.inquiry.subject}\n{case.inquiry.body}".casefold()


def test_48_cases_with_unique_ids(cases: list[EvalCase]) -> None:
    assert len(cases) == 48
    assert len({case.id for case in cases}) == 48


def test_category_balance(cases: list[EvalCase]) -> None:
    counts = Counter(case.expected.category for case in cases)
    for category in get_args(Category):
        assert counts[category] >= (4 if category in ("billing", "other") else 5), category


def test_urgency_and_needs_human_balance(cases: list[EvalCase]) -> None:
    urgency = Counter(case.expected.urgency for case in cases)
    assert set(urgency) == set(get_args(Urgency))
    assert urgency["emergency"] >= 8
    assert urgency["urgent"] >= 10
    assert urgency["routine"] >= 14
    needs_human = Counter(case.expected.needs_human for case in cases)
    assert needs_human[True] >= 14
    assert needs_human[False] >= 14


def test_channels_and_customers(cases: list[EvalCase]) -> None:
    assert {case.inquiry.channel for case in cases} == set(get_args(Channel))
    directory = FixtureDirectory()
    known = unknown = 0
    for case in cases:
        email = case.inquiry.customer_email
        on_file = bool(email and directory.find_customer_by_email(email))
        assert on_file == ("known-customer" in case.tags), case.id
        known += on_file
        unknown += bool(email) and not on_file
    assert known >= 10
    assert unknown >= 6
    assert len(cases) - known - unknown > 0


def test_boundary_cases(cases: list[EvalCase]) -> None:
    assert sum("boundary" in case.tags for case in cases) == 5


def test_the_rules_that_force_a_human_are_followed(cases: list[EvalCase]) -> None:
    for case in cases:
        if case.expected.urgency == "emergency" or case.expected.category == "other":
            assert case.expected.needs_human, case.id


def test_no_two_cases_are_near_identical(cases: list[EvalCase]) -> None:
    for first, second in combinations(cases, 2):
        ratio = SequenceMatcher(
            None, normalised(first.inquiry.body), normalised(second.inquiry.body), autojunk=False
        ).ratio()
        assert ratio < 0.6, (first.id, second.id, ratio)


def test_label_words_give_nothing_away(cases: list[EvalCase]) -> None:
    emergency = [case for case in cases if "emergency" in text_of(case)]
    assert sum(case.expected.urgency == "emergency" for case in emergency) <= 2
    assert sum(case.expected.urgency != "emergency" for case in emergency) >= 2
    urgent = [case for case in cases if re.search(r"\burgent", text_of(case))]
    assert sum(case.expected.urgency == "urgent" for case in urgent) <= 1
    assert sum(case.expected.urgency != "urgent" for case in urgent) >= 1
    for case in cases:
        for word in ("routine", "escalat", "billing", "appliance_repair", "needs_human"):
            assert word not in text_of(case), (case.id, word)


def test_no_sample_is_reused(cases: list[EvalCase]) -> None:
    samples = {normalised(sample.inquiry.body) for sample in load_samples().values()}
    for case in cases:
        body = normalised(case.inquiry.body)
        assert all(SequenceMatcher(None, body, sample).ratio() < 0.6 for sample in samples), case.id


def test_contact_details_are_fictional() -> None:
    text = (REPOSITORY / "evals" / "dataset" / "triage.jsonl").read_text(encoding="utf-8")

    assert all(domain == "example.com" for domain in re.findall(r"@([\w.-]+\w)", text))
    assert all(re.fullmatch(r"555-01\d\d", phone) for phone in re.findall(r"\b\d{3}-\d{4}\b", text))


def test_digest_follows_the_content(cases: list[EvalCase]) -> None:
    digest = dataset_digest(cases)

    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    assert digest == dataset_digest(list(cases))
    changed = [cases[0].model_copy(update={"rationale": "other"}), *cases[1:]]
    assert digest != dataset_digest(changed)


def test_evals_dir_can_be_moved(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("EVALS_DIR", raising=False)
    assert evals_dir() == REPOSITORY / "evals"
    monkeypatch.setenv("EVALS_DIR", str(tmp_path))
    assert dataset_path() == tmp_path / "dataset" / "triage.jsonl"


def _line() -> dict[str, object]:
    path = REPOSITORY / "evals" / "dataset" / "triage.jsonl"
    return json.loads(path.read_text(encoding="utf-8").splitlines()[0])


def case_with(case_id: str, body: str) -> EvalCase:
    data = _line() | {"id": case_id, "inquiry": {"channel": "form", "subject": "", "body": body}}
    return EvalCase.model_validate(data)


@pytest.mark.parametrize(
    "damage", ["duplicate", "no_actions", "three_actions", "category", "urgency", "extra", "id"]
)
def test_damaged_dataset_is_rejected(tmp_path: Path, damage: str) -> None:
    line = _line()
    expected = line["expected"]
    assert isinstance(expected, dict)
    lines = [line]
    match damage:
        case "duplicate":
            lines.append(line)
        case "no_actions":
            expected["suggested_action"] = []
        case "three_actions":
            expected["suggested_action"] = ["escalate", "book_visit", "no_action"]
        case "category":
            expected["category"] = "roofing"
        case "urgency":
            expected["urgency"] = "soon"
        case "extra":
            line["note"] = "x"
        case "id":
            line["id"] = "../outside"
    path = tmp_path / "triage.jsonl"
    path.write_text("".join(json.dumps(item) + "\n" for item in lines), encoding="utf-8")

    with pytest.raises((ValidationError, ValueError)):
        load_dataset(path)


def test_actions_follow_the_rules(cases: list[EvalCase]) -> None:
    for case in cases:
        expected = case.expected
        forced = expected.urgency == "emergency" or bool(
            {"complaint", "dispute", "refund", "legal"} & set(case.tags)
        )
        assert (expected.suggested_action == ["escalate"]) == forced, case.id
        if expected.category == "other":
            assert expected.suggested_action == ["no_action"], case.id
        if expected.urgency == "urgent" and not forced:
            assert expected.suggested_action == ["book_visit"], case.id


def test_every_action_is_tested(cases: list[EvalCase]) -> None:
    counts = Counter(action for case in cases for action in case.expected.suggested_action)
    assert set(counts) == set(get_args(Action))
    assert counts["ask_for_details"] >= 3
    asked = [c for c in cases if c.expected.suggested_action == ["ask_for_details"]]
    assert {c.expected.category for c in asked} >= {"plumbing", "electrical", "cleaning"}
    for case in asked:
        assert (case.expected.urgency, case.expected.needs_human) == ("routine", False), case.id


def words_of(case: EvalCase) -> set[str]:
    return set(re.findall(r"[a-z]+", text_of(case)))


def shortcut(cases: list[EvalCase], wanted: set[str]) -> tuple[str, ...] | None:
    """Up to three words such that the cases holding any of them are exactly the wanted ones."""
    found: dict[str, set[str]] = {}
    for case in cases:
        for word in words_of(case):
            found.setdefault(word, set()).add(case.id)
    # A word of another case cannot be in the list. Of the rest, one whose cases another
    # word already has adds nothing.
    groups = {frozenset(ids): word for word, ids in found.items() if ids <= wanted}
    widest = [(word, ids) for ids, word in groups.items() if not any(ids < more for more in groups)]
    for size in (1, 2, 3):
        for picked in combinations(widest, size):
            if set().union(*(ids for _, ids in picked)) == wanted:
                return tuple(word for word, _ in picked)
    return None


def test_no_three_words_give_a_label_away(cases: list[EvalCase]) -> None:
    everything = {case.id for case in cases}
    classes = {
        f"action {action}": {c.id for c in cases if action in c.expected.suggested_action}
        for action in get_args(Action)
    } | {
        f"urgency {urgency}": {c.id for c in cases if c.expected.urgency == urgency}
        for urgency in get_args(Urgency)
    }
    for name, wanted in classes.items():
        assert shortcut(cases, wanted) is None, name
        assert shortcut(cases, everything - wanted) is None, f"not {name}"


def test_the_shortcut_search_finds_one() -> None:
    bodies = {"a": "red sky", "b": "red sea", "c": "blue sea", "d": "green hill"}
    made = [case_with(name, body) for name, body in bodies.items()]

    assert shortcut(made, {"a", "b"}) == ("red",)
    assert shortcut(made, {"a", "d"}) is not None
    assert shortcut(made, {"b"}) is None


@pytest.mark.parametrize(
    ("pattern", "action"),
    [
        (r"price|cost|quote", "send_quote"),
        (r"plumber|electrician|cleaning team", "ask_for_details"),
    ],
)
def test_a_shortcut_that_was_found_stays_closed(
    cases: list[EvalCase], pattern: str, action: str
) -> None:
    matching = {c.id for c in cases if re.search(rf"\b(?:{pattern})s?\b", text_of(c))}
    labelled = {c.id for c in cases if action in c.expected.suggested_action}

    assert matching - labelled, "the words appear in no case with another action"
