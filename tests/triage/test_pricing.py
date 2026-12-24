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

    # Three million tokens of prompt: the rates above 100,000.
    assert cost_usd("claude-haiku-5-5", usage) == Decimal("3.675000")


@pytest.mark.parametrize(
    ("input_tokens", "cost"),
    [(99_999, "0.010500"), (100_000, "0.010500"), (100_001, "0.052501")],
)
def test_a_long_prompt_is_priced_higher(input_tokens: int, cost: str) -> None:
    usage = TokenUsage(input_tokens=input_tokens, output_tokens=1000)

    assert cost_usd("claude-haiku-5-5", usage) == Decimal(cost)


def test_cache_tokens_count_toward_a_long_prompt() -> None:
    usage = TokenUsage(
        input_tokens=1000, cache_read_input_tokens=99_000, cache_creation_input_tokens=1
    )

    # 1000 x 0.50 + 99000 x 0.05 + 1 x 0.625, a million tokens.
    assert cost_usd("claude-haiku-5-5", usage) == Decimal("0.005451")


def test_each_request_is_priced_on_its_own() -> None:
    short = TokenUsage(input_tokens=60_000)

    assert cost_usd("claude-haiku-5-5", short, short) == Decimal("0.012000")
    assert cost_usd("claude-haiku-5-5", short + short) == Decimal("0.060000")


def test_cost_is_quantised_to_six_places() -> None:
    cost = cost_usd("claude-haiku-5-5", TokenUsage(input_tokens=1234, output_tokens=567))

    assert str(cost) == "0.000407"


def test_unknown_model_is_never_free() -> None:
    with pytest.raises(UnknownModelError):
        cost_usd("some-other-model", TokenUsage())
