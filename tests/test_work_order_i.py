from __future__ import annotations

from typing import Any, ClassVar

import pytest

from grounder.records import Element, Page
from grounder_tool.server.adapter import DesktopAdapter
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.errors import ServerError
from grounder_tool.server.safety import SafetyPolicy


class UiaAdapter(DesktopAdapter):
    name = "uia"
    capabilities: ClassVar[dict[str, bool]] = {"extract": True, "click": True, "click_at": True, "key": True, "wait": True}
    capability_notes: ClassVar[dict[str, str]] = {}

    def __init__(self, elements: list[Element] | None = None):
        self.page = Page("p", "uia://test", "fixture", "Test", [800, 600], [800, 600], elements or [])
        self.actions: list[tuple[dict[str, Any], str | None]] = []

    def surfaces(self):
        return [{"id": "uia-test", "kind": "desktop.window", "title": "Test", "active": True}]

    def snapshot(self, surface):
        return self.page

    def act(self, surface, action, node_id=None):
        self.actions.append((dict(action), node_id))
        return {"method": "fake"}

    def open_target(self, kind, target, disposition="current"):
        return "uia-test"

    def crop_bounds(self, surface, node_id):
        return None


def test_extract_uses_short_uia_deadline_and_receipts_mark_partial_collections():
    adapter = UiaAdapter([Element(0, "button", "Save", node_id="save")])
    calls = []

    def bounded(surface, *, deadline_seconds, post_action):
        calls.append((deadline_seconds, post_action))
        page = adapter.page
        page._uia_truncated_time = True
        return page

    adapter.snapshot_bounded = bounded
    core = GrounderCore(adapter)
    try:
        out = core.snapshot("uia-test")
        assert calls == [(3.0, False)]
        assert out["data"]["truncated"] == "time"
    finally:
        core.close()


def test_post_action_extraction_uses_two_second_virtualized_row_mode():
    adapter = UiaAdapter([Element(0, "button", "Save", node_id="save")])
    calls = []
    adapter.snapshot_bounded = lambda surface, *, deadline_seconds, post_action: calls.append((deadline_seconds, post_action)) or adapter.page
    core = GrounderCore(adapter)
    try:
        state = core._state("uia-test")
        page, closed, pending = core._post_dispatch_page(state.id, state, adapter.page, "click")
        assert page is adapter.page and not closed and pending is None
        assert calls == [(2.0, True)]
    finally:
        core.close()


def test_find_uses_cached_results_first_then_bounded_uia_name_search():
    adapter = UiaAdapter([])
    adapter.find_uia_names = lambda surface, text, timeout_seconds, limit=20: [
        {"control_type": "Button", "name": "End task", "automation_id": "end", "runtime_id": "9", "rect": [10, 10, 80, 20], "enabled": True, "offscreen": False, "focused": False, "patterns": {"Invoke": {"present": True}}}
    ]
    core = GrounderCore(adapter)
    try:
        out = core.find("uia-test", "End task")
        assert out["data"]["results"]
        assert out["data"]["results"][0]["label"] == "End task"
        assert out["data"]["results"][0]["ref"]
    finally:
        core.close()


def test_v2_find_uses_native_search_when_cached_text_match_has_no_ref():
    adapter = UiaAdapter([])
    calls = []
    adapter.find_uia_names = lambda surface, text, timeout_seconds, limit=20: calls.append((text, timeout_seconds)) or [
        {"control_type": "ListItem", "name": "bench-worker.exe", "automation_id": "row", "runtime_id": "r1", "rect": [10, 10, 100, 25], "enabled": True, "offscreen": False, "focused": False, "patterns": {}}
    ]
    core = GrounderCore(adapter)
    try:
        core.snapshot("uia-test")
        out = core.find_text("bench-worker", surface="uia-test")
        assert calls == [("bench-worker", 1.5)]
        assert any(item.get("ref") for item in out["data"].get("matches", []))
    finally:
        core.close()


@pytest.mark.parametrize("names,expected", [
    (["Save"], "label"),
])
def test_uia_ref_accepts_one_exact_label(names, expected):
    adapter = UiaAdapter([Element(i, "button", name, node_id=f"n{i}") for i, name in enumerate(names)])
    core = GrounderCore(adapter)
    try:
        state = core._state("uia-test")
        page = core._extract(state)
        spec, node, _ = core._resolve_action_target(state, adapter, page, {"op": "click", "ref": "save"})
        assert spec["ref_resolved_from"] == expected
        assert node == "n0"
    finally:
        core.close()


def test_uia_ref_label_ambiguous_lists_candidates_and_next_call():
    adapter = UiaAdapter([Element(i, "button", "OK", node_id=f"n{i}") for i in range(6)])
    core = GrounderCore(adapter)
    try:
        state = core._state("uia-test")
        page = core._extract(state)
        with pytest.raises(ServerError) as caught:
            core._resolve_action_target(state, adapter, page, {"op": "click", "ref": "OK"})
        assert caught.value.code == "ambiguous_ref"
        assert len(caught.value.recovery["candidates"]) == 5
        assert caught.value.recovery["next_call"]["tool"] == "act"
    finally:
        core.close()


def test_uia_ref_label_unknown_and_surface_id_recovery():
    adapter = UiaAdapter([Element(0, "button", "Save", node_id="save")])
    core = GrounderCore(adapter)
    try:
        state = core._state("uia-test")
        page = core._extract(state)
        with pytest.raises(ServerError) as unknown:
            core._resolve_action_target(state, adapter, page, {"op": "click", "ref": "Not here"})
        assert unknown.value.recovery["next_call"]["tool"] == "find"
        with pytest.raises(ServerError) as surface:
            core._resolve_action_target(state, adapter, page, {"op": "click", "ref": state.id})
        assert "surface id" in surface.value.detail
        assert surface.value.recovery["next_call"] == {"tool": "snapshot", "arguments": {"surface": state.id}}
    finally:
        core.close()


def test_uia_coordinate_click_without_ref_routes_through_click_at():
    adapter = UiaAdapter([Element(0, "button", "Save", node_id="save")])
    core = GrounderCore(adapter)
    core.safety_policy = SafetyPolicy(allow_desktop_click_at=True)
    try:
        state = core._state("uia-test")
        core._extract(state)
        state.image_revision = state.revision
        state.image_frame = {"scope": "window", "viewport": [800, 600], "window_bounds": [0, 0, 800, 600]}
        prepared = core._prepare_action(state.id, state.revision, {"op": "click", "x": 85, "y": 122})
        assert prepared[1]["op"] == "click_at" or prepared[1].get("op") == "click_at"
        assert prepared[1]["as_click_at"] is True
    finally:
        core.close()


def test_coordinate_click_fields_are_advertised_only_for_uia():
    import asyncio
    from grounder_tool.server.mcp_app import build_mcp
    from grounder_tool.server.web import WebAdapter

    uia_core = GrounderCore(UiaAdapter([]))
    web_core = GrounderCore(WebAdapter())
    uia_mcp, uia_pool = build_mcp(uia_core, profile="small")
    web_mcp, web_pool = build_mcp(web_core, profile="small")
    try:
        uia_tool = next(tool for tool in asyncio.run(uia_mcp.list_tools()) if tool.name == "act")
        web_tool = next(tool for tool in asyncio.run(web_mcp.list_tools()) if tool.name == "act")
        assert {"x", "y"} <= set(uia_tool.inputSchema["properties"]["action"]["properties"])
        assert not ({"x", "y"} & set(web_tool.inputSchema["properties"]["action"]["properties"]))
    finally:
        uia_pool.shutdown()
        web_pool.shutdown()
        uia_core.close()
        web_core.close()


def test_wait_limits_are_applied_in_batch(monkeypatch):
    import grounder_tool.server.core as core_module

    adapter = UiaAdapter([Element(0, "text", "Ready", node_id="ready")])
    core = GrounderCore(adapter)
    sleeps = []
    waits = []
    monkeypatch.setattr(core_module.time, "sleep", lambda seconds: sleeps.append(seconds))
    monkeypatch.setattr(core_module, "wait_until", lambda predicate, timeout, **kwargs: waits.append(timeout) or True)
    try:
        out = core._act_batch([{"op": "wait", "ms": 15000, "surface": "uia-test"}])
        assert out["data"]["steps"][0]["capped_ms"] == 5000
        assert sleeps == [5.0]
        for action in ({"op": "wait", "text": "Ready", "timeout_ms": 20000}, {"op": "wait", "text": "Gone", "gone": True, "timeout_ms": 20000}):
            core._act_batch([{**action, "surface": "uia-test"}])
        assert waits == [10.0, 10.0]
    finally:
        core.close()


def test_explorer_transfer_uses_filesystem_polling_instead_of_snapshot_loop(tmp_path, monkeypatch):
    import grounder_tool.server.uia as uia

    source = tmp_path / "source"
    destination = source / "target"
    source.mkdir()
    destination.mkdir()
    for name in ("a.txt", "b.txt", "c.txt"):
        (source / name).write_text(name)
    adapter = object.__new__(uia.UIAutomationAdapter)
    adapter._select_files_by_name = lambda *_args: {"missing": [], "selected": ["a.txt", "b.txt", "c.txt"]}
    adapter._find_row_with_paging = lambda *_args: ("dest", {})
    adapter.snapshot = lambda *_args: (_ for _ in ()).throw(AssertionError("UIA snapshot loop used"))
    adapter._last_uia_elements = {}
    class Window:
        handle = 9
    window = Window()
    paths = iter((str(source), str(destination), str(destination)))
    monkeypatch.setattr(uia, "_explorer_path_for_hwnd", lambda _handle: next(paths, str(destination)))
    monkeypatch.setattr(uia, "foreground_window_handle", lambda: 9)
    monkeypatch.setattr(uia, "locate_uia_control", lambda *_args, **_kwargs: type("Located", (), {"control": object()})())
    monkeypatch.setattr(uia, "_input_click_control", lambda *_args: {"method": "pointer"})
    def send(_window, keys, **_kwargs):
        if keys == "^v":
            for name in ("a.txt", "b.txt", "c.txt"):
                (destination / name).write_text(name)
                (source / name).unlink()
    monkeypatch.setattr(uia, "_send_key_sequence", send)
    out = adapter._transfer_files_to_folder(window, "uia-test", ["a.txt", "b.txt", "c.txt"], "target", move=True)
    assert out["verified"] == ["a.txt", "b.txt", "c.txt"]
    assert not any((source / name).exists() for name in out["verified"])


def test_complete_realized_explorer_list_skips_redundant_scroll_to_top(monkeypatch):
    import grounder_tool.server.uia as uia

    adapter = object.__new__(uia.UIAutomationAdapter)
    adapter._last_pages = {"uia-test": type("Page", (), {"collections": [
        type("Collection", (), {"coverage": {"complete": True, "seen": 3, "total": 3}})()
    ]})()}
    adapter._last_uia_elements = {"uia-test": {
        f"row{i}": (None, {"control_type": "ListItem", "name": f"item-{i}"}) for i in range(3)
    }}
    monkeypatch.setattr(uia, "_perform_uia_scroll", lambda *_args, **_kwargs: pytest.fail("complete list should not scroll"))
    adapter._scroll_list_to_top(object(), "uia-test")


def test_time_truncated_page_is_not_reused_by_the_next_read():
    """r83: a partial post-action page was reused by find/snapshot, so new files looked absent."""
    adapter = UiaAdapter([Element(0, "button", "Save", node_id="save")])
    calls = []

    def bounded(surface, *, deadline_seconds, post_action):
        calls.append(post_action)
        page = Page("p", "uia://test", "fixture", "Test", [800, 600], [800, 600], list(adapter.page.elements))
        if len(calls) == 1:
            page._uia_truncated_time = True
        return page

    adapter.snapshot_bounded = bounded
    core = GrounderCore(adapter)
    try:
        core.snapshot("uia-test")
        core.snapshot("uia-test")
        assert len(calls) == 2
    finally:
        core.close()
