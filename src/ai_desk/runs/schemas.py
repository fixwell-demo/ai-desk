"""The response of /demo/runs, as contracts/runs.schema.json has it."""

from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints

MAX_RUNS = 50
MAX_TEXT = 500
MAX_DURATION_MS = 2**53 - 1

Text = Annotated[str, StringConstraints(max_length=MAX_TEXT)]


class Run(BaseModel):
    at: AwareDatetime
    input: Text
    output: Text
    duration_ms: Annotated[int, Field(ge=0, le=MAX_DURATION_MS)]
    result: Literal["ok", "error"]


class Runs(BaseModel):
    skill: str
    runs: Annotated[list[Run], Field(max_length=MAX_RUNS)]
