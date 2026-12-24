"""Whether an answer matches the labels, field by field."""

from typing import Self

from pydantic import BaseModel

from ai_desk.evals.dataset import EvalCase, Expected, Labels
from ai_desk.triage.agent import TriageOutcome


class CaseGrade(BaseModel):
    category: bool
    urgency: bool
    needs_human: bool
    suggested_action: bool
    all_correct: bool

    @classmethod
    def wrong(cls) -> Self:
        return cls(
            category=False,
            urgency=False,
            needs_human=False,
            suggested_action=False,
            all_correct=False,
        )


def labels_of(outcome: TriageOutcome) -> Labels | None:
    if outcome.status != "ok" or outcome.result is None:
        return None
    return Labels.model_validate(outcome.result.model_dump(include=set(Labels.model_fields)))


def grade_labels(expected: Expected, labels: Labels) -> CaseGrade:
    category = labels.category == expected.category
    urgency = labels.urgency == expected.urgency
    needs_human = labels.needs_human == expected.needs_human
    action = labels.suggested_action in expected.suggested_action
    return CaseGrade(
        category=category,
        urgency=urgency,
        needs_human=needs_human,
        suggested_action=action,
        all_correct=category and urgency and needs_human and action,
    )


def grade(case: EvalCase, outcome: TriageOutcome) -> CaseGrade:
    """An outcome without an answer gets no field right."""
    labels = labels_of(outcome)
    return CaseGrade.wrong() if labels is None else grade_labels(case.expected, labels)
