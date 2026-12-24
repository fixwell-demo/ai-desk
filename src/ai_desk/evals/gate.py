"""The regression gate: a run against the committed expectations."""

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator

from ai_desk.evals.metrics import FIELDS, Metrics, Usd

COST_ALLOWANCE = Decimal("1.2")
# How far the share of rows without a graded answer may rise, for each kind of them.
RATE_ALLOWANCE = 0.02
RATES = ("invalid_rate", "refused_rate", "truncated_rate")
_ROUNDING = 1e-9


class Baseline(BaseModel):
    """`kind: none` records that there is no live run to compare with yet."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["none", "live"]
    model: str | None = None
    tolerance: float = 0.03
    accuracy: dict[str, float] | None = None
    all_correct: float | None = None
    mean_cost_usd: Usd | None = None
    invalid_rate: float | None = None
    refused_rate: float | None = None
    truncated_rate: float | None = None

    @model_validator(mode="after")
    def _a_live_baseline_is_whole(self) -> Self:
        if self.kind == "live":
            figures = [self.all_correct, self.mean_cost_usd]
            figures += [getattr(self, name) for name in RATES]
            if set(self.accuracy or {}) != set(FIELDS) or any(f is None for f in figures):
                raise ValueError("a live baseline needs every accuracy, cost and rate")
        return self


@dataclass(frozen=True)
class Regression:
    metric: str
    message: str


def load_baseline(path: Path) -> Baseline:
    return Baseline.model_validate_json(path.read_bytes())


def baseline_from(metrics: Metrics, model: str) -> Baseline:
    return Baseline.model_validate(
        {
            "kind": "live",
            "model": model,
            "accuracy": {name: metrics.accuracy[name].value for name in FIELDS},
            "all_correct": metrics.all_correct.value,
            "mean_cost_usd": metrics.cost_mean_usd,
            **{name: getattr(metrics, name) for name in RATES},
        }
    )


def check(run_metrics: Metrics, baseline: Baseline) -> list[Regression]:
    """An incomplete run always fails; the figures are compared with a live baseline only."""
    found: list[Regression] = []
    if not run_metrics.complete:
        found.append(Regression("complete", "the run is incomplete"))
    if baseline.kind == "none":
        return found

    accuracies = {name: run_metrics.accuracy[name].value for name in FIELDS}
    accuracies["all_correct"] = run_metrics.all_correct.value
    expected = (baseline.accuracy or {}) | {"all_correct": baseline.all_correct or 0.0}
    for name, value in accuracies.items():
        if value is None or value < expected[name] - baseline.tolerance - _ROUNDING:
            shown = "no graded case" if value is None else f"{value:.4f}"
            message = f"{shown}, baseline {expected[name]:.4f} - {baseline.tolerance}"
            found.append(Regression(name, message))

    cost, limit = run_metrics.cost_mean_usd, (baseline.mean_cost_usd or Decimal(0))
    if cost is not None and cost > limit * COST_ALLOWANCE:
        message = f"USD {cost:f} per case, baseline USD {limit:f} + 20%"
        found.append(Regression("mean_cost_usd", message))

    # Refused and cut-off rows leave the accuracies, so a rise in them would not show there.
    for name in RATES:
        rate, allowed = getattr(run_metrics, name), getattr(baseline, name) or 0.0
        if rate is not None and rate > allowed + RATE_ALLOWANCE + _ROUNDING:
            message = f"{rate:.4f}, baseline {allowed:.4f} + {RATE_ALLOWANCE}"
            found.append(Regression(name, message))
    return found
