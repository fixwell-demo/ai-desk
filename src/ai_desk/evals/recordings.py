"""Stored model responses, one file per case, for replaying a live run without the API.

Each response is kept with a digest of the request body it answered. A replay compares it with
the request it is about to answer, so that anything that changes what is sent (prompt, tools,
settings, model, inquiry, what a tool returns) shows the recording as stale.
"""

import json
from pathlib import Path
from typing import Any

from ai_desk.evals.dataset import EvalCase
from ai_desk.evals.rows import RecordingError
from ai_desk.replay import Interaction, write_cassette


def has_recordings(directory: Path) -> bool:
    return any(directory.glob("*.json"))


def _read(path: Path) -> tuple[dict[str, Any], str | None]:
    """The file, and why it cannot be held against a run, if it cannot."""
    try:
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        if data.get("recorded") is not True:
            return data, "not recorded from a live run"
        if not data.get("run_id"):
            return data, "no run_id"
        if not all(item.get("request_sha256") for item in data["interactions"]):
            return data, "a response without the digest of its request"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}, "not a recording"
    return data, None


def audit(directory: Path) -> list[str]:
    """What is wrong with the files themselves, before any of them is replayed."""
    problems: list[str] = []
    run_ids: set[str] = set()
    for path in sorted(directory.glob("*.json")):
        data, problem = _read(path)
        if problem:
            problems.append(f"{path.name}: {problem}")
        else:
            run_ids.add(data["run_id"])
    if len(run_ids) > 1:
        problems.append("the files come from more than one recording run: record all again")
    return problems


def load_recording(directory: Path, case: EvalCase) -> list[Interaction]:
    path = directory / f"{case.id}.json"
    if not path.is_file():
        raise RecordingError("missing_recording", "no stored response for this case")
    data, problem = _read(path)
    if problem:
        raise RecordingError("unverifiable_recording", problem)
    return data["interactions"]


def save_recording(
    directory: Path, case: EvalCase, interactions: list[Interaction], *, run_id: str
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    write_cassette(directory / f"{case.id}.json", case.id, interactions, run_id=run_id)


def remove_other_recordings(directory: Path, cases: list[EvalCase]) -> list[str]:
    """Deletes the recordings of cases that the dataset no longer holds."""
    kept = {case.id for case in cases}
    others = sorted(path for path in directory.glob("*.json") if path.stem not in kept)
    for path in others:
        path.unlink()
    return [path.name for path in others]
