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
    assert advertised < 3_450
    read_rows_schema = next(tool.inputSchema for tool in tools if tool.name == "read_rows")
    assert compact_json_size(read_rows_schema) < 850
    assert "title" not in json.dumps(read_rows_schema)
    done_schema = next(tool.inputSchema for tool in tools if tool.name == "done")
    properties = done_schema["properties"]
    assert properties["result"]["description"] == "Tagged outcome: answered, completed, blocked, or not_found."
    assert properties["answer"]["description"] == "Legacy raw answer. Omit result."
    assert "default" not in properties["result"] and "default" not in properties["answer"]
    assert 'tiny-grounder.done(result={"answered": value})' in INSTRUCTIONS
    assert "mcp__ui__done" in INSTRUCTIONS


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
