"""What a run keeps about each case. No text written by the model."""

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from ai_desk.evals.dataset import Expected, Labels
from ai_desk.evals.grader import CaseGrade
from ai_desk.triage.pricing import TokenUsage

RowClass = Literal[
    "scored", "invalid_output", "too_many_turns", "schema_failed", "refused", "truncated"
]
# Failures of the plumbing: they say nothing about the model.
ErrorKind = Literal[
    "api_error",
    "rate_limited",
    "timeout",
    "bad_response",
    "model_mismatch",
    "stale_recording",
    "missing_recording",
    "unverifiable_recording",
]
RecordingProblem = Literal["missing_recording", "unverifiable_recording"]


class RecordingError(Exception):
    def __init__(self, code: RecordingProblem, detail: str) -> None:
        super().__init__(detail)
        self.code: RecordingProblem = code


class EvalRow(BaseModel):
    case_id: str
    rep: int
    row_class: RowClass
    expected: Expected
    # The model's answer, when it gave a usable one.
    labels: Labels | None
    # None for refused and truncated rows, which are not right or wrong.
    grade: CaseGrade | None
    tool_calls: list[str]
    turns: int
    usage: TokenUsage
    cost_usd: Decimal
    # Only measured in a live run.
    latency_ms: int | None
    unmetered_attempts: int


class RunError(BaseModel):
    case_id: str
    rep: int
    code: ErrorKind
    detail: str
    # Spent all the same, so it counts toward the cost limit.
    cost_usd: Decimal
