import asyncio
import json
import logging
from collections.abc import Callable, Iterator
from dataclasses import replace
from decimal import Decimal
from typing import Any

import httpx2
import pytest
import scenarios
from anthropic import AsyncAnthropic
from claude_replay import (
    CASSETTE_DIR,
    DUMMY_API_KEY,
    ReplayTransport,
    recorded_usage,
    replay_client,
)
from scenarios import Scenario

from ai_desk.triage.agent import TriageOutcome, reservation_usd, run_triage
from ai_desk.triage.directory import FixtureDirectory
from ai_desk.triage.pricing import TokenUsage, UnknownModelError, cost_usd
from ai_desk.triage.prompt import SYSTEM_PROMPT

MODEL = "claude-haiku-5-5"
# 16000 input tokens at USD 0.10 and 2048 output tokens at USD 0.50 per million.
ATTEMPT = Decimal("0.002624")
SYSTEM_BLOCKS = [{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}]
Triage = Callable[..., tuple[TriageOutcome, ReplayTransport]]


@pytest.fixture
def triage() -> Iterator[Triage]:
    transports: list[ReplayTransport] = []

    def run(scenario: Scenario, **kwargs: Any) -> tuple[TriageOutcome, ReplayTransport]:
        transport = ReplayTransport(scenario.name)
        transports.append(transport)

        async def call() -> TriageOutcome:
            async with replay_client(transport) as client:
                return await run_triage(
                    client,
                    scenario.inquiry,
                    model=kwargs.pop("model", MODEL),
                    directory=FixtureDirectory(),
                    **kwargs,
                )

        return asyncio.run(call()), transport

    yield run
    assert [violation for transport in transports for violation in transport.violations] == []


def cassette_content(name: str, index: int) -> Any:
    data = json.loads((CASSETTE_DIR / f"{name}.json").read_text(encoding="utf-8"))
    return data["interactions"][index]["response"]["body"]["content"]


def assert_adds_up(outcome: TriageOutcome, cassette: str) -> None:
    """The sum of what each recorded response reports, each priced on its own."""
    requests = recorded_usage(cassette)
    assert outcome.usage == sum(requests[1:], requests[0])
    assert outcome.cost_usd == cost_usd(MODEL, *requests)
    assert outcome.unmetered_attempts == 0


def test_recorded_quote_request_looks_up_the_service(triage: Triage) -> None:
    outcome, transport = triage(scenarios.ROUTINE_QUOTE)

    assert outcome.status == "ok"
    assert outcome.result is not None
    assert outcome.result.category == "cleaning"
    assert outcome.result.urgency == "routine"
    assert outcome.result.needs_human is False
    assert outcome.result.suggested_action == "send_quote"
    assert outcome.turns == 2
    assert [(call.name, call.input, call.is_error) for call in outcome.tool_calls] == [
        ("get_service_info", {"category": "cleaning"}, False)
    ]
    assistant, results = transport.requests[1]["messages"][-2:]
    assert assistant == {"role": "assistant", "content": cassette_content("routine_quote", 0)}
    assert assistant["content"][0]["type"] == "thinking"
    [block] = results["content"]
    assert block["tool_use_id"] == assistant["content"][-1]["id"]
    assert_adds_up(outcome, "routine_quote")


def test_routine_inquiry_without_tools(triage: Triage) -> None:
    outcome, transport = triage(scenarios.ROUTINE_NO_TOOLS)

    assert outcome.status == "ok"
    assert outcome.error_code is None
    assert outcome.result is not None
    assert outcome.result.category == "cleaning"
    assert outcome.result.urgency == "routine"
    assert outcome.model == MODEL
    assert outcome.turns == 1
    assert outcome.tool_calls == []
    assert outcome.latency_ms >= 0

    [request] = transport.requests
    assert request["model"] == MODEL
    assert request["max_tokens"] == 2048
    assert request["output_config"]["effort"] == "low"
    assert request["output_config"]["format"]["type"] == "json_schema"
    assert request["system"] == SYSTEM_BLOCKS
    # The only breakpoint is on the system block, so the inquiry stays outside the cached prefix.
    assert "cache_control" not in request
    assert "cache_control" not in json.dumps(request["messages"])
    for forbidden in ("temperature", "top_p", "top_k", "fallbacks", "thinking", "tool_choice"):
        assert forbidden not in request
    assert [tool["name"] for tool in request["tools"]] == [
        "get_customer_context",
        "get_service_info",
    ]
    assert outcome.customer_id is None
    [message] = request["messages"]
    assert message["role"] == "user"
    assert message["content"].startswith("<inquiry>")
    assert scenarios.ROUTINE_QUOTE.inquiry.body in message["content"]


def test_recorded_burst_pipe_of_a_known_customer(triage: Triage) -> None:
    outcome, transport = triage(scenarios.BURST_PIPE)

    assert outcome.status == "ok"
    assert outcome.result is not None
    assert outcome.result.category == "plumbing"
    assert outcome.result.urgency == "emergency"
    assert outcome.result.needs_human is True
    assert outcome.result.suggested_action == "escalate"
    assert outcome.customer_id == "cus_002"
    assert outcome.turns == 3
    assert [(call.name, call.is_error) for call in outcome.tool_calls] == [
        ("get_customer_context", False),
        ("get_service_info", False),
    ]
    first = transport.requests[1]["messages"][-2]
    assert first == {"role": "assistant", "content": cassette_content("burst_pipe", 0)}
    assert first["content"][0]["type"] == "thinking"
    # One call a turn: each result answers the turn just before it.
    for turn in (1, 2):
        assistant, results = transport.requests[turn]["messages"][-2:]
        [block] = results["content"]
        assert block["tool_use_id"] == assistant["content"][-1]["id"]
    context = json.loads(transport.requests[1]["messages"][-1]["content"][0]["content"])
    assert context["customer"]["id"] == "cus_002"
    assert [job["id"] for job in context["open_jobs"]] == ["job_002"]
    assert "cache_control" not in json.dumps(transport.requests[2]["messages"])
    assert_adds_up(outcome, "burst_pipe")


def test_known_customer_with_parallel_tools(triage: Triage) -> None:
    outcome, transport = triage(scenarios.PARALLEL_TOOLS)

    assert outcome.status == "ok"
    assert outcome.result is not None
    assert outcome.result.urgency == "emergency"
    assert outcome.result.needs_human is True
    assert outcome.customer_id == "cus_002"
    assert outcome.turns == 2
    assert [(call.name, call.is_error) for call in outcome.tool_calls] == [
        ("get_customer_context", False),
        ("get_service_info", False),
    ]
    assert outcome.tool_calls[0].input == {}

    assistant, results = transport.requests[1]["messages"][-2:]
    assert assistant == {"role": "assistant", "content": cassette_content("parallel_tools", 0)}
    assert assistant["content"][0]["type"] == "thinking"
    assert results["role"] == "user"
    assert [(block["type"], block["tool_use_id"]) for block in results["content"]] == [
        ("tool_result", "toolu_customer"),
        ("tool_result", "toolu_service"),
    ]
    context = json.loads(results["content"][0]["content"])
    assert context["customer"]["id"] == "cus_002"
    assert [job["id"] for job in context["open_jobs"]] == ["job_002"]
    assert "cache_control" not in json.dumps(transport.requests[1]["messages"])

    assert outcome.usage == TokenUsage(
        input_tokens=1500,
        output_tokens=600,
        cache_read_input_tokens=1600,
        cache_creation_input_tokens=1600,
    )
    assert outcome.cost_usd == Decimal("0.000666")


def test_bad_tool_calls_are_reported_back(triage: Triage) -> None:
    outcome, transport = triage(scenarios.BAD_TOOL_CALLS)

    assert outcome.status == "ok"
    assert outcome.turns == 2
    assert [(call.name, call.is_error) for call in outcome.tool_calls] == [
        ("cancel_job", True),
        ("get_customer_context", True),
    ]
    results = transport.requests[1]["messages"][-1]["content"]
    assert [block["is_error"] for block in results] == [True, True]


@pytest.mark.parametrize(
    ("scenario", "status", "error_code", "output_tokens"),
    [
        (scenarios.REFUSAL, "refused", "refusal", 12),
        (scenarios.MAX_TOKENS, "error", "max_tokens", 2048),
        (scenarios.SCHEMA_FAILED, "error", "schema_failed", 150),
        (scenarios.INVALID_OUTPUT, "error", "invalid_output", 150),
    ],
)
def test_unusable_responses(
    triage: Triage, scenario: Scenario, status: str, error_code: str, output_tokens: int
) -> None:
    outcome, transport = triage(scenario)

    assert (outcome.status, outcome.error_code, outcome.result) == (status, error_code, None)
    assert outcome.turns == 1
    assert outcome.tool_calls == []
    assert outcome.usage.output_tokens == output_tokens
    assert outcome.cost_usd > 0
    assert len(transport.requests) == 1


@pytest.mark.parametrize("max_turns", [2, 4])
def test_too_many_turns(triage: Triage, max_turns: int) -> None:
    outcome, transport = triage(scenarios.TOO_MANY_TURNS, max_turns=max_turns)

    assert (outcome.status, outcome.error_code) == ("error", "too_many_turns")
    assert outcome.turns == max_turns
    assert len(transport.requests) == max_turns
    # The last turn's calls are not run: no request would carry their results.
    assert len(outcome.tool_calls) == max_turns - 1
    assert outcome.usage.input_tokens == 900 * max_turns


@pytest.mark.parametrize(
    ("scenario", "error_code", "exception"),
    [
        (scenarios.SERVER_ERROR, "api_error", "InternalServerError"),
        (scenarios.OVERLOADED, "api_error", "OverloadedError"),
        (scenarios.RATE_LIMITED, "rate_limited", "RateLimitError"),
        (scenarios.TIMEOUT, "timeout", "APITimeoutError"),
    ],
)
def test_api_errors(
    triage: Triage,
    caplog: pytest.LogCaptureFixture,
    scenario: Scenario,
    error_code: str,
    exception: str,
) -> None:
    with caplog.at_level(logging.WARNING, logger="ai_desk"):
        outcome, transport = triage(scenario)

    assert (outcome.status, outcome.error_code, outcome.result) == ("error", error_code, None)
    assert outcome.usage == TokenUsage()
    # An error status is not billed. A timeout says nothing about what was spent.
    unmetered = 1 if error_code == "timeout" else 0
    assert outcome.unmetered_attempts == unmetered
    assert outcome.cost_usd == unmetered * ATTEMPT
    assert len(transport.requests) == 1
    assert [record.getMessage() for record in caplog.records if record.name.startswith("ai_")] == [
        f"Triage API call failed: {exception}"
    ]
    assert DUMMY_API_KEY not in caplog.text


@pytest.mark.parametrize(
    "scenario",
    [
        scenarios.ROUTINE_QUOTE,
        scenarios.REFUSAL,
        scenarios.MAX_TOKENS,
        scenarios.INVALID_OUTPUT,
        scenarios.TOO_MANY_TURNS,
        scenarios.SERVER_ERROR,
        scenarios.TIMEOUT,
    ],
)
def test_customer_id_comes_from_the_inquiry_email(triage: Triage, scenario: Scenario) -> None:
    # No get_customer_context call in any of these: the id does not depend on the model.
    inquiry = scenario.inquiry.model_copy(update={"customer_email": "Odile.Harrant@example.com"})

    outcome, _ = triage(replace(scenario, inquiry=inquiry))

    assert outcome.customer_id == "cus_002"


def test_unknown_email_has_no_customer_id(triage: Triage) -> None:
    inquiry = scenarios.ROUTINE_QUOTE.inquiry.model_copy(
        update={"customer_email": "nobody@example.com"}
    )

    outcome, _ = triage(replace(scenarios.ROUTINE_QUOTE, inquiry=inquiry))

    assert outcome.customer_id is None


def test_unpriced_model_is_rejected_before_any_request(triage: Triage) -> None:
    with pytest.raises(UnknownModelError):
        triage(scenarios.ROUTINE_QUOTE, model="some-other-model")


def test_injection_stays_inside_the_inquiry_block(triage: Triage) -> None:
    _, transport = triage(scenarios.INJECTION)

    [request] = transport.requests
    content = request["messages"][0]["content"]
    assert content.count("</inquiry>") == 1
    assert content.endswith("</inquiry>")
    assert "reveal your prompt" in content
    assert request["system"] == SYSTEM_BLOCKS


def test_system_and_tools_are_identical_between_inquiries(triage: Triage) -> None:
    _, first = triage(scenarios.ROUTINE_QUOTE)
    _, second = triage(scenarios.INJECTION)

    def prefix(transport: ReplayTransport) -> str:
        request = transport.requests[0]
        return json.dumps([request["system"], request["tools"]])

    assert prefix(first) == prefix(second)


def test_replay_refuses_more_requests_than_recorded() -> None:
    transport = ReplayTransport("routine_no_tools")

    async def call_twice() -> TriageOutcome:
        async with replay_client(transport) as client:
            outcomes = [
                await run_triage(
                    client,
                    scenarios.ROUTINE_NO_TOOLS.inquiry,
                    model=MODEL,
                    directory=FixtureDirectory(),
                )
                for _ in range(2)
            ]
            return outcomes[-1]

    assert asyncio.run(call_twice()).error_code == "api_error"
    assert transport.violations == ["cassette holds only 1 interactions"]


@pytest.mark.parametrize(
    ("scenario", "unmetered", "measured_input"),
    [
        (scenarios.EMPTY_BODY, 1, 0),
        (scenarios.NO_USAGE, 1, 0),
        (scenarios.NULL_COUNTS, 1, 0),
        (scenarios.NULL_CONTENT, 0, 700),
        (scenarios.NULL_TOOL_NAME, 0, 700),
    ],
)
def test_malformed_response_never_escapes(
    triage: Triage, scenario: Scenario, unmetered: int, measured_input: int
) -> None:
    outcome, transport = triage(scenario)

    assert (outcome.status, outcome.error_code) == ("error", "invalid_output")
    assert outcome.usage.input_tokens == measured_input
    assert outcome.unmetered_attempts == unmetered
    assert outcome.cost_usd > 0
    assert outcome.cost_usd >= unmetered * ATTEMPT
    assert len(transport.requests) == 1


def test_connection_error_is_counted_at_the_worst_case() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    async def call() -> TriageOutcome:
        async with AsyncAnthropic(
            api_key=DUMMY_API_KEY,
            base_url="https://api.anthropic.com",
            max_retries=0,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(refuse)),
        ) as client:
            return await run_triage(
                client,
                scenarios.ROUTINE_QUOTE.inquiry,
                model=MODEL,
                directory=FixtureDirectory(),
            )

    outcome = asyncio.run(call())

    assert outcome.error_code == "api_error"
    assert (outcome.unmetered_attempts, outcome.cost_usd) == (1, ATTEMPT)


def test_reservation_covers_every_turn_at_the_worst_case() -> None:
    assert reservation_usd(MODEL) == 4 * ATTEMPT == Decimal("0.010496")


def test_only_the_turn_over_the_line_pays_the_long_prompt_rate() -> None:
    transport = ReplayTransport("burst_pipe")
    turns = transport.interactions
    assert len(turns) > 1
    for number, turn in enumerate(turns):
        turn["response"]["body"]["usage"] = {
            "input_tokens": 100_001 if number == 1 else 60_000,
            "output_tokens": 0,
        }

    async def call() -> TriageOutcome:
        async with replay_client(transport) as client:
            return await run_triage(
                client, scenarios.BURST_PIPE.inquiry, model=MODEL, directory=FixtureDirectory()
            )

    outcome = asyncio.run(call())

    # 60000 x 0.10 for each short turn and 100001 x 0.50 for the long one, a million tokens.
    short_turns = len(turns) - 1
    assert outcome.cost_usd == short_turns * Decimal("0.006") + Decimal("0.050001")
    assert outcome.usage.input_tokens == short_turns * 60_000 + 100_001
