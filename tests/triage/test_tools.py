import json
from typing import Any, cast

import pytest

from ai_desk.triage.directory import FixtureDirectory
from ai_desk.triage.tools import TOOLS, ToolContext, execute_tool

CUSTOMER_A = "odile.harrant@example.com"
CUSTOMER_B = "tobin.ashgrove@example.com"


def run(name: str, tool_input: object, email: str | None = CUSTOMER_A) -> tuple[Any, bool]:
    output = execute_tool(name, tool_input, ToolContext(FixtureDirectory(), email))
    return json.loads(output.content), output.is_error


def test_tool_definitions_are_strict_and_ordered() -> None:
    assert [tool["name"] for tool in TOOLS] == ["get_customer_context", "get_service_info"]
    for tool in TOOLS:
        schema = cast("dict[str, Any]", tool["input_schema"])
        assert tool.get("strict") is True
        assert schema["additionalProperties"] is False
        assert schema["required"] == list(schema["properties"])
        assert tool.get("description")
    assert cast("dict[str, Any]", TOOLS[0]["input_schema"])["properties"] == {}


def test_customer_context_without_contact_details() -> None:
    content, is_error = run("get_customer_context", {})

    assert is_error is False
    assert content["found"] is True
    assert content["customer"] == {"id": "cus_002", "name": "Odile Harrant"}
    [job] = content["open_jobs"]
    assert job["id"] == "job_002"
    assert "customer_id" not in job


@pytest.mark.parametrize("email", [None, "nobody@example.com"])
def test_customer_context_not_found_is_not_an_error(email: str | None) -> None:
    assert run("get_customer_context", {}, email) == ({"found": False}, False)


@pytest.mark.parametrize(
    "tool_input",
    [
        {},
        {"email": CUSTOMER_B},
        {"customer_id": "cus_003"},
        {"customer_email": CUSTOMER_B},
        {"category": "appliance_repair"},
        "cus_003",
        None,
    ],
)
@pytest.mark.parametrize(
    "name",
    [
        "get_customer_context",
        "get_service_info",
        "lookup_customer",
        "list_open_jobs",
        "cancel_job",
    ],
)
def test_no_call_reaches_another_customer(name: str, tool_input: object) -> None:
    output = execute_tool(name, tool_input, ToolContext(FixtureDirectory(), CUSTOMER_A))

    for private in ("cus_003", "Tobin", "job_004", "Washing machine"):
        assert private not in output.content


def test_get_service_info() -> None:
    content, is_error = run("get_service_info", {"category": "plumbing"})

    assert is_error is False
    assert content["found"] is True
    assert content["service"]["category"] == "plumbing"
    assert content["service"]["next_available_slot"]


@pytest.mark.parametrize(
    ("name", "tool_input"),
    [
        ("get_customer_context", {"customer_id": "cus_002"}),
        ("get_customer_context", {"email": CUSTOMER_A}),
        ("get_customer_context", None),
        ("get_service_info", {}),
        ("get_service_info", {"category": "billing"}),
        ("get_service_info", {"category": 7}),
        ("get_service_info", {"category": "plumbing", "extra": 1}),
        ("get_service_info", "plumbing"),
    ],
)
def test_invalid_input_is_an_error(name: str, tool_input: object) -> None:
    content, is_error = run(name, tool_input)

    assert is_error is True
    assert content == {"error": f"Invalid input for {name}."}


def test_unknown_tool_is_an_error_and_is_not_echoed() -> None:
    assert run("cancel_job", {"job_id": "job_001"}) == ({"error": "Unknown tool."}, True)
