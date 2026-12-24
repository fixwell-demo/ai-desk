"""Small builders shared by the evaluation tests."""

import asyncio
import json
from collections import Counter
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from typing import Any

import httpx2
from claude_replay import CASSETTE_DIR, replay_client

from ai_desk.evals.baselines import fabricated_interactions, oracle_interactions
from ai_desk.evals.dataset import EvalCase, Labels
from ai_desk.evals.report import EvalRun
from ai_desk.evals.runner import CaseClient, observed_client, run_eval
from ai_desk.replay import ReplayTransport
from ai_desk.triage.directory import FixtureDirectory
from ai_desk.triage.prompt import build_user_message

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
    options["directory"] = FixtureDirectory()
    return asyncio.run(run_eval(cases, client_for=client_for, **(options | kwargs)))


def answer(a_case: EvalCase, labels: Labels | None = None) -> httpx2.Response:
    """The reference answer to a case, or the one with `labels`, as the API would send it."""
    if labels is None:
        [interaction] = oracle_interactions(a_case, MODEL)
    else:
        [interaction] = fabricated_interactions(labels, MODEL)
    response = interaction["response"]
    return httpx2.Response(response["status"], json=response["body"])


class AnsweringTransport(httpx2.AsyncBaseTransport):
    """Stands for the API in a run over many cases: it can tell which one is asking."""

    def __init__(
        self, cases: list[EvalCase], respond: Callable[[EvalCase, int], httpx2.Response]
    ) -> None:
        self.by_message = {build_user_message(c.inquiry): c for c in cases}
        self.respond = respond
        self.seen: Counter[str] = Counter()

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(await request.aread())
        asking = self.by_message[body["messages"][0]["content"]]
        self.seen[asking.id] += 1
        # How many times this case has asked: the rep, for a case answered in one turn.
        return self.respond(asking, self.seen[asking.id])
