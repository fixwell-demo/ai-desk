"""The replay transports of `ai_desk.replay`, fed from the cassettes of the tests."""

import json
from pathlib import Path

from ai_desk import replay
from ai_desk.replay import (
    DUMMY_API_KEY,
    RecordingTransport,
    replay_client,
    serialise_interaction,
    write_cassette,
)

__all__ = [
    "CASSETTE_DIR",
    "DUMMY_API_KEY",
    "RecordingTransport",
    "ReplayTransport",
    "replay_client",
    "serialise_interaction",
    "write_cassette",
]

CASSETTE_DIR = Path(__file__).parent / "cassettes"


class ReplayTransport(replay.ReplayTransport):
    def __init__(self, cassette: str) -> None:
        data = json.loads((CASSETTE_DIR / f"{cassette}.json").read_text(encoding="utf-8"))
        super().__init__(data["interactions"])
