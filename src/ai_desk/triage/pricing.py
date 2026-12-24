from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel


@dataclass(frozen=True)
class Prices:
    """US dollars per million tokens."""

    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write: Decimal


# Checked against the pricing page on 2026-12-24, for prompts of up to 100K tokens.
# cache_write is the 5-minute cache.
PRICES_PER_MTOK: dict[str, Prices] = {
    "claude-haiku-5-5": Prices(
        input=Decimal("0.10"),
        output=Decimal("0.50"),
        cache_read=Decimal("0.01"),
        cache_write=Decimal("0.125"),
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


def cost_usd(model: str, usage: TokenUsage) -> Decimal:
    prices = PRICES_PER_MTOK.get(model)
    if prices is None:
        raise UnknownModelError(f"no prices for model {model!r}")
    total = (
        usage.input_tokens * prices.input
        + usage.output_tokens * prices.output
        + usage.cache_read_input_tokens * prices.cache_read
        + usage.cache_creation_input_tokens * prices.cache_write
    )
    return (total / 1_000_000).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
