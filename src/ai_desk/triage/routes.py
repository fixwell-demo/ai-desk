"""The triage endpoints. Rate limit, origin and body size are checked before them, in security."""

from typing import Self, cast

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ai_desk.security import client_key
from ai_desk.triage.samples import Sample
from ai_desk.triage.schemas import Inquiry
from ai_desk.triage.service import TriageResponse, has_unstorable_text, hash_ip, triage

router = APIRouter(prefix="/api/triage")


class TriageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sample_id: str | None = Field(default=None, max_length=60)
    inquiry: Inquiry | None = None

    @field_validator("inquiry")
    @classmethod
    def _storable(cls, inquiry: Inquiry | None) -> Inquiry | None:
        # Checked before the run: one that cannot be stored would be paid for and not counted.
        if inquiry is not None:
            texts = (inquiry.subject, inquiry.body, inquiry.customer_email or "")
            if any(has_unstorable_text(text) for text in texts):
                raise ValueError("text must not contain NUL or surrogate characters")
        return inquiry

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.sample_id is None) == (self.inquiry is None):
            raise ValueError("give exactly one of sample_id and inquiry")
        return self


class SampleSummary(BaseModel):
    id: str
    label: str
    inquiry: Inquiry


@router.get("/samples")
async def list_samples(request: Request) -> list[SampleSummary]:
    samples: dict[str, Sample] = request.app.state.samples
    return [
        SampleSummary(id=sample.id, label=sample.label, inquiry=sample.inquiry)
        for sample in samples.values()
    ]


@router.post("")
async def create_triage(payload: TriageRequest, request: Request) -> TriageResponse:
    state = request.app.state
    sample: Sample | None = None
    if payload.sample_id is not None:
        sample = state.samples.get(payload.sample_id)
        if sample is None:
            raise HTTPException(status_code=404, detail="Unknown sample")
    # The request model guarantees an inquiry where there is no sample.
    inquiry = sample.inquiry if sample else cast(Inquiry, payload.inquiry)
    return await triage(
        inquiry,
        sample=sample,
        ip_hash=hash_ip(
            state.ip_hash_secret, client_key(request.scope, state.settings.client_ip_header)
        ),
        settings=state.settings,
        client=state.claude_client,
        sessionmaker=state.sessionmaker,
        directory=state.directory,
        slots=state.live_slots,
    )
