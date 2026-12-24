"""One triage run: a manual tool loop, so that every tool call is checked and recorded."""

import logging
import time
from decimal import Decimal
from typing import Literal, cast

import anthropic
from anthropic import AsyncAnthropic, transform_schema
from anthropic.types import (
    Message,
    MessageParam,
    OutputConfigParam,
    TextBlockParam,
    ToolResultBlockParam,
    Usage,
)
from pydantic import BaseModel, ValidationError

from ai_desk.triage.directory import Directory
from ai_desk.triage.pricing import TokenUsage, cost_usd
from ai_desk.triage.prompt import SYSTEM_PROMPT, build_user_message
from ai_desk.triage.schemas import Inquiry, TriageResult
from ai_desk.triage.tools import TOOLS, ToolContext, execute_tool

logger = logging.getLogger(__name__)

MAX_TURNS = 4
# Thinking tokens count toward this. Low enough that the cap is normally reached before the
# client's timeout, so a long answer still arrives with its usage.
MAX_TOKENS = 2048
# What one request is assumed to cost when its usage is unknown. The input allowance is well
# above a real request: prompt and tools (under 2k tokens), 2000 characters of inquiry and
# three earlier turns of at most MAX_TOKENS each.
WORST_CASE_ATTEMPT = TokenUsage(input_tokens=16_000, output_tokens=MAX_TOKENS)
# messages.parse() is not used: it validates every text block before stop_reason can be read,
# so a refusal, a cut-off answer or a remark before a tool call would raise and lose the usage.
OUTPUT_CONFIG: OutputConfigParam = {
    "effort": "low",
    "format": {"type": "json_schema", "schema": transform_schema(TriageResult)},
}
# The one cache breakpoint: it covers the tools and this prompt, and leaves the inquiry out.
SYSTEM: list[TextBlockParam] = [
    {"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}
]

Status = Literal["ok", "refused", "error"]
ErrorCode = Literal[
    "refusal",
    "max_tokens",
    "schema_failed",
    "invalid_output",
    "too_many_turns",
    "api_error",
    "rate_limited",
    "timeout",
]


class ToolCallRecord(BaseModel):
    name: str
    input: dict[str, object]
    is_error: bool


class TriageOutcome(BaseModel):
    status: Status
    result: TriageResult | None
    error_code: ErrorCode | None
    # From the directory lookup of the inquiry's email, never from the model.
    customer_id: str | None
    model: str
    usage: TokenUsage
    # Measured tokens at their price, plus the worst case for each unmetered attempt.
    cost_usd: Decimal
    # Requests whose usage never arrived. `usage` holds measured tokens only.
    unmetered_attempts: int
    latency_ms: int
    tool_calls: list[ToolCallRecord]
    turns: int


def attempt_cost_usd(model: str) -> Decimal:
    return cost_usd(model, WORST_CASE_ATTEMPT)


def reservation_usd(model: str) -> Decimal:
    """Held against the budget while a run is in flight: every turn at its worst.

    For claude-haiku-5-5: 4 turns x (2048 output tokens x USD 0.50 + 16000 input tokens x
    USD 0.10) / 1,000,000 = 4 x (0.001024 + 0.0016) = USD 0.010496.
    """
    return MAX_TURNS * attempt_cost_usd(model)


def _token_usage(usage: Usage) -> TokenUsage:
    return TokenUsage(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_input_tokens=usage.cache_read_input_tokens or 0,
        cache_creation_input_tokens=usage.cache_creation_input_tokens or 0,
    )


def _parse_result(response: Message) -> TriageResult | None:
    texts = [block.text for block in response.content if block.type == "text"]
    if not texts:
        return None
    try:
        return TriageResult.model_validate_json(texts[-1])
    except ValidationError:
        return None


def _as_record_input(tool_input: object) -> dict[str, object]:
    if not isinstance(tool_input, dict):
        return {}
    return dict(cast("dict[str, object]", tool_input))


class _Run:
    """What a run has spent and done so far, whichever way it ends."""

    def __init__(self, model: str, customer_id: str | None) -> None:
        self.model = model
        self.customer_id = customer_id
        self.started = time.perf_counter()
        self.usage = TokenUsage()
        # Usage of each request: the price depends on the size of each one.
        self.requests: list[TokenUsage] = []
        self.tool_calls: list[ToolCallRecord] = []
        self.turns = 0
        self.unmetered_attempts = 0

    def finish(
        self, result: TriageResult | None = None, error_code: ErrorCode | None = None
    ) -> TriageOutcome:
        status: Status = "ok" if result else "refused" if error_code == "refusal" else "error"
        return TriageOutcome(
            status=status,
            result=result,
            error_code=error_code,
            customer_id=self.customer_id,
            model=self.model,
            usage=self.usage,
            cost_usd=cost_usd(self.model, *self.requests)
            + self.unmetered_attempts * attempt_cost_usd(self.model),
            unmetered_attempts=self.unmetered_attempts,
            latency_ms=round((time.perf_counter() - self.started) * 1000),
            tool_calls=self.tool_calls,
            turns=self.turns,
        )


async def run_triage(
    client: AsyncAnthropic,
    inquiry: Inquiry,
    *,
    model: str,
    directory: Directory,
    max_turns: int = MAX_TURNS,
) -> TriageOutcome:
    # An unpriced model must fail before it costs anything.
    cost_usd(model, TokenUsage())
    email = inquiry.customer_email
    customer = directory.find_customer_by_email(email) if email else None
    run = _Run(model, customer.id if customer else None)
    context = ToolContext(directory, email)
    messages: list[MessageParam] = [{"role": "user", "content": build_user_message(inquiry)}]

    while run.turns < max_turns:
        run.turns += 1
        try:
            response = await client.messages.create(
                model=model,
                max_tokens=MAX_TOKENS,
                system=SYSTEM,
                tools=TOOLS,
                messages=messages,
                output_config=OUTPUT_CONFIG,
            )
        except anthropic.APITimeoutError as error:
            run.unmetered_attempts += 1
            return _failed(run, "timeout", error)
        except anthropic.RateLimitError as error:
            return _failed(run, "rate_limited", error)
        except anthropic.APIStatusError as error:  # refused with a status: not billed
            return _failed(run, "api_error", error)
        except anthropic.APIError as error:
            run.unmetered_attempts += 1
            return _failed(run, "api_error", error)
        except Exception as error:  # a response the SDK cannot read, such as one not in JSON
            run.unmetered_attempts += 1
            return _failed(run, "invalid_output", error)

        # The SDK does not validate responses: any field may be missing or of another type.
        try:
            run.requests.append(_token_usage(response.usage))
            run.usage += run.requests[-1]
        except Exception as error:
            run.unmetered_attempts += 1
            return _failed(run, "invalid_output", error)
        try:
            outcome = _read_turn(run, response, context, messages, max_turns)
        except Exception as error:
            return _failed(run, "invalid_output", error)
        if outcome:
            return outcome

    return run.finish(error_code="too_many_turns")


def _read_turn(
    run: _Run,
    response: Message,
    context: ToolContext,
    messages: list[MessageParam],
    max_turns: int,
) -> TriageOutcome | None:
    """The outcome, or None after adding the tool results for another turn."""
    # Tool calls in a turn that stopped for any other reason may be cut off: never run them.
    match response.stop_reason:
        case "tool_use":
            pass
        case "end_turn":
            result = _parse_result(response)
            return run.finish(result, None if result else "invalid_output")
        case "refusal":
            return run.finish(error_code="refusal")
        case "max_tokens":
            return run.finish(error_code="max_tokens")
        case "schema_enforcement_failed":
            return run.finish(error_code="schema_failed")
        case _:
            return run.finish(error_code="invalid_output")

    calls = [block for block in response.content if block.type == "tool_use"]
    if not calls:
        return run.finish(error_code="invalid_output")
    if run.turns == max_turns:
        return run.finish(error_code="too_many_turns")  # nothing could carry the results

    tool_results: list[ToolResultBlockParam] = []
    for call in calls:
        output = execute_tool(call.name, call.input, context)
        run.tool_calls.append(
            ToolCallRecord(
                name=call.name,
                input=_as_record_input(call.input),
                is_error=output.is_error,
            )
        )
        tool_results.append(
            {
                "type": "tool_result",
                "tool_use_id": call.id,
                "content": output.content,
                "is_error": output.is_error,
            }
        )
    # The content goes back unmodified: thinking blocks carry a signature the API checks.
    messages.append({"role": "assistant", "content": response.content})
    messages.append({"role": "user", "content": tool_results})
    return None


def _failed(run: _Run, error_code: ErrorCode, error: Exception) -> TriageOutcome:
    # Only the type: messages can quote the request or the response.
    logger.warning("Triage API call failed: %s", type(error).__name__)
    return run.finish(error_code=error_code)
