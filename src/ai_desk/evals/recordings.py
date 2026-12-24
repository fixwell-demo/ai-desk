"""Stored model responses, one file per case, for replaying a live run without the API."""

import json
from pathlib import Path
from typing import Literal

from ai_desk.evals.dataset import EvalCase, canonical_digest
from ai_desk.replay import Interaction, write_cassette
from ai_desk.triage.agent import MAX_TOKENS, OUTPUT_CONFIG
from ai_desk.triage.directory import DIRECTORY_PATH
from ai_desk.triage.prompt import SYSTEM_PROMPT, build_user_message
from ai_desk.triage.tools import TOOLS


class RecordingError(Exception):
    def __init__(self, code: Literal["stale_recording", "missing_recording"], detail: str) -> None:
        super().__init__(detail)
        self.code: Literal["stale_recording", "missing_recording"] = code


def prompt_fingerprint() -> str:
    """What every request shares: the prompt, the tools and the output configuration."""
    return canonical_digest({"system": SYSTEM_PROMPT, "tools": TOOLS, "output": OUTPUT_CONFIG})


def request_fingerprint(case: EvalCase, model: str) -> str:
    """What a recorded answer depends on: the request, and the data the tools return."""
    directory = json.loads(DIRECTORY_PATH.read_bytes())
    return canonical_digest(
        {
            "model": model,
            "system": SYSTEM_PROMPT,
            "tools": TOOLS,
            "output_config": OUTPUT_CONFIG,
            "max_tokens": MAX_TOKENS,
            "message": build_user_message(case.inquiry),
            "directory": canonical_digest(directory),
        }
    )


def has_recordings(directory: Path) -> bool:
    return any(directory.glob("*.json"))


def load_recording(directory: Path, case: EvalCase, model: str) -> list[Interaction]:
    path = directory / f"{case.id}.json"
    if not path.is_file():
        raise RecordingError("missing_recording", "no stored response for this case")
    data = json.loads(path.read_text(encoding="utf-8"))
    # A hand-written one (recorded: false) was never the answer to any particular request.
    if data["recorded"] and data.get("request_fingerprint") != request_fingerprint(case, model):
        raise RecordingError(
            "stale_recording", "the request changed since it was recorded: a live run is needed"
        )
    return data["interactions"]


def save_recording(
    directory: Path, case: EvalCase, model: str, interactions: list[Interaction]
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    write_cassette(
        directory / f"{case.id}.json",
        case.id,
        interactions,
        request_fingerprint=request_fingerprint(case, model),
    )
