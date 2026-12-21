"""Offline coverage for desktop native column sort, cursor population-key resume and coverage honesty."""
from __future__ import annotations

from typing import ClassVar

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.core import GrounderCore
from grounder.extract.uia import page_from_tree


class SortingAdapter:
    """Scripted desktop-ish adapter: clicking the size header toggles the row order."""

    name = "uia"
    capabilities: ClassVar[dict[str, bool]] = {"extract": True, "click": True, "wait": True}
    capability_notes: ClassVar[dict[str, str]] = {}

    def __init__(self) -> None:
        self.sorted_desc = False
        self.clicks = 0

    def list_surfaces(self):
        return [{"id": "uia-1", "kind": "window", "title": "Explorer", "active": True}]

    def supported_operations(self):
        return sorted(self.capabilities)

    def open(self, target, disposition="current"):
        return "uia-1"

    def _rows(self) -> list[Row]:
        rows = [
            Row("a", key_quality="position", cells=[Cell("name", "a.txt"), Cell("size", "1 KB", 1.0, "KB")]),
            Row("b", key_quality="position", cells=[Cell("name", "b.txt"), Cell("size", "9 KB", 9.0, "KB")]),
            Row("c", key_quality="position", cells=[Cell("name", "c.txt"), Cell("size", "5 KB", 5.0, "KB")]),
        ]
        if self.sorted_desc:
            return [rows[1], rows[2], rows[0]]
        return rows

    def extract(self, surface):
        header = Element(7, "button", "Size", node_id="size-header", source="uia")
        collection = Collection(
            id="list-1",
            kind="list",
            label="Items View",
            columns=[
                {"id": "name", "label": "Name"},
                {"id": "size", "label": "Size", "ref": 7},
            ],
            rows=self._rows(),
            coverage={"seen": 3, "total": None, "complete": False},
            pager={"kind": "scroll", "next_ref": 0},
        )
        return Page("uia-1", "uia://x", "explorer", "Items", [800, 600], [800, 600], [header], collections=[collection])

    def body_text(self, surface):
        return ""

    def screenshot(self, surface):
        raise AssertionError("not used")

    def resolve(self, surface, node_id):
        return {"enabled": True, "modal_owner": True, "visible": True}

    def dispatch(self, surface, action, node_id=None):
        if node_id == "size-header" and action.get("op") == "click":
            self.clicks += 1
            self.sorted_desc = not self.sorted_desc
        return {"before": {}, "after": {}}

    def close(self):
        pass


def read_rows(core, **kwargs):
    kwargs.setdefault("detail", "full")
    return core.read_rows("Items View", surface="uia-1", **kwargs)


def test_desktop_native_sort_uses_header_click_and_reports_interpretation():
    core = GrounderCore(SortingAdapter())
    result = read_rows(core, scope="traverse", sort=[{"column": "size", "direction": "desc"}], limit=2)
    assert "error" not in result, result
    data = result["data"]
    rows = data.get("rows") or []
    assert rows, data
    # The header was clicked once and the top row is the largest file without a full scan.
    first = rows[0]
    assert "b.txt" in str(first)
    coverage = data.get("coverage") or {}
    assert coverage.get("stop_reason") == "native_sorted_prefix"
    assert coverage.get("complete") is False
    assert (coverage.get("native_sort") or {}).get("verified") is True
    assert "not fully scanned" in (coverage.get("end_evidence") or "")


def test_coverage_total_is_none_for_virtualized_scroll_lists():
    tree = {
        "window": {
            "control_type": "Window", "name": "W", "rect": [0, 0, 900, 600], "enabled": True,
            "patterns": {}, "children": [
                {"control_type": "List", "name": "Items", "rect": [0, 0, 800, 500], "enabled": True,
                 "patterns": {"Scroll": {"vertical": True, "vertical_percent": 0.0, "vertical_viewsize": 10.0}},
                 "children": [
                    {"control_type": "DataItem", "name": "r1", "rect": [0, 0, 700, 20], "enabled": True, "patterns": {}, "children": []},
                 ]},
            ],
        },
        "title": "W",
    }
    page = page_from_tree(tree)
    collection = page.collections[0]
    assert collection.coverage["total"] is None
    assert collection.coverage["complete"] is False
