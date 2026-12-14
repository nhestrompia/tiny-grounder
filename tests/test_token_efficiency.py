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


def canonical_tool_dump(tools) -> str:
    return json.dumps([
        {"name": tool.name, "description": tool.description, "inputSchema": tool.inputSchema}
        for tool in tools
    ], ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"


def test_mcp_tool_schema_dump_is_byte_identical_to_main() -> None:
    from pathlib import Path

    core = make_core()
    mcp, pool = build_mcp(core, profile="full")
    try:
        tools = asyncio.run(mcp.list_tools())
    finally:
        pool.shutdown()
    expected = Path("tests/fixtures/mcp_tool_schema_main.json").read_text(encoding="utf-8")
    assert canonical_tool_dump(tools) == expected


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
    assert read_rows_schema["properties"]["linked"]["description"] == "linked='text' also checks each row's linked page for that text"
    done_schema = next(tool.inputSchema for tool in tools if tool.name == "done")
    properties = done_schema["properties"]
    assert list(properties) == ["result", "check"]
    assert properties["check"] == {"type": "boolean"}
    assert done_schema["required"] == ["result"]
    assert properties["result"]["description"] == "Tagged outcome: answered, completed, blocked, or not_found."
    assert "default" not in properties["result"]
    assert 'result={"answered": value}' in INSTRUCTIONS
    assert "the host may prefix its name" in INSTRUCTIONS
    assert "tiny-grounder.done" not in INSTRUCTIONS and "mcp__ui__done" not in INSTRUCTIONS
    act_schema = next(tool.inputSchema for tool in tools if tool.name == "act")
    act_properties = act_schema["properties"]
    assert "action" in act_properties and "actions" in act_properties
    assert "action" not in act_schema.get("required", []) and "actions" not in act_schema.get("required", [])
    action = act_properties["action"]
    actions = act_properties["actions"]
    assert action["type"] == "object" and action["required"] == ["op"]
    assert actions["type"] == "array" and actions["minItems"] == 1 and actions["maxItems"] == 16
    ops = action["properties"]["op"]["enum"]
    assert action["properties"]["op"]["type"] == "string"
    assert actions["items"]["properties"]["op"]["enum"] == ops
    assert "click" in ops and "click_at" not in ops and "menu" not in ops
    assert "x" not in action["properties"] and "path" not in action["properties"]
    field_properties = action["properties"]["fields"]["items"]["properties"]
    assert {"ref", "name", "text", "value"} <= set(field_properties)

    def walk(node, path="schema", *, root: bool = False):
        if isinstance(node, dict):
            assert "anyOf" not in node and "oneOf" not in node and "allOf" not in node, f"combinator at {path}"
            assert not isinstance(node.get("type"), list), f"list-valued type at {path}"
            if "enum" in node:
                assert node.get("type") == "string", f"enum without scalar string type at {path}"
            if "properties" in node:
                assert node.get("type") == "object", f"properties without object type at {path}"
            if node.get("type") == "object" and not root:
                assert node.get("properties"), f"object without properties at {path}"
            for key, value in node.items():
                walk(value, f"{path}.{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{path}[{index}]")

    def assert_compatible(schemas):
        for name, schema in schemas:
            assert schema.get("type") == "object", f"root type missing for {name}"
            walk(schema, name, root=True)

    assert_compatible([(tool.name, tool.inputSchema) for tool in tools])

    compat_core = make_core()
    compat_mcp, compat_pool = build_mcp(compat_core, profile="full", compat_v1=True)
    try:
        compat_tools = asyncio.run(compat_mcp.list_tools())
    finally:
        compat_pool.shutdown()
    assert "surfaces" in {tool.name for tool in compat_tools}
    assert_compatible([(tool.name, tool.inputSchema) for tool in compat_tools])


def test_compact_open_keeps_one_next_hint_at_envelope_level() -> None:
    core = make_core()
    state = SimpleNamespace(id="web-1", revision=3)
    envelope = core._open_envelope(state, verbose_open_data(), "compact")
    example = {"tool": "read_rows", "arguments": {"collection": "Orders", "columns": ["Order #"]}}
    assert envelope["next"] == example
    assert "next_call" not in envelope["data"]
    assert "read_rows_example" not in (envelope["data"].get("collection") or {})
    assert envelope["data"]["first_relevant_row"] == {"key": "row-0", "cells": {"Order #": "000000001", "Total": 41.99, "Status": "complete"}}
    handles = envelope["data"]["handles"]
    assert [item["handle"] for item in handles["collections"]] == ["C2"]
    duplicated = json.loads(json.dumps(envelope))
    duplicated["data"]["next_call"] = example
    duplicated["data"]["collection"]["read_rows_example"] = example
    assert compact_json_size(envelope) <= compact_json_size(duplicated) - compact_json_size(example) * 2


def test_enabled_click_at_policy_still_does_not_advertise_web_coordinate_action() -> None:
    core = GrounderCore([DummyAdapter()], safety_policy=dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True))
    mcp, pool = build_mcp(core, profile="full")
    try:
        tools = asyncio.run(mcp.list_tools())
    finally:
        pool.shutdown()
    action = next(tool.inputSchema for tool in tools if tool.name == "act")["properties"]["action"]
    assert "click_at" not in action["properties"]["op"]["enum"]
    assert "x" not in action["properties"] and "y" not in action["properties"]


def test_act_missing_and_conflicting_inputs_include_retry_recovery() -> None:
    core = make_core()
    mcp, pool = build_mcp(core, profile="full")
    try:
        missing_result = asyncio.run(mcp.call_tool("act", {}))
        both_result = asyncio.run(mcp.call_tool("act", {"action": {"op": "back"}, "actions": [{"op": "back"}, {"op": "scroll"}]}))
    finally:
        pool.shutdown()

    envelopes = []
    for result in (missing_result, both_result):
        blocks = result[0] if isinstance(result, tuple) else result
        envelopes.append(json.loads(blocks[0].text))

    assert envelopes[0]["error"]["detail"] == "pass one action object or an actions batch"
    assert envelopes[1]["error"]["detail"] == "pass either action or actions, not both"
    for envelope in envelopes:
        assert envelope["surface"] == "" and envelope["revision"] == 0
        assert envelope["error"]["code"] == "invalid_argument"
        recovery = envelope["error"]["recovery"]
        assert recovery["dispatched"] is False
        single = recovery["retry"]["single"]
        batch = recovery["retry"]["batch"]
        assert single == {"tool": "act", "arguments": {"action": {"op": "click", "ref": "<ref from snapshot>"}}}
        assert batch == {"tool": "act", "arguments": {"actions": [{"op": "click", "ref": "<ref from snapshot>"}]}}
        assert "operations" in envelope["error"]["valid_options"]


def test_compact_open_receipt_preserves_collection_coverage_truth_from_snapshot_shape():
    from grounder.records import Cell, Collection, Row
    from grounder.records import Page
    from grounder_tool.server.refs import SurfaceState
    from grounder_tool.server.snapshot import collection_snapshot
    from grounder_tool.server.receipts import compact_open_receipt

    collection = Collection(
        id="c1", kind="table", label="Orders",
        columns=[{"id": "name", "label": "Name"}],
        rows=[Row("r1", cells=[Cell("name", "Alpha")])],
        coverage={"seen": 1, "total": 8, "complete": False, "state": "loaded"},
    )
    page = Page("p", "https://example.test", "test", "Orders", [800, 600], [800, 600], [], [collection])
    snap = collection_snapshot(SurfaceState("web-1", "web", "web"), page, collection, "Orders")
    out = compact_open_receipt({"status": "arrived", "identity": {}, "post_state": {}, "collection": snap})
    assert out["collection"]["state"] == "loaded"
    assert out["collection"]["visible"] == 1
    assert out["collection"]["total"] == 8
    assert out["collection"]["complete"] is False


def test_open_next_call_uses_visible_count_and_omits_traverse_for_complete_collection():
    from grounder_tool.server.snapshot_first import SnapshotOperationsMixin

    collection = {
        "name": "Files", "visible": 2,
        "coverage": {"seen": 2, "total": 2, "complete": True},
        "fields": ["Name"],
    }
    call = SnapshotOperationsMixin._open_next_call("arrived", None, None, collection)
    assert call["tool"] == "read_rows"
    assert "scope" not in call["arguments"]

    collection["coverage"] = {"seen": 2, "total": 8, "complete": False}
    call = SnapshotOperationsMixin._open_next_call("arrived", None, None, collection)
    assert call["arguments"]["scope"] == "traverse"
