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
from ai_desk.triage.pricing import TokenUsage

__all__ = [
    "CASSETTE_DIR",
    "DUMMY_API_KEY",
    "RecordingTransport",
    "ReplayTransport",
    "recorded_usage",
    "replay_client",
    "serialise_interaction",
    "write_cassette",
]

CASSETTE_DIR = Path(__file__).parent / "cassettes"


class ReplayTransport(replay.ReplayTransport):
    def __init__(self, cassette: str) -> None:
        data = json.loads((CASSETTE_DIR / f"{cassette}.json").read_text(encoding="utf-8"))
        super().__init__(data["interactions"])


def recorded_usage(cassette: str) -> list[TokenUsage]:
    """What each response of a cassette reports, to hold the sums and prices against."""
    data = json.loads((CASSETTE_DIR / f"{cassette}.json").read_text(encoding="utf-8"))
    usages = (item["response"]["body"]["usage"] for item in data["interactions"])
    return [
        TokenUsage(**{name: usage.get(name) or 0 for name in TokenUsage.model_fields})
        for usage in usages
    ]
