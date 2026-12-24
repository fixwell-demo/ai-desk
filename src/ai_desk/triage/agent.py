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

# Thinking tokens count toward this.
MAX_TOKENS = 4096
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
    cost_usd: Decimal
    latency_ms: int
    tool_calls: list[ToolCallRecord]
    turns: int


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
        self.tool_calls: list[ToolCallRecord] = []
        self.turns = 0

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
            cost_usd=cost_usd(self.model, self.usage),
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
    max_turns: int = 4,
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
            return _failed(run, "timeout", error)
        except anthropic.RateLimitError as error:
            return _failed(run, "rate_limited", error)
        except anthropic.APIError as error:
            return _failed(run, "api_error", error)
        except ValueError as error:  # a response body that is not JSON
            return _failed(run, "invalid_output", error)
        # A body that is not labelled as JSON comes back from the SDK as a plain string.
        if not isinstance(response, Message):  # pyright: ignore[reportUnnecessaryIsInstance]
            return run.finish(error_code="invalid_output")
        run.usage += _token_usage(response.usage)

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
            break  # no request is left to carry the results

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

    return run.finish(error_code="too_many_turns")


def _failed(run: _Run, error_code: ErrorCode, error: Exception) -> TriageOutcome:
    # Only the type: messages can quote the request or the response.
    logger.warning("Triage API call failed: %s", type(error).__name__)
    return run.finish(error_code=error_code)
