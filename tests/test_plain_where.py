"""Plain-string read_rows filter compatibility."""

from __future__ import annotations

import asyncio
import json

import pytest

from grounder.records import Cell, Collection, Page, Row
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.mcp_app import build_mcp


class StaticAdapter:
    name = "static"
    capabilities = {"extract": True}
    capability_notes = {}

    def __init__(self, page: Page) -> None:
        self.page = page

    def list_surfaces(self):
        return [{"id": "s", "kind": "web", "title": self.page.title, "active": True}]

    def extract(self, surface):
        return self.page

    def close(self):
        pass


def rows_page() -> Page:
    rows = [
        Row("r1", cells=[Cell("name", "Alpha and Beta"), Cell("price", "10", 10)]),
        Row("r2", cells=[Cell("name", "Beta"), Cell("price", "20", 20)]),
        Row("r3", cells=[Cell("name", "Gamma"), Cell("price", "30", 30)]),
    ]
    collection = Collection(
        "items", "table", "Items", [{"id": "name", "label": "Name"}, {"id": "price", "label": "Price"}],
        rows, {"seen": 3, "total": 3, "complete": True},
    )
    return Page("p", "http://example.test/items", "x", "Items", [800, 600], [800, 600], [], collections=[collection])


def core() -> GrounderCore:
    return GrounderCore(StaticAdapter(rows_page()))


@pytest.mark.parametrize(
    ("where", "expected"),
    [
        ("Name contains 'Alpha'", ["Alpha and Beta"]),
        ("Name = 'Beta'", ["Beta"]),
        ("Name contains Alpha", ["Alpha and Beta"]),
        ("Name = Beta and Price <= 20", ["Beta"]),
        ("Price >= 20", ["Beta", "Gamma"]),
        ("Price > 20", ["Gamma"]),
        ("Price < 20", ["Alpha and Beta"]),
        ("Price <= 20", ["Alpha and Beta", "Beta"]),
        ("Price != 20", ["Alpha and Beta", "Gamma"]),
    ],
)
def test_read_rows_accepts_simple_plain_string_where(where: str, expected: list[str]):
    instance = core()
    try:
        out = instance.read_rows("Items", columns=["Name"], where=where)
        assert "error" not in out, out
        assert [row[0] for row in out["data"]["rows"]] == expected
        note = out["data"]["interpreted_as"][0]
        assert note["field"] == "where"
        assert note["given"] == where
        assert note["reason"] == "plain string filters joined by AND"
    finally:
        instance.close()


def test_plain_string_where_handles_and_inside_quoted_values():
    instance = core()
    try:
        out = instance.read_rows(
            "Items",
            columns=["Name"],
            where="Name contains 'Alpha and Beta' AND Price <= 20",
        )
        assert "error" not in out, out
        assert out["data"]["rows"] == [["Alpha and Beta"]]
        translated = out["data"]["interpreted_as"][0]["interpreted_as"]
        assert translated == [
            {"column": "Name", "op": "contains", "value": "Alpha and Beta"},
            {"column": "Price", "op": "le", "value": 20},
        ]
    finally:
        instance.close()


def test_plain_string_where_passes_mcp_input_validation():
    instance = core()
    mcp, pool = build_mcp(instance, profile="full")
    try:
        result = asyncio.run(mcp.call_tool("read_rows", {
            "collection": "Items",
            "columns": ["Name"],
            "where": "Name contains 'Alpha'",
        }))
    finally:
        pool.shutdown()
        instance.close()
    blocks = result[0] if isinstance(result, tuple) else result
    envelope = json.loads(blocks[0].text)
    assert "error" not in envelope, envelope
    assert envelope["data"]["rows"] == [["Alpha and Beta"]]


@pytest.mark.parametrize(
    "where",
    [
        "Name contains 'A' or Price > 10",
        "(Name contains 'A')",
        "Name not contains 'A'",
        "length(Name) >= 4",
        "Price > Beta",
    ],
)
def test_plain_string_where_rejects_unsupported_constructs_with_structured_shape(where: str):
    instance = core()
    try:
        out = instance.read_rows("Items", columns=["Name"], where=where)
        assert out["error"]["code"] == "invalid_argument"
        assert "unsupported plain-text where" in out["error"]["detail"]
        assert "'op': 'contains'" in out["error"]["detail"]
        assert len(out["error"]["detail"]) < 160
    finally:
        instance.close()
