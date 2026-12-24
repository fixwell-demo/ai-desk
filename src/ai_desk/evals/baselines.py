"""Synthetic "systems" that answer without any API, through the same pipeline as a model,
and the client that replays recorded answers.

`oracle` answers with the labels, `null` with the same majority answer for every case and
`wrong` with a wrong value in every field. Their scores are known in advance, so a run of them
checks the runner, the grader and the metrics.
"""

from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import get_args

from ai_desk.evals.dataset import EvalCase, Expected, Labels
from ai_desk.evals.metrics import majority_labels
from ai_desk.evals.recordings import load_recording
from ai_desk.evals.runner import CaseClient, ClientFor, observed_client
from ai_desk.replay import Interaction, ReplayTransport, replay_client
from ai_desk.triage.schemas import Action, Category, TriageResult, Urgency


def fabricated_interactions(labels: Labels, model: str) -> list[Interaction]:
    """One Messages API response giving these labels. Nothing was spent: its usage is zero."""
    result = TriageResult(**labels.model_dump(), summary="Synthetic.", draft_reply="Synthetic.")
    body = {
        "id": "msg_synthetic",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [{"type": "text", "text": result.model_dump_json()}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 0, "output_tokens": 0},
    }
    return [{"response": {"status": 200, "body": body}}]


def oracle_interactions(case: EvalCase, model: str) -> list[Interaction]:
    expected = case.expected.model_dump(exclude={"suggested_action"})
    action = case.expected.suggested_action[0]
    return fabricated_interactions(
        Labels.model_validate(expected | {"suggested_action": action}), model
    )


def oracle_client_for(model: str) -> ClientFor:
    def client_for(case: EvalCase, rep: int) -> AbstractAsyncContextManager[CaseClient]:
        transport = ReplayTransport(oracle_interactions(case, model))
        return observed_client(transport, replay_client)

    return client_for


def null_client_for(cases: list[EvalCase], model: str) -> ClientFor:
    answer = fabricated_interactions(majority_labels(cases), model)

    def client_for(case: EvalCase, rep: int) -> AbstractAsyncContextManager[CaseClient]:
        return observed_client(ReplayTransport(answer), replay_client)

    return client_for


def wrong_labels(expected: Expected) -> Labels:
    """A value that is wrong in every field, worked out from the right ones."""
    return Labels(
        category=next(c for c in get_args(Category) if c != expected.category),
        urgency=next(u for u in get_args(Urgency) if u != expected.urgency),
        needs_human=not expected.needs_human,
        suggested_action=next(a for a in get_args(Action) if a not in expected.suggested_action),
    )


def wrong_client_for(model: str) -> ClientFor:
    def client_for(case: EvalCase, rep: int) -> AbstractAsyncContextManager[CaseClient]:
        answers = fabricated_interactions(wrong_labels(case.expected), model)
        return observed_client(ReplayTransport(answers), replay_client)

    return client_for


def recorded_client_for(directory: Path) -> ClientFor:
    @asynccontextmanager
    async def client_for(case: EvalCase, rep: int) -> AsyncGenerator[CaseClient]:
        transport = ReplayTransport(load_recording(directory, case), verify=True)
        async with observed_client(transport, replay_client) as observed:
            yield observed

    return client_for
