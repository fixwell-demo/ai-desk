"""A run as data, and the file it is written to."""

import json
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from ai_desk.evals.metrics import Metrics
from ai_desk.evals.rows import EvalRow, RunError

RunKind = Literal["live", "replay", "oracle", "null", "wrong", "compromised"]


class EvalRun(BaseModel):
    kind: RunKind
    model: str
    effort: str | None
    max_tokens: int
    dataset_digest: str
    dataset_size: int
    prompt_fingerprint: str | None
    reps: int
    started_at: datetime
    finished_at: datetime
    complete: bool
    incomplete_reason: str | None
    rows: list[EvalRow]
    errors: list[RunError]
    metrics: Metrics


def write_run(run: EvalRun, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(run.model_dump(mode="json"), indent=2) + "\n", encoding="utf-8")
