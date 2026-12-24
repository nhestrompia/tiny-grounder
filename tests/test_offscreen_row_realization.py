"""Offscreen-row realization: virtualized direct-read rows gain backing via ensure-visible retry."""

from __future__ import annotations

import re
from typing import Any

import pytest

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.errors import ServerError
from grounder_tool.server.row_actions import resolve_row_scoped_action


def _row(key: str, name: str, actions: list[int] | None = None) -> Row:
    return Row(key=key, key_quality="position", cells=[Cell(column="name", text=name)], actions=actions or [])


def _page(rows: list[Row], elements: list[Element]) -> Page:
    collection = Collection(id="table-1", kind="table", label="Services", rows=rows)
    return Page("uia", "", "windows", "Services", [1000, 700], [1000, 700], elements, collections=[collection])


def _state() -> Any:
    from grounder_tool.server.refs import SurfaceState
    return SurfaceState("uia-1", "uia", "window")


def test_unrealized_row_resolution_raises_control_error():
    rows = [_row(f"row-{i}", f"Service{i}") for i in range(300)]
    page = _page(rows, [])
    with pytest.raises(ServerError) as excinfo:
        resolve_row_scoped_action({"op": "click", "ref": "row-253"}, page, _state())
    assert excinfo.value.code in {"unknown_control", "ambiguous_control"}
    details = excinfo.value.recovery if isinstance(excinfo.value.recovery, dict) else {}
    assert details.get("row", {}).get("row_key") == "row-253"


def test_realized_row_resolution_finds_backing():
    rows = [_row(f"row-{i}", f"Service{i}") for i in range(300)]
    rows[253].actions = [42]
    backing = Element(42, "listitem", "Service253", node_id="li-42", abs_box=[0, 0, 300, 18])
    page = _page(rows, [backing])
    rewritten, notes = resolve_row_scoped_action({"op": "click", "ref": "row-253"}, page, _state())
    assert rewritten["op"] == "click"
    assert "row-253" not in str(rewritten["ref"])
    assert notes and notes[0]["row"]["row_key"] == "row-253"


def test_row_key_tail_matches_lvm_item_index():
    # the ensure-visible retry in core parses the LVM item index out of the positional key tail
    match = re.search(r"(\d+)$", "row-253")
    assert match and int(match.group(1)) == 253


def test_retry_helper_contract(monkeypatch):
    """core._retry_row_resolution_offscreen: scrolls, re-extracts, returns True only on delivery."""
    from grounder_tool.server.core import GrounderCore

    core = GrounderCore.__new__(GrounderCore)

    class FakeAdapter:
        def __init__(self):
            self.calls = []

        def ensure_row_visible(self, surface, label, index, row_name=""):
            self.calls.append((surface, label, index, row_name))
            return True

    adapter = FakeAdapter()
    monkeypatch.setattr(GrounderCore, "_adapter", lambda self, state: adapter)
    monkeypatch.setattr(GrounderCore, "_extract", lambda self, state: None)

    rows = [_row(f"row-{i}", f"Service{i}") for i in range(300)]
    page = _page(rows, [])

    class State:
        id = "uia-1"

    state = State()
    state.page = page

    error = ServerError("unknown_control", "no control", {"row": {"collection": "table-1", "row": 254, "row_key": "row-253"}})
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)
    assert core._retry_row_resolution_offscreen(state, error) is True
    assert adapter.calls == [("uia-1", "Services", 253, "Service253")]

    # non-row errors never trigger a scroll
    adapter.calls.clear()
    other = ServerError("stale_revision", "nope", {})
    assert core._retry_row_resolution_offscreen(state, other) is False
    assert adapter.calls == []


def test_uia_ensure_row_visible_reveals_explorer_items_without_listviews(monkeypatch):
    """Explorer's DirectUI items view has no direct listview; the named item is revealed through the shell."""
    from grounder_tool.server import uia

    adapter = uia.UIAutomationAdapter.__new__(uia.UIAutomationAdapter)
    adapter._direct_listviews = {}
    monkeypatch.setattr(uia.UIAutomationAdapter, "canonical_surface", lambda self, surface: surface)
    revealed = []
    monkeypatch.setattr(uia, "explorer_reveal_item", lambda surface, name: revealed.append((surface, name)) or True)
    assert adapter.ensure_row_visible("uia-77", "Items View", 400, row_name="cartographer-target.txt") is True
    assert revealed == [("uia-77", "cartographer-target.txt")]
    revealed.clear()
    assert adapter.ensure_row_visible("uia-77", "Items View", 400) is False
    assert revealed == []


def test_explorer_reveal_item_rejects_bad_surface():
    from grounder_tool.server import uia

    assert uia.explorer_reveal_item("not-a-handle", "a.txt") is False
    assert uia.explorer_reveal_item("uia-12", "") is False
