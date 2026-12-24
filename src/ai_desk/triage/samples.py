"""The bundled sample inquiries, each with a stored run to replay when a live one is not allowed."""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    model_validator,
)

from ai_desk.triage.pricing import TokenUsage
from ai_desk.triage.schemas import Inquiry, TriageResult

SAMPLES_PATH = Path(__file__).resolve().parents[1] / "data" / "samples.json"

# Where a stored run comes from: written by hand, or recorded from a live run.
RunSource = Literal["example", "live"]


class ToolCallSummary(BaseModel):
    """A tool call without its input."""

    model_config = ConfigDict(extra="forbid")

    name: str
    is_error: bool


class StoredRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: RunSource
    result: TriageResult
    customer_known: bool
    tool_calls: list[ToolCallSummary]
    # Measurements of a recorded run. A hand-written example was never run and has none.
    model: str | None = None
    usage: TokenUsage | None = None
    cost_usd: Annotated[Decimal, Field(ge=0)] | None = None
    latency_ms: Annotated[int, Field(ge=0)] | None = None
    recorded_on: date | None = None

    @model_validator(mode="after")
    def _measured_only_if_recorded(self) -> Self:
        measured = (self.model, self.usage, self.cost_usd, self.latency_ms, self.recorded_on)
        if self.source == "example" and any(value is not None for value in measured):
            raise ValueError("an example was never run: it may not carry measurements")
        if self.source == "live" and any(value is None for value in measured):
            raise ValueError("a recorded run needs all its measurements and its date")
        return self


class Sample(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=60)]
    label: Annotated[str, StringConstraints(min_length=1, max_length=60)]
    inquiry: Inquiry
    stored_run: StoredRun


_SAMPLES = TypeAdapter(Annotated[list[Sample], Field(min_length=1)])


def load_samples(path: Path = SAMPLES_PATH) -> dict[str, Sample]:
    """The samples by id, in file order. Raises on a file that does not fit."""
    samples = _SAMPLES.validate_json(path.read_bytes())
    by_id = {sample.id: sample for sample in samples}
    if len(by_id) != len(samples):
        raise ValueError(f"duplicate sample id in {path.name}")
    return by_id
