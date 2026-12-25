"""The published schemas against the models that enforce them."""

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from ai_desk.approvals.schemas import Decision, InquiryCreated, IntakeResponse, Item
from ai_desk.runs.schemas import Runs

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"
MODELS: dict[str, type[BaseModel]] = {
    "inquiry.created.json": InquiryCreated,
    "ai-desk.triage.response.json": IntakeResponse,
    "ai-desk.approval.item.json": Item,
    "ai-desk.approval.decision.json": Decision,
}
RUNS_SCHEMA = "runs.schema.json"


def shape(node: dict[str, Any], root: dict[str, Any], path: str = "") -> dict[str, Any]:
    """Required names, property names and allowed values, by path."""
    if "$ref" in node:
        node = root["$defs"][node["$ref"].rsplit("/", 1)[1]]
    found: dict[str, Any] = {}
    if choices := node.get("anyOf"):
        for choice in choices:
            if choice.get("type") != "null":
                found |= shape(choice, root, path)
        return found
    values = node.get("enum", [node["const"]] if "const" in node else None)
    if values is not None:
        found[f"{path} values"] = sorted(str(v) for v in values if v is not None)
    if "properties" in node:
        found[f"{path} properties"] = sorted(node["properties"])
        found[f"{path} required"] = sorted(node.get("required", []))
        for name, child in node["properties"].items():
            found |= shape(child, root, f"{path}/{name}")
    if "items" in node:
        found |= shape(node["items"], root, f"{path}[]")
    return found


@pytest.mark.parametrize("name", list(MODELS))
def test_schema_agrees_with_the_model(name: str) -> None:
    published = json.loads((CONTRACTS / name).read_text(encoding="utf-8"))
    model = MODELS[name].model_json_schema()

    assert published["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert published["$id"].endswith(f"/contracts/{name}")
    assert published["additionalProperties"] is False
    assert shape(published, published) == shape(model, model)


def test_the_runs_schema_agrees_with_the_model() -> None:
    """The hub's schema, which lets a project add fields and leave the slug out: we do neither."""
    published = json.loads((CONTRACTS / RUNS_SCHEMA).read_text(encoding="utf-8"))
    model = Runs.model_json_schema()
    ours, theirs = shape(model, model), shape(published, published)

    assert theirs.pop(" required") == ["runs"]
    assert ours.pop(" required") == ["runs", "skill"]
    assert ours == theirs


def test_every_schema_is_checked() -> None:
    checked = sorted([*MODELS, RUNS_SCHEMA])
    assert sorted(path.name for path in CONTRACTS.glob("*.json")) == checked
    assert (CONTRACTS / "README.md").is_file()
