"""Regression tests for model-facing token reductions."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.mcp_app import INSTRUCTIONS, build_mcp


class DummyAdapter:
    name = "web"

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
    assert {tool.name for tool in tools} == {"snapshot", "open", "find", "act", "read_rows", "run", "done"}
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
    assert compact_json_size(read_rows_schema) < 760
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
    assert action["maxItems"] == 16 and action["minItems"] == 1
    assert set(action["type"]) == {"object", "array"}
    assert "click" in action["properties"]["op"]["enum"]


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
