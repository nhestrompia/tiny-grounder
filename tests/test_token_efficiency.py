"""Regression tests for model-facing token reductions."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from types import SimpleNamespace
from typing import Any

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.mcp_app import INSTRUCTIONS, build_mcp
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.web import WEB_CAPABILITIES


class DummyAdapter:
    name = "web"
    capabilities = dict(WEB_CAPABILITIES)
    capability_notes = {}

    def list_surfaces(self):
        return []

    def close(self):
        return None

    def extract(self):
        raise NotImplementedError


def compact_json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def make_core() -> GrounderCore:
    return GrounderCore([DummyAdapter()])


def verbose_open_data() -> dict[str, Any]:
    example = {"tool": "read_rows", "arguments": {"collection": "Orders", "columns": ["Order #"]}}
    return {
        "status": "arrived",
        "identity": {"url": "http://fixture.test/orders", "title": "Orders"},
        "collection": {
            "handle": "C1",
            "name": "Orders",
            "kind": "table",
            "state": "loaded",
            "ready": True,
            "visible": 10,
            "total": 37,
            "complete": False,
            "fields": [{"id": "order", "label": "Order #"}],
            "sample_refs": [],
            "read_rows_example": example,
        },
        "post_state": {
            "collections": [
                {"handle": "C1", "id": "orders-table", "title": "Orders", "kind": "table", "state": "loaded", "rows_visible": 10},
                {"handle": "C2", "id": "filters", "title": "Filters", "kind": "form", "state": "loaded", "rows_visible": 1},
            ],
            "navigation": [{"label": "Orders", "ref": "web-1:r3:e2", "kind": "link"}],
            "controls": [{"label": "Search", "ref": "web-1:r3:e4", "role": "searchbox"}],
        },
        "first_relevant_row": {
            "key": "row-0",
            "cells": {"Order #": {"text": "000000001", "ref": "web-1:r3:e8"}, "Total": {"value": 41.99, "currency_symbol": "$"}, "Status": "complete", "Date": "2024-02-03"},
            "refs": {"order": "web-1:r3:e8"},
            "action_refs": ["web-1:r3:e9"],
        },
        "next_call": example,
    }


def test_mcp_tools_use_unstructured_text_results() -> None:
    core = make_core()
    mcp, pool = build_mcp(core, profile="full")
    try:
        tools = asyncio.run(mcp.list_tools())
    finally:
        pool.shutdown()
    assert {tool.name for tool in tools} == {"snapshot", "open", "find", "act", "read_rows", "run", "done", "screenshot"}
    assert all(tool.outputSchema is None for tool in tools)
    advertised = sum(
        len(tool.name)
        + len((tool.description or "").encode())
        + compact_json_size(tool.inputSchema)
        + compact_json_size(tool.outputSchema)
        for tool in tools
    )
    assert advertised < 4_300
    read_rows_schema = next(tool.inputSchema for tool in tools if tool.name == "read_rows")
    assert compact_json_size(read_rows_schema) < 900
    assert "title" not in json.dumps(read_rows_schema)
    done_schema = next(tool.inputSchema for tool in tools if tool.name == "done")
    properties = done_schema["properties"]
    assert list(properties) == ["result"]
    assert done_schema["required"] == ["result"]
    assert properties["result"]["description"] == "Tagged outcome: answered, completed, blocked, or not_found."
    assert "default" not in properties["result"]
    assert 'result={"answered": value}' in INSTRUCTIONS
    assert "the host may prefix its name" in INSTRUCTIONS
    assert "tiny-grounder.done" not in INSTRUCTIONS and "mcp__ui__done" not in INSTRUCTIONS
    act_schema = next(tool.inputSchema for tool in tools if tool.name == "act")
    action = act_schema["properties"]["action"]
    assert "anyOf" not in act_schema and "oneOf" not in act_schema
    object_branch, array_branch = action["anyOf"]
    assert object_branch["type"] == "object" and array_branch["type"] == "array"
    assert array_branch["maxItems"] == 16 and array_branch["minItems"] == 1
    ops = object_branch["properties"]["op"]["enum"]
    assert object_branch["properties"]["op"]["type"] == "string"
    assert "click" in ops and "click_at" not in ops and "menu" not in ops
    assert "x" not in object_branch["properties"] and "path" not in object_branch["properties"]
    assert array_branch["items"]["properties"]["op"] == {"type": "string"}

    def walk(node, path="schema"):
        if isinstance(node, dict):
            assert not isinstance(node.get("type"), list), f"list-valued type at {path}"
            if "enum" in node:
                assert node.get("type") == "string", f"enum without scalar string type at {path}"
            for key, value in node.items():
                walk(value, f"{path}.{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{path}[{index}]")

    for tool in tools:
        assert "anyOf" not in tool.inputSchema and "oneOf" not in tool.inputSchema
        walk(tool.inputSchema, tool.name)


def test_compact_open_keeps_one_next_hint_at_envelope_level() -> None:
    core = make_core()
    state = SimpleNamespace(id="web-1", revision=3)
    envelope = core._open_envelope(state, verbose_open_data(), "compact")
    example = {"tool": "read_rows", "arguments": {"collection": "Orders", "columns": ["Order #"]}}
    assert envelope["next"] == example
    assert "next_call" not in envelope["data"]
    assert "read_rows_example" not in (envelope["data"].get("collection") or {})
    assert envelope["data"]["first_relevant_row"] == {"key": "row-0", "cells": {"Order #": "000000001", "Total": "$41.99", "Status": "complete"}}
    handles = envelope["data"]["handles"]
    assert [item["handle"] for item in handles["collections"]] == ["C2"]
    duplicated = json.loads(json.dumps(envelope))
    duplicated["data"]["next_call"] = example
    duplicated["data"]["collection"]["read_rows_example"] = example
    assert compact_json_size(envelope) <= compact_json_size(duplicated) - compact_json_size(example) * 2


def test_enabled_click_at_policy_advertises_coordinate_action() -> None:
    core = GrounderCore([DummyAdapter()], safety_policy=dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True))
    mcp, pool = build_mcp(core, profile="full")
    try:
        tools = asyncio.run(mcp.list_tools())
    finally:
        pool.shutdown()
    action = next(tool.inputSchema for tool in tools if tool.name == "act")["properties"]["action"]
    object_branch = action["anyOf"][0]
    assert "click_at" in object_branch["properties"]["op"]["enum"]
    assert {"x", "y"} <= set(object_branch["properties"])
