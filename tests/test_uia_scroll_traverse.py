"""End-to-end test: read_rows scope=traverse drives scroll advancement on virtualized desktop lists."""
from __future__ import annotations

from typing import ClassVar

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.query_api import QueryOperationsMixin


def scroll_page(rows_window: list[Row], total: int, percent: float, viewsize: float, *, elements_extra=()) -> Page:
    first_row_el = Element(0, "listitem", rows_window[0].key if rows_window else "", node_id="row0", source="uia")
    elements = [first_row_el] + [Element(i + 1, "listitem", r.key, node_id=f"row{i+1}", source="uia") for i, r in enumerate(rows_window[1:], start=0)]
    pager = {"kind": "scroll"}
    if percent > 0.5:
        pager["prev_ref"] = 0
    if viewsize < 99.5 and percent < 99.5:
        pager["next_ref"] = 0
    collection = Collection(
        id="list-1", kind="list", label="Items",
        columns=[{"id": "name", "label": "Name"}],
        rows=rows_window,
        coverage={"seen": len(rows_window), "complete": False},
        pager=pager,
    )
    return Page(
        page_id="uia-test", url="uia://test", site="test", title="Test", viewport=[800, 600], doc_size=[800, 600],
        elements=elements, collections=[collection],
    )


def make_row(i: int) -> Row:
    return Row(key=f"file-{i:03d}", key_quality="source_id", cells=[Cell(column="name", text=f"file-{i:03d}", ref=None)])


class ScrollingAdapter:
    """Fake desktop adapter: a 40-row virtualized list, 10 rows visible per scroll page."""

    name = "uia"
    capabilities: ClassVar[dict[str, bool]] = {"extract": True, "click": True, "scroll": True}
    capability_notes: ClassVar[dict[str, str]] = {}
    TOTAL = 40
    WINDOW = 10

    def __init__(self) -> None:
        self.offset = 0
        self.scrolls = 0
        self.clicks = 0

    def list_surfaces(self):
        return [{"id": "uia-1", "kind": "desktop.window", "title": "Test", "active": True}]

    def supported_operations(self):
        return sorted(k for k, v in self.capabilities.items() if v)

    def open(self, target, disposition="current"):
        return "uia-1"

    def _percent(self) -> float:
        max_offset = self.TOTAL - self.WINDOW
        return 100.0 * self.offset / max_offset if max_offset else 100.0

    def extract(self, surface):
        rows = [make_row(i) for i in range(self.offset, min(self.offset + self.WINDOW, self.TOTAL))]
        return scroll_page(rows, self.TOTAL, self._percent(), 25.0)

    def body_text(self, surface):
        return ""

    def screenshot(self, surface):
        raise AssertionError("not used")

    def resolve(self, surface, node_id):
        return {"enabled": True, "modal_owner": True, "visible": True}

    def dispatch(self, surface, action, node_id=None):
        if action.get("op") == "scroll":
            self.scrolls += 1
            if action.get("direction") == "down":
                self.offset = min(self.offset + self.WINDOW, self.TOTAL - self.WINDOW)
            else:
                self.offset = max(0, self.offset - self.WINDOW)
        elif action.get("op") == "click":
            self.clicks += 1
        return {"before": {}, "after": {}}

    def close(self):
        pass


def test_traverse_scrolls_virtualized_list_to_completion():
    from grounder_tool.server.core import GrounderCore

    adapter = ScrollingAdapter()
    core = GrounderCore([adapter])
    result = core.read_rows("Items", surface="uia-1", scope="traverse", detail="full")
    data = result.get("data", {})
    rows = data.get("rows") or []
    keys = [str(r[0]) if isinstance(r, list) else str(r.get("key")) for r in rows]
    assert adapter.scrolls >= 3, f"expected scroll advancement, got {adapter.scrolls} scrolls"
    assert adapter.clicks == 0, "scroll pagers must not be clicked"
    assert len(keys) == 40, f"expected all 40 rows, got {len(keys)}: {keys[:8]}"
    assert keys == sorted(keys), "rows should merge in population order"
    coverage = data.get("coverage") or {}
    assert coverage.get("complete") is True, f"coverage incomplete: {coverage}"
    assert coverage.get("stop_reason") == "no_next"


class DirectCompleteAdapter(ScrollingAdapter):
    """A 500-row list fully realized in one extraction (direct Win32 read), still exposing a scroll pager."""

    TOTAL = 500

    def extract(self, surface):
        rows = [make_row(i) for i in range(self.TOTAL)]
        page = scroll_page(rows, self.TOTAL, 0.0, 5.0)
        collection = page.collections[0]
        object.__setattr__(collection, "coverage", {"seen": self.TOTAL, "total": self.TOTAL, "complete": True, "source": "direct"})
        return page


def test_traverse_does_not_scroll_when_population_arrives_complete():
    from grounder_tool.server.core import GrounderCore

    adapter = DirectCompleteAdapter()
    core = GrounderCore([adapter])
    result = core.read_rows("Items", surface="uia-1", scope="traverse", detail="full")
    data = result.get("data", {})
    rows = data.get("rows") or []
    assert adapter.scrolls == 0, f"a complete single-extraction population must not scroll, got {adapter.scrolls}"
    assert len(rows) == 500, f"expected all 500 rows, got {len(rows)}"
    coverage = data.get("coverage") or {}
    assert coverage.get("complete") is True, f"coverage incomplete: {coverage}"
    assert coverage.get("stop_reason") == "no_next"
