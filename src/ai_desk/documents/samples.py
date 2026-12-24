"""The bundled sample documents, each with a stored extraction to replay."""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    model_validator,
)

from ai_desk.documents.files import MediaType
from ai_desk.documents.schemas import DocumentExtraction
from ai_desk.triage.pricing import TokenUsage
from ai_desk.triage.samples import RunSource

SAMPLES_PATH = Path(__file__).resolve().parents[1] / "data" / "documents" / "samples.json"


class StoredExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: RunSource
    result: DocumentExtraction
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


class DocumentSample(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=60)]
    label: Annotated[str, StringConstraints(min_length=1, max_length=60)]
    # A plain file name beside samples.json.
    file: Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]+\.(png|jpg|pdf)$")]
    media_type: MediaType
    pages: Annotated[int, Field(ge=1, le=5)]
    stored_run: StoredExtraction

    @property
    def path(self) -> Path:
        return SAMPLES_PATH.parent / self.file


_SAMPLES = TypeAdapter(Annotated[list[DocumentSample], Field(min_length=1)])


def load_document_samples() -> dict[str, DocumentSample]:
    """The samples by id, in file order. Raises on a file that does not fit."""
    samples = _SAMPLES.validate_json(SAMPLES_PATH.read_bytes())
    by_id = {sample.id: sample for sample in samples}
    if len(by_id) != len(samples):
        raise ValueError(f"duplicate sample id in {SAMPLES_PATH.name}")
    return by_id
