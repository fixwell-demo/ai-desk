"""The read-only tools offered to the model. Tool input comes from the model: validate it."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from anthropic.types import ToolParam
from pydantic import BaseModel, ConfigDict, ValidationError

from ai_desk.triage.directory import Directory

ServiceCategory = Literal["plumbing", "electrical", "cleaning", "appliance_repair"]


@dataclass(frozen=True)
class ToolOutput:
    content: str
    is_error: bool = False


@dataclass(frozen=True)
class ToolContext:
    """What the tools may act on. Set by the server from the inquiry, never by the model."""

    directory: Directory
    customer_email: str | None


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _NoArguments(_Input):
    pass


class _GetServiceInfo(_Input):
    category: ServiceCategory


def _tool(name: str, description: str, properties: dict[str, object]) -> ToolParam:
    return {
        "name": name,
        "description": description,
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
    }


# The order is part of the cached prompt prefix: keep it fixed.
TOOLS: list[ToolParam] = [
    _tool(
        "get_customer_context",
        "Get the existing customer who owns the email address given with this inquiry, and "
        "their unfinished jobs. Use it when the inquiry gives an email. It takes no arguments.",
        {},
    ),
    _tool(
        "get_service_info",
        "Get the call-out fee, typical price range and next available slot of a service. Use "
        "it before mentioning any price or time.",
        {
            "category": {
                "type": "string",
                "enum": ["plumbing", "electrical", "cleaning", "appliance_repair"],
            }
        },
    ),
]


# No argument selects the customer: otherwise text in an inquiry could talk the model into
# reading someone else's jobs.
def _get_customer_context(tool_input: object, context: ToolContext) -> object:
    _NoArguments.model_validate(tool_input)
    if context.customer_email is None:
        return {"found": False}
    customer = context.directory.find_customer_by_email(context.customer_email)
    if customer is None:
        return {"found": False}
    jobs = context.directory.open_jobs_for(customer.id)
    return {
        "found": True,
        # Triage needs no contact details, and what the model never sees it cannot repeat.
        "customer": customer.model_dump(include={"id", "name"}),
        "open_jobs": [job.model_dump(mode="json", exclude={"customer_id"}) for job in jobs],
    }


def _get_service_info(tool_input: object, context: ToolContext) -> object:
    category = _GetServiceInfo.model_validate(tool_input).category
    info = context.directory.service_info(category)
    if info is None:
        return {"found": False}
    return {"found": True, "service": info.model_dump()}


_HANDLERS: dict[str, Callable[[object, ToolContext], object]] = {
    "get_customer_context": _get_customer_context,
    "get_service_info": _get_service_info,
}


def execute_tool(name: str, tool_input: object, context: ToolContext) -> ToolOutput:
    handler = _HANDLERS.get(name)
    if handler is None:
        return ToolOutput(json.dumps({"error": "Unknown tool."}), is_error=True)
    try:
        result = handler(tool_input, context)
    except ValidationError:
        return ToolOutput(json.dumps({"error": f"Invalid input for {name}."}), is_error=True)
    return ToolOutput(json.dumps(result))
