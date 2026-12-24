"""Two synthetic "systems" that answer without any API, through the same pipeline as a model.

`oracle` answers with the labels, `null` with the same majority answer for every case. Their
scores are known in advance, so a run of them checks the runner, the grader and the metrics.
"""

from contextlib import AbstractAsyncContextManager

from ai_desk.evals.dataset import EvalCase, Labels
from ai_desk.evals.metrics import majority_labels
from ai_desk.evals.runner import CaseClient, ClientFor, observed_client
from ai_desk.replay import Interaction, ReplayTransport, replay_client
from ai_desk.triage.schemas import TriageResult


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
