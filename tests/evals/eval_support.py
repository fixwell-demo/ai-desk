"""Small builders shared by the evaluation tests."""

import asyncio
import json
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from typing import Any

from claude_replay import CASSETTE_DIR, replay_client

from ai_desk.evals.dataset import EvalCase
from ai_desk.evals.report import EvalRun
from ai_desk.evals.runner import CaseClient, observed_client, run_eval
from ai_desk.replay import ReplayTransport
from ai_desk.triage.directory import FixtureDirectory

MODEL = "claude-haiku-5-5"
STARTED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def case(
    case_id: str = "a-case",
    *,
    category: str = "cleaning",
    urgency: str = "routine",
    needs_human: bool = False,
    actions: tuple[str, ...] = ("send_quote",),
    body: str = "Could you quote a clean for our flat?",
) -> EvalCase:
    return EvalCase.model_validate(
        {
            "id": case_id,
            "inquiry": {"channel": "form", "subject": "Hello", "body": body},
            "expected": {
                "category": category,
                "urgency": urgency,
                "needs_human": needs_human,
                "suggested_action": list(actions),
            },
            "tags": [],
            "rationale": "test case",
        }
    )


def interactions(cassette: str) -> list[dict[str, Any]]:
    data = json.loads((CASSETTE_DIR / f"{cassette}.json").read_text(encoding="utf-8"))
    return data["interactions"]


def scripted(
    script: dict[str, list[dict[str, Any]]],
) -> Any:
    """A client_for that replays the interactions listed under each case id."""

    def client_for(a_case: EvalCase, rep: int) -> AbstractAsyncContextManager[CaseClient]:
        return observed_client(ReplayTransport(script[a_case.id]), replay_client)

    return client_for


def run(cases: list[EvalCase], client_for: Any, **kwargs: Any) -> EvalRun:
    options: dict[str, Any] = {"kind": "replay", "model": MODEL, "now": lambda: STARTED}
    return asyncio.run(
        run_eval(cases, client_for=client_for, directory=FixtureDirectory(), **(options | kwargs))
    )
