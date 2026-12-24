from decimal import Decimal

import pytest

from ai_desk.triage.pricing import TokenUsage, UnknownModelError, cost_usd


def test_usage_adds_up() -> None:
    total = TokenUsage(input_tokens=1, output_tokens=2) + TokenUsage(
        input_tokens=10, cache_read_input_tokens=3, cache_creation_input_tokens=4
    )

    assert total == TokenUsage(
        input_tokens=11,
        output_tokens=2,
        cache_read_input_tokens=3,
        cache_creation_input_tokens=4,
    )


def test_cost_includes_cache_tokens() -> None:
    usage = TokenUsage(
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_input_tokens=1_000_000,
        cache_creation_input_tokens=1_000_000,
    )

    assert cost_usd("claude-haiku-5-5", usage) == Decimal("0.735000")


def test_cost_is_quantised_to_six_places() -> None:
    cost = cost_usd("claude-haiku-5-5", TokenUsage(input_tokens=1234, output_tokens=567))

    assert str(cost) == "0.000407"


def test_unknown_model_is_never_free() -> None:
    with pytest.raises(UnknownModelError):
        cost_usd("some-other-model", TokenUsage())
