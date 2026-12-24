"""The labelled inquiries."""

import hashlib
import json
import os
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from ai_desk.triage.schemas import Action, Category, Inquiry, Urgency


class Labels(BaseModel):
    """The four fields a triage run is graded on."""

    model_config = ConfigDict(extra="forbid")

    category: Category
    urgency: Urgency
    needs_human: bool
    suggested_action: Action


class Expected(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Category
    urgency: Urgency
    needs_human: bool
    # Any of these is correct; the first is what the oracle answers.
    suggested_action: Annotated[list[Action], Field(min_length=1, max_length=2)]


class EvalCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Also the name of the case's recording file.
    id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=60)]
    inquiry: Inquiry
    expected: Expected
    tags: list[str]
    rationale: Annotated[str, StringConstraints(min_length=1)]


def evals_dir() -> Path:
    """EVALS_DIR, or `evals/` of a source checkout: an installed package has to be told."""
    configured = os.environ.get("EVALS_DIR")
    return Path(configured) if configured else Path(__file__).resolve().parents[3] / "evals"


def dataset_path() -> Path:
    return evals_dir() / "dataset" / "triage.jsonl"


def load_dataset(path: Path) -> list[EvalCase]:
    """The cases in file order. Raises on a file that does not fit."""
    lines = path.read_text(encoding="utf-8").split("\n")
    cases = [EvalCase.model_validate_json(line) for line in lines if line.strip()]
    if not cases:
        raise ValueError(f"{path.name} holds no cases")
    if len({case.id for case in cases}) != len(cases):
        raise ValueError(f"duplicate case id in {path.name}")
    return cases


def canonical_digest(value: object) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def dataset_digest(cases: list[EvalCase]) -> str:
    return canonical_digest([case.model_dump(mode="json") for case in cases])
