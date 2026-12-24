from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel


@dataclass(frozen=True)
class Rates:
    """US dollars per million tokens."""

    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write: Decimal


@dataclass(frozen=True)
class Prices:
    standard: Rates
    # For a request whose whole prompt, cached tokens included, is over `long_prompt_above`.
    long_prompt: Rates
    long_prompt_above: int


# Checked against the pricing page on 2026-12-24. cache_write is the 5-minute cache.
PRICES_PER_MTOK: dict[str, Prices] = {
    "claude-haiku-5-5": Prices(
        standard=Rates(
            input=Decimal("0.10"),
            output=Decimal("0.50"),
            cache_read=Decimal("0.01"),
            cache_write=Decimal("0.125"),
        ),
        long_prompt=Rates(
            input=Decimal("0.50"),
            output=Decimal("2.50"),
            cache_read=Decimal("0.05"),
            cache_write=Decimal("0.625"),
        ),
        long_prompt_above=100_000,
    ),
}


class UnknownModelError(ValueError):
    pass


class TokenUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    def __add__(self, other: "TokenUsage") -> "TokenUsage":
        return TokenUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_input_tokens=self.cache_read_input_tokens + other.cache_read_input_tokens,
            cache_creation_input_tokens=(
                self.cache_creation_input_tokens + other.cache_creation_input_tokens
            ),
        )


def _request_cost(prices: Prices, usage: TokenUsage) -> Decimal:
    prompt = usage.input_tokens + usage.cache_read_input_tokens + usage.cache_creation_input_tokens
    rates = prices.long_prompt if prompt > prices.long_prompt_above else prices.standard
    return (
        usage.input_tokens * rates.input
        + usage.output_tokens * rates.output
        + usage.cache_read_input_tokens * rates.cache_read
        + usage.cache_creation_input_tokens * rates.cache_write
    )


def cost_usd(model: str, *requests: TokenUsage) -> Decimal:
    """The price of the requests, each on its own: never pass the sum of several."""
    prices = PRICES_PER_MTOK.get(model)
    if prices is None:
        raise UnknownModelError(f"no prices for model {model!r}")
    total = sum((_request_cost(prices, usage) for usage in requests), Decimal(0))
    return (total / 1_000_000).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
