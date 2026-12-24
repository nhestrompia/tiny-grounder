"""Bounded action-batch tests: strict refs, stop conditions, routing and the MCP union interface."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, ClassVar

import pytest

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.adapter import AdapterError, DesktopAdapter
from grounder_tool.server.core import GrounderCore
from tests.test_server_mcp import SyncMCP, call

URL = "http://example.test/app"
TITLE = "Batch App"


def make_page(elements: list[Element], collections: list[Collection] | None = None, *, url: str = URL, title: str = TITLE) -> Page:
    return Page("p", url, "test", title, [800, 600], [800, 600], elements, collections=collections or [])


def base_elements() -> list[Element]:
    return [
        Element(0, "button", "Save draft", node_id="n1", source="dom"),
        Element(1, "button", "Publish", node_id="n2", source="dom"),
        Element(2, "static", "idle", node_id="n3", source="dom"),
    ]


class BatchAdapter:
    """Controllable two-surface fake: dispatch effects and failures are scripted per test."""

    name = "batch"
    capabilities: ClassVar[dict[str, bool]] = {
        "extract": True, "click": True, "type": True, "key": True, "scroll": True, "focus": True,
    }
    capability_notes: ClassVar[dict[str, str]] = {}

    def __init__(self, pages: dict[str, Page] | None = None) -> None:
        self.pages = dict(pages or {"s-1": make_page(base_elements())})
        self.dispatched: list[dict[str, Any]] = []
        self.effect = None  # fn(surface, action, node_id) mutating self.pages after a dispatch
        self.dispatch_error: AdapterError | None = None
        self.fail_extract_after_dispatch = False

    def list_surfaces(self):
        active = sorted(self.pages)[:1]
        return [
            {"id": sid, "kind": "test", "title": sid, "active": sid in active}
            for sid in sorted(self.pages)
        ]

    def supported_operations(self):
        return sorted(k for k, v in self.capabilities.items() if v)

    def open(self, target, disposition="current"):
        return sorted(self.pages)[0]

    def extract(self, surface):
        if self.fail_extract_after_dispatch and self.dispatched:
            raise AdapterError("browser_error", "extract exploded after dispatch")
        return self.pages[surface]

    def body_text(self, surface):
        return ""

    def screenshot(self, surface):
        raise AssertionError("not used")

    def cached_action_available(self, surface, node_id):
        return True

    def resolve(self, surface, node_id):
        element = next((e for e in self.pages[surface].elements if e.node_id == node_id), None)
        if element is None:
            return None
        return {
            "exists": True,
            "text": element.text,
            "enabled": element.enabled,
            "modal_owner": True,
            "visible": True,
        }

    def dispatch(self, surface, action, node_id=None):
        self.dispatched.append({"surface": surface, "action": dict(action), "node_id": node_id})
        if self.dispatch_error is not None:
            raise self.dispatch_error
        if self.effect is not None:
            self.effect(surface, action, node_id)
        return {"before": {}, "after": {}}

    def close(self):
        pass


class BatchDesktopAdapter(BatchAdapter, DesktopAdapter):
    """Batch fake with the desktop adapter type marker used by core validation paths."""

    def surfaces(self):
        return self.list_surfaces()

    def snapshot(self, surface):
        return self.extract(surface)

    def act(self, surface, action, node_id=None):
        return self.dispatch(surface, action, node_id)

    def open_target(self, kind, target, disposition="current"):
        return self.open(target, disposition)

    def crop_bounds(self, surface, node_id):
        return None


def observe_ref(core: GrounderCore, surface: str, node: str) -> str:
    out = core.observe(surface)
    assert "error" not in out, out
    return f"{surface}:r{out['revision']}:{node}"


def assert_same_uia_target(core: GrounderCore, actual_ref: str, expected_ref: str, surface: str = "s-1") -> None:
    from grounder_tool.server.refs import expand_ref, uia_identity_matches

    state = core.states[surface]
    actual_surface, _node, identity = core._uia_ref_registry.resolve(actual_ref)
    expected = expand_ref(expected_ref, surface)
    expected_element = state.refs.get(expected) or state.ref_history.get(expected)
    assert actual_surface == surface
    assert expected_element is not None
    assert identity is not None and uia_identity_matches(identity, state.page, expected_element)


def test_uia_batch_receipt_reads_back_last_explicit_target():
    page = make_page([Element(0, "textbox", "Value", node_id="n1", value="before", source="uia")])
    adapter = BatchDesktopAdapter({"s-1": page})
    adapter.name = "uia"

    def type_into_target(surface, action, node_id):
        if action.get("op") == "type" and node_id == "n1":
            adapter.pages[surface].elements[0].value = action["text"]

    adapter.effect = type_into_target
    core = GrounderCore(adapter)
    try:
        ref = observe_ref(core, "s-1", "n1")
        out = core.act([{"op": "type", "ref": ref, "text": "after"}])
        assert "error" not in out, out
        assert out["data"]["readback"] == {"value": "after", "enabled": True}
    finally:
        core.close()


def _uia_batch_core(page: Page | None = None):
    adapter = BatchDesktopAdapter({"uia-1": page or make_page([
        Element(0, "button", "Save draft", node_id="n1", source="uia"),
        Element(1, "textbox", "Name", node_id="n2", value="draft", source="uia"),
    ])})
    adapter.name = "uia"
    core = GrounderCore(adapter)
    core._extract(core._state("uia-1"))
    return core, adapter


def test_uia_batch_click_then_snapshot_returns_usable_refs():
    from grounder_tool.server.refs import ref_for_element

    core, _adapter = _uia_batch_core()
    try:
        state = core._state("uia-1")
        ref = ref_for_element(state, state.page.elements[0])
        out = core.act([{"op": "click", "ref": ref}, {"op": "snapshot"}])
        assert "error" not in out, out
        assert out["data"]["then"]["kind"] == "snapshot"
        assert out["data"]["then"]["data"]["other_controls"]
        next_ref = out["data"]["then"]["data"]["other_controls"][0]["ref"]
        again = core.act([{"op": "click", "ref": next_ref}])
        assert "error" not in again, again
    finally:
        core.close()


def test_uia_batch_click_then_find_returns_find_data():
    from grounder_tool.server.refs import ref_for_element

    core, _adapter = _uia_batch_core()
    try:
        state = core._state("uia-1")
        ref = ref_for_element(state, state.page.elements[0])
        out = core.act([{"op": "click", "ref": ref}, {"op": "find", "query": "Name"}])
        assert "error" not in out, out
        assert out["data"]["then"]["kind"] == "find"
        then_data = out["data"]["then"]["data"]
        # A trailing find serves the public find tool's text grep, not the semantic ranker.
        assert then_data["query"] == "Name"
        assert then_data["matches"]
        assert "results" not in then_data
    finally:
        core.close()


def test_uia_read_step_in_middle_is_rejected_with_batch_order_message():
    from grounder_tool.server.refs import ref_for_element

    core, adapter = _uia_batch_core()
    try:
        state = core._state("uia-1")
        ref = ref_for_element(state, state.page.elements[0])
        out = core.act([{"op": "click", "ref": ref}, {"op": "snapshot"}, {"op": "click", "ref": ref}])
        assert out["error"]["code"] == "invalid_argument"
        assert out["error"]["detail"] == "read steps (snapshot/find/screenshot/ocr) are allowed only as the last step of a batch"
        assert adapter.dispatched == []
    finally:
        core.close()


def test_uia_invalid_trailing_read_is_rejected_before_dispatch():
    from grounder_tool.server.refs import ref_for_element

    core, adapter = _uia_batch_core()
    try:
        state = core._state("uia-1")
        ref = ref_for_element(state, state.page.elements[0])
        for read in ({"op": "find", "text": "  "}, {"op": "snapshot", "ref": ref}):
            out = core.act([{"op": "click", "ref": ref}, read])
            assert out["error"]["code"] == "invalid_argument", out
            assert adapter.dispatched == []
    finally:
        core.close()


def test_uia_trailing_screenshot_accepts_standalone_options_and_returns_image(monkeypatch):
    from grounder_tool.server.refs import ref_for_element

    core, _adapter = _uia_batch_core()
    calls = []
    try:
        state = core._state("uia-1")
        ref = ref_for_element(state, state.page.elements[0])
        def capture(surface, target_ref=None, max_side=1280):
            calls.append((surface, target_ref, max_side))
            return ({"surface": surface, "revision": 9, "kind": "screenshot", "data": {}}, b"png", "image/png")
        monkeypatch.setattr(core, "screenshot_image", capture)
        out = core.act([{"op": "wait", "ms": 1}, {"op": "screenshot", "ref": ref, "max_side": 800}])
        assert "error" not in out, out
        assert out["data"]["then"]["kind"] == "screenshot"
        assert out["_then_image_payload"] == {"data": b"png", "mime_type": "image/png"}
        assert calls == [("uia-1", ref, 800)]
    finally:
        core.close()


def test_uia_trailing_ocr_accepts_ref_and_rejects_unknown_options_before_dispatch(monkeypatch):
    from grounder_tool.server.refs import ref_for_element

    core, adapter = _uia_batch_core()
    calls = []
    try:
        state = core._state("uia-1")
        ref = ref_for_element(state, state.page.elements[0])
        monkeypatch.setattr(core, "ocr", lambda surface, target_ref=None: calls.append((surface, target_ref)) or {
            "surface": surface, "revision": 2, "kind": "ocr", "data": {"lines": []},
        })
        out = core.act([{"op": "wait", "ms": 1}, {"op": "ocr", "ref": ref}])
        assert "error" not in out, out
        assert calls == [("uia-1", ref)]
        before = list(adapter.dispatched)
        bad = core.act([{"op": "click", "ref": ref}, {"op": "ocr", "unknown": 1}])
        assert bad["error"]["code"] == "invalid_argument"
        assert adapter.dispatched == before
    finally:
        core.close()


def test_uia_failed_batch_skips_trailing_read():
    from grounder_tool.server.refs import ref_for_element

    core, adapter = _uia_batch_core()
    try:
        state = core._state("uia-1")
        ref = ref_for_element(state, state.page.elements[0])
        adapter.dispatch_error = AdapterError("action_failed", "click failed")
        out = core.act([{"op": "click", "ref": ref}, {"op": "snapshot"}])
        assert "error" not in out, out
        assert out["data"]["then"] == {"skipped": "batch stopped"}
    finally:
        core.close()


def test_uia_single_action_snapshot_uses_standalone_read_path():
    core, _adapter = _uia_batch_core()
    try:
        out = core.act({"op": "snapshot", "surface": "uia-1", "budget": 180})
        assert "error" not in out, out
        assert out["data"]["then"]["kind"] == "snapshot"
        assert out["data"]["then"]["data"]["budget"]["requested"] == 180
        assert out["revision"] == out["data"]["then"]["revision"]
    finally:
        core.close()


def test_uia_trailing_read_targets_surface_replaced_by_batch_action():
    from grounder_tool.server.refs import ref_for_element

    class SwitchingAdapter(BatchDesktopAdapter):
        def __init__(self):
            super().__init__({
                "uia-1": make_page([Element(0, "button", "Switch", node_id="n1", source="uia")]),
                "uia-2": make_page([Element(0, "button", "New window control", node_id="n2", source="uia")], title="New window"),
            })
            self.name = "uia"
            self.current = "uia-1"

        def list_surfaces(self):
            return [{"id": self.current, "kind": "desktop.window", "title": self.current, "active": True}]

        def dispatch(self, surface, action, node_id=None):
            result = super().dispatch(surface, action, node_id)
            if action.get("op") == "click":
                self.current = "uia-2"
            return result

        def canonical_surface(self, surface):
            return "uia-2" if surface == "uia-1" and self.current == "uia-2" else surface

    adapter = SwitchingAdapter()
    core = GrounderCore(adapter)
    try:
        state = core._state("uia-1")
        core._extract(state)
        ref = ref_for_element(state, state.page.elements[0])
        out = core.act([{"op": "click", "ref": ref}, {"op": "snapshot"}])
        assert "error" not in out, out
        assert out["surface"] == "uia-2"
        assert out["data"]["then"]["surface"] == "uia-2"
        assert out["data"]["then"]["data"]["other_controls"][0]["label"] == "New window control"
    finally:
        core.close()


def test_web_batch_read_error_remains_byte_identical():
    adapter = BatchAdapter({"s-1": make_page(base_elements())})
    adapter.name = "web"
    core = GrounderCore(adapter)
    try:
        out = core.act([{"op": "find", "text": "Save draft", "surface": "s-1"}])
        error = out["data"]["steps"][0]["error"]
        assert error["code"] == "invalid_argument"
        assert error["detail"] == "'find' is a separate tool, not an act operation; call the find tool directly between act calls"
    finally:
        core.close()


def test_two_refs_survive_unrelated_revision_change_in_order():
    adapter = BatchAdapter()
    mutated = []

    def effect(surface, action, node_id):
        if mutated:
            return
        mutated.append(True)
        elements = base_elements()
        elements[2] = Element(2, "static", "busy", node_id="n3", source="dom")  # unrelated change
        adapter.pages[surface] = make_page(elements)

    adapter.effect = effect
    core = GrounderCore(adapter)
    ref1 = observe_ref(core, "s-1", "n1")
    ref2 = observe_ref(core, "s-1", "n2")

    out = core.act([{"op": "click", "ref": ref1}, {"op": "click", "ref": ref2}])
    assert "error" not in out, out
    data = out["data"]
    assert data["status"] == "completed"
    assert [step["status"] for step in data["steps"]] == ["settled", "settled"]
    assert [item["node_id"] for item in adapter.dispatched] == ["n1", "n2"]
    assert data["record_diff"]["changed"] is True
    core.close()


def test_non_submitting_type_defers_noisy_window_change_extraction():
    elements = [
        Element(0, "textbox", "Title", node_id="n1", source="dom"),
        Element(1, "textbox", "Add Date", node_id="n2", source="dom"),
    ]
    adapter = BatchDesktopAdapter({"s-1": make_page(elements)})

    def effect(surface, action, node_id):
        # Native detail panes often mark the window changed and renumber positional AX nodes after the
        # first inline type even though the remaining input objects are still valid for the batch.
        renumbered = [
            Element(0, "textbox", "Title", node_id="n8", source="dom"),
            Element(1, "textbox", "Add Date", node_id="n9", source="dom"),
        ]
        adapter.pages[surface] = make_page(renumbered)

    adapter.effect = effect
    core = GrounderCore(adapter)
    ref1 = observe_ref(core, "s-1", "n1")
    ref2 = observe_ref(core, "s-1", "n2")

    out = core.act([
        {"op": "type", "ref": ref1, "text": "alpha", "replace": True},
        {"op": "type", "ref": ref2, "text": "tomorrow", "replace": True},
    ])
    assert "error" not in out, out
    assert out["data"]["status"] == "completed"
    assert [item["node_id"] for item in adapter.dispatched] == ["n1", "n2"]
    core.close()


def test_lookalike_at_new_node_id_stops_before_dispatch():
    adapter = BatchAdapter()

    def effect(surface, action, node_id):
        # The same visible entity is renumbered to a fresh node id; strict refs must not rebind to it.
        elements = [
            Element(0, "button", "Save draft", node_id="n1", source="dom"),
            Element(1, "button", "Publish", node_id="n9", source="dom"),
            Element(2, "static", "idle", node_id="n3", source="dom"),
        ]
        adapter.pages[surface] = make_page(elements)

    adapter.effect = effect
    core = GrounderCore(adapter)
    ref1 = observe_ref(core, "s-1", "n1")
    ref2 = observe_ref(core, "s-1", "n2")

    out = core.act([{"op": "click", "ref": ref1}, {"op": "click", "ref": ref2}])
    assert "error" not in out, out
    data = out["data"]
    assert data["status"] == "stopped"
    assert data["stopped_at"] == 1
    assert data["steps"][0]["status"] == "settled"
    assert data["steps"][1]["status"] == "failed"
    assert data["steps"][1]["error"]["code"] == "stale_ref"
    assert len(adapter.dispatched) == 1
    core.close()


def row_page(row_key: str) -> Page:
    button = Element(0, "button", "Save draft", node_id="n1", source="dom")
    row_button = Element(1, "button", "Publish", node_id="n2", source="dom")
    collection = Collection(
        id="table-1", kind="table", label="Documents",
        columns=[{"id": "name", "label": "Name"}],
        rows=[Row(row_key, key_quality="source_id", cells=[Cell("name", "alpha", ref=1)], actions=[1])],
        coverage={"seen": 1, "total": 1, "complete": True, "state": "loaded"},
    )
    return make_page([button, row_button], [collection])


def test_changed_row_key_stops_before_dispatch():
    adapter = BatchAdapter({"s-1": row_page("row-a")})

    def effect(surface, action, node_id):
        adapter.pages[surface] = row_page("row-b")

    adapter.effect = effect
    core = GrounderCore(adapter)
    ref1 = observe_ref(core, "s-1", "n1")
    ref2 = observe_ref(core, "s-1", "n2")

    out = core.act([{"op": "click", "ref": ref1}, {"op": "click", "ref": ref2}])
    assert "error" not in out, out
    assert out["data"]["status"] == "stopped"
    assert out["data"]["steps"][1]["error"]["code"] == "stale_ref"
    assert len(adapter.dispatched) == 1
    core.close()


def test_disabled_target_stops_batch_and_returns_prior_diff():
    adapter = BatchAdapter()

    def effect(surface, action, node_id):
        elements = base_elements()
        elements[1] = Element(1, "button", "Publish", node_id="n2", source="dom", enabled=False)
        elements[2] = Element(2, "static", "busy", node_id="n3", source="dom")
        adapter.pages[surface] = make_page(elements)

    adapter.effect = effect
    core = GrounderCore(adapter)
    ref1 = observe_ref(core, "s-1", "n1")
    ref2 = observe_ref(core, "s-1", "n2")

    out = core.act([{"op": "click", "ref": ref1}, {"op": "click", "ref": ref2}])
    assert "error" not in out, out
    data = out["data"]
    assert data["status"] == "stopped"
    assert data["steps"][1]["error"]["code"] == "disabled"
    assert len(adapter.dispatched) == 1
    assert data["record_diff"] is not None and data["record_diff"]["changed"] is True
    core.close()


def test_missing_target_stops_before_dispatch():
    adapter = BatchAdapter()

    def effect(surface, action, node_id):
        elements = [e for e in base_elements() if e.node_id != "n2"]
        adapter.pages[surface] = make_page(elements)

    adapter.effect = effect
    core = GrounderCore(adapter)
    ref1 = observe_ref(core, "s-1", "n1")
    ref2 = observe_ref(core, "s-1", "n2")

    out = core.act([{"op": "click", "ref": ref1}, {"op": "click", "ref": ref2}])
    assert "error" not in out, out
    assert out["data"]["status"] == "stopped"
    assert out["data"]["steps"][1]["error"]["code"] == "stale_ref"
    assert len(adapter.dispatched) == 1
    core.close()


def test_dispatch_error_marks_diff_incomplete_and_stops():
    adapter = BatchAdapter()
    core = GrounderCore(adapter)
    ref1 = observe_ref(core, "s-1", "n1")
    ref2 = observe_ref(core, "s-1", "n2")

    def dispatch(surface, action, node_id=None):
        adapter.dispatched.append({"surface": surface, "action": dict(action), "node_id": node_id})
        if len(adapter.dispatched) >= 2:
            raise AdapterError("timeout", "action outcome unknown; the helper broke")
        return {"before": {}, "after": {}}

    adapter.dispatch = dispatch
    out = core.act([{"op": "click", "ref": ref1}, {"op": "click", "ref": ref2}])
    assert "error" not in out, out
    data = out["data"]
    assert data["status"] == "stopped"
    assert data["steps"][0]["status"] == "settled"
    assert data["steps"][1]["status"] == "failed"
    assert data["diff_complete"] is False
    assert data["record_diff"] is not None
    core.close()


def test_dispatched_action_error_offers_advertised_snapshot_recovery():
    adapter = BatchAdapter()
    adapter.name = "uia"
    adapter.dispatch_error = AdapterError("action_failed", "provider rejected the action")
    core = GrounderCore(adapter)
    ref = observe_ref(core, "s-1", "n1")
    try:
        out = core.act({"op": "click", "ref": ref})
        assert out["error"]["recovery"]["next_call"] == {
            "tool": "snapshot", "arguments": {"surface": "s-1"},
        }
    finally:
        core.close()


def test_adapter_next_call_is_preserved_in_act_receipt():
    next_call = {"tool": "act", "arguments": {"action": {"op": "read_text", "ref": "r1"}}}
    data = {}
    GrounderCore._add_outcome_receipts(data, {"next_call": next_call}, {}, None)
    assert data["next_call"] == next_call


def test_uia_next_calls_fit_registered_v2_tool_schemas():
    import asyncio

    from grounder_tool.server.mcp_app import build_mcp

    page = make_page([Element(0, "treeitem", "Target", node_id="n1", expanded=False, selected=False, source="uia")])
    adapter = BatchDesktopAdapter({"s-1": page})
    adapter.name = "uia"
    adapter.resolve_replacement_surface = lambda _surface: "s-1"
    core = GrounderCore(adapter)
    mcp, pool = build_mcp(core, profile="full")
    try:
        tools = asyncio.run(mcp.list_tools())
        schemas = {tool.name: tool.inputSchema for tool in tools}

        ref = observe_ref(core, "s-1", "n1")
        click_receipt = core.act({"op": "click", "ref": ref})
        assert click_receipt["data"]["next_call"]["tool"] == "act"
        assert set(click_receipt["data"]["next_call"]["arguments"]) == {"action"}
        assert_same_uia_target(core, click_receipt["data"]["next_call"]["arguments"]["action"]["ref"], ref)

        combo_hint = {"tool": "act", "arguments": {"action": {"op": "read_text", "ref": ref}}}
        adapter.dispatch = lambda *_args, **_kwargs: {"next_call": combo_hint}
        ref = observe_ref(core, "s-1", "n1")
        combo_receipt = core.act({"op": "key", "chord": "ENTER"})
        combo_action = combo_receipt["data"]["next_call"]["arguments"]["action"]
        assert combo_action["op"] == "read_text"
        assert_same_uia_target(core, combo_action["ref"], ref)

        from grounder_tool.server.adapter import AdapterError
        stale_snapshot = core._call(
            "closed", lambda: (_ for _ in ()).throw(AdapterError("unavailable", "closed")), tool="snapshot",
        )
        assert stale_snapshot["error"]["recovery"]["next_call"] == {
            "tool": "snapshot", "arguments": {"surface": "s-1"},
        }
        find_receipt = core.find("s-1", "Target")
        from grounder_tool.server.uia_serialization import compact_uia_act_receipt
        row_summary = compact_uia_act_receipt({"post_state": {"collections": [
            {"name": "Items View", "rows": [{"label": "a.txt", "ref": "u00:004"}]},
        ]}})
        row_next_call = row_summary["post_state"]["collections"][0]["next_call"]
        assert row_next_call == {"tool": "read_rows", "arguments": {"collection": "Items View"}}

        expand_error = core.act({"op": "expand", "name": "Windows Logs"})
        assert expand_error["error"]["code"] == "invalid_argument"
        assert expand_error["error"]["recovery"]["next_call"] == {
            "tool": "find", "arguments": {"surface": "s-1", "subgoal": "Windows Logs"},
        }

        adapter.dispatch = BatchAdapter.dispatch.__get__(adapter, type(adapter))
        adapter.dispatch_error = AdapterError("not_actionable", "target has no Invoke")
        not_actionable = core.act({"op": "click", "ref": ref})
        assert not_actionable["error"]["recovery"]["next_call"] == {
            "tool": "find", "arguments": {"surface": "s-1", "subgoal": "Target"},
        }

        calls = []

        def collect(value):
            if isinstance(value, dict):
                for key in ("next_call", "corrected_call"):
                    call = value.get(key)
                    if isinstance(call, dict) and call.get("tool"):
                        calls.append(call)
                for child in value.values():
                    collect(child)
            elif isinstance(value, list):
                for child in value:
                    collect(child)

        for payload in (click_receipt, combo_receipt, stale_snapshot, find_receipt, expand_error, not_actionable, row_summary):
            collect(payload)
        assert calls
        for call in calls:
            assert call["tool"] in schemas
            schema_properties = schemas[call["tool"]]["properties"]
            assert set(call.get("arguments", {})) <= set(schema_properties), call
    finally:
        pool.shutdown(wait=True)
        core.close()


def test_clicking_collapsed_uia_tree_node_offers_expand_action():
    page = make_page([Element(0, "treeitem", "Application", node_id="n1", expanded=False, source="uia")])
    adapter = BatchDesktopAdapter({"s-1": page})
    adapter.name = "uia"
    core = GrounderCore(adapter)
    try:
        ref = observe_ref(core, "s-1", "n1")
        out = core.act({"op": "click", "ref": ref})
        assert "error" not in out, out
        action = out["data"]["next_call"]["arguments"]["action"]
        assert out["data"]["next_call"]["tool"] == "act"
        assert {key: value for key, value in action.items() if key != "ref"} == {"op": "expand", "expanded": True}
        assert_same_uia_target(core, action["ref"], ref)
    finally:
        core.close()


def test_clicking_unselected_uia_row_offers_select_action():
    page = make_page([Element(0, "listitem", "convoy-bundle.zip", node_id="n1", selected=False, source="uia")])
    adapter = BatchDesktopAdapter({"s-1": page})
    adapter.name = "uia"
    core = GrounderCore(adapter)
    try:
        ref = observe_ref(core, "s-1", "n1")
        out = core.act({"op": "click", "ref": ref})
        assert "error" not in out, out
        action = out["data"]["next_call"]["arguments"]["action"]
        assert action["op"] == "select"
        assert_same_uia_target(core, action["ref"], ref)
    finally:
        core.close()


@pytest.mark.parametrize(
    ("role", "before_state", "changed_state"),
    [
        ("treeitem", {"expanded": False, "selected": False}, {"selected": True}),
        ("listitem", {"selected": False}, {"selected": True}),
    ],
)
def test_click_state_change_suppresses_ui_action_hint(role, before_state, changed_state):
    page = make_page([Element(0, role, "Target", node_id="n1", source="uia", **before_state)])
    adapter = BatchDesktopAdapter({"s-1": page})
    adapter.name = "uia"

    def effect(surface, action, node_id):
        after_state = {**before_state, **changed_state}
        adapter.pages[surface] = make_page([
            Element(0, role, "Target", node_id="n1", source="uia", **after_state),
        ])

    adapter.effect = effect
    core = GrounderCore(adapter)
    try:
        ref = observe_ref(core, "s-1", "n1")
        out = core.act({"op": "click", "ref": ref})
        assert "error" not in out, out
        assert "next_call" not in out["data"]
    finally:
        core.close()


def test_pending_post_extract_stops_with_partial_diff():
    adapter = BatchAdapter()
    adapter.fail_extract_after_dispatch = True
    core = GrounderCore(adapter)
    ref1 = observe_ref(core, "s-1", "n1")
    ref2 = observe_ref(core, "s-1", "n2")

    out = core.act([{"op": "click", "ref": ref1}, {"op": "click", "ref": ref2}])
    assert "error" not in out, out
    data = out["data"]
    assert data["status"] == "stopped"
    assert data["steps"][0]["status"] == "sent_result_pending"
    assert data["diff_complete"] is False
    assert len(adapter.dispatched) == 1
    core.close()


def test_shape_rejection_dispatches_nothing():
    adapter = BatchAdapter()
    core = GrounderCore(adapter)
    observe_ref(core, "s-1", "n1")

    for bad in ([], [{"op": "focus"}] * 17, ["click", {"op": "focus"}]):
        out = core.act(bad)
        assert out["error"]["code"] == "invalid_argument", (bad, out)
    assert adapter.dispatched == []
    core.close()


def test_mixed_surfaces_rejected_before_second_dispatch():
    pages = {"s-1": make_page(base_elements()), "s-2": make_page(base_elements())}
    adapter = BatchAdapter(pages)
    core = GrounderCore(adapter)
    ref1 = observe_ref(core, "s-1", "n1")
    ref_other = observe_ref(core, "s-2", "n1")

    out = core.act([{"op": "click", "ref": ref1}, {"op": "click", "ref": ref_other}])
    assert "error" not in out, out
    data = out["data"]
    assert data["status"] == "stopped"
    assert data["steps"][0]["status"] == "settled"
    assert data["steps"][1]["error"]["code"] == "wrong_surface"
    assert len(adapter.dispatched) == 1
    core.close()


def test_single_action_object_still_uses_full_receipt():
    adapter = BatchAdapter()
    core = GrounderCore(adapter)
    ref1 = observe_ref(core, "s-1", "n1")

    out = core.act({"op": "click", "ref": ref1})
    assert "error" not in out, out
    assert out["data"]["dispatched"] is True
    assert "view" in out["data"]  # full single-act receipt, not the compact batch step shape
    core.close()


BATCH_HTML = """<!doctype html><title>Batch Page</title><main>
<button id="first">First action</button>
<button id="second">Second action</button>
</main>"""


class BatchHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        payload = BATCH_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        return


@pytest.fixture(scope="module")
def batch_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), BatchHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_mcp_stdio_act_schema_split_and_batch_calls_succeed(batch_server):
    client = SyncMCP().start()
    try:
        tools_future = asyncio.run_coroutine_threadsafe(client.session.list_tools(), client.loop)
        tools = tools_future.result(timeout=10)
        act_tool = next(tool for tool in tools.tools if tool.name == "act")
        schema_text = json.dumps(act_tool.inputSchema)
        assert "anyOf" not in schema_text
        properties = act_tool.inputSchema["properties"]
        assert properties["action"]["type"] == "object"
        assert properties["actions"]["type"] == "array"
        assert properties["actions"]["minItems"] == 1 and properties["actions"]["maxItems"] == 16

        opened = call(client, "open", {"destination": f"{batch_server}/"})
        assert "error" not in opened, opened
        snap = call(client, "snapshot", {})
        assert "error" not in snap, snap
        controls = snap["data"].get("navigation", []) + snap["data"].get("other_controls", [])
        refs = [item["ref"] for item in controls if item.get("ref")][:2]
        assert len(refs) == 2, snap["data"]

        out = call(client, "act", {"action": [{"op": "click", "ref": refs[0]}, {"op": "click", "ref": refs[1]}]})
        assert "error" not in out, out
        assert out["data"]["status"] == "completed"
        assert [step["status"] for step in out["data"]["steps"]] == ["settled", "settled"]

        batch = call(client, "act", {"actions": [{"op": "key", "chord": "TAB"}]})
        assert "error" not in batch, batch
        assert batch["data"]["status"] == "completed"
    finally:
        client.close()


def test_mcp_stdio_act_bare_op_shape_is_forgiven(batch_server):
    """Agents send one bare op at the top level; it must dispatch instead of erroring."""
    client = SyncMCP().start()
    try:
        opened = call(client, "open", {"destination": f"{batch_server}/"})
        assert "error" not in opened, opened
        snap = call(client, "snapshot", {})
        controls = snap["data"].get("navigation", []) + snap["data"].get("other_controls", [])
        refs = [item["ref"] for item in controls if item.get("ref")]
        assert refs, snap["data"]

        bare = call(client, "act", {"op": "click", "ref": refs[0]})
        assert "error" not in bare, bare
        assert bare["data"]["status"] in {"settled", "completed"}

        singular_batch = call(client, "act", {"action": [{"op": "key", "chord": "TAB"}]})
        assert "error" not in singular_batch, singular_batch
        assert singular_batch["data"]["status"] == "completed"
    finally:
        client.close()


def test_batch_wait_ms_settles():
    adapter = BatchAdapter()
    core = GrounderCore(adapter)
    out = core.act([{"op": "wait", "ms": 30}])
    assert "error" not in out, out
    assert out["data"]["status"] == "completed"
    assert out["data"]["steps"][0]["op"] == "wait"
    assert out["data"]["steps"][0]["status"] == "settled"
    core.close()


def test_batch_wait_text_match_and_timeout():
    adapter = BatchAdapter()
    core = GrounderCore(adapter)
    out = core.act([{"op": "wait", "text": "idle", "timeout_ms": 500}])
    assert out["data"]["steps"][0].get("wait_matched") is True
    out2 = core.act([{"op": "wait", "text": "never-present-xyz", "timeout_ms": 120}])
    assert out2["data"]["steps"][0].get("wait_timeout") is True
    core.close()


@pytest.mark.parametrize("wait", [
    {"op": "wait", "ms": 1},
    {"op": "wait", "text": "idle", "timeout_ms": 100},
    {"op": "wait", "text": "absent", "gone": True, "timeout_ms": 1},
])
def test_uia_single_wait_uses_batch_wait_path(wait):
    adapter = BatchDesktopAdapter()
    adapter.name = "uia"
    core = GrounderCore(adapter)
    try:
        out = core.act(wait)
        assert "error" not in out, out
        assert out["data"]["steps"][0]["op"] == "wait"
        assert out["data"]["status"] == "completed"
    finally:
        core.close()


def test_batch_wait_invalid_shape_stops_batch():
    adapter = BatchAdapter()
    core = GrounderCore(adapter)
    out = core.act([{"op": "wait"}])
    assert out["data"]["steps"][0]["status"] == "failed"
    assert out["data"]["steps"][0]["error"]["code"] == "invalid_argument"
    assert out["data"]["steps"][0]["op"] == "wait"
    core.close()


def test_uia_batch_ref_rebinds_only_to_one_exact_identity_after_node_change():
    from grounder.records import Element, Page
    from grounder_tool.server.core import GrounderCore
    from grounder_tool.server.refs import SurfaceState, commit_page, make_ref, ref_for_element

    def page(node_id):
        return Page(
            page_id=node_id, url="uia://Fixture", site="", title="Fixture",
            viewport=[800, 600], doc_size=[800, 600],
            elements=[Element(1, "button", "Apply", node_id=node_id, context="Settings", tag="Button")],
            collections=[], lang="en",
        )

    class Adapter:
        name = "uia"
        capabilities = {"click": True}

        def extract(self, surface):
            return None

        def close(self):
            pass

        def resolve(self, surface, node):
            return {"enabled": True}

    state = SurfaceState("uia-1", "uia", "desktop.window")
    commit_page(state, page("uia-h1"))
    ref = make_ref(state.id, state.revision, "uia-h1")
    commit_page(state, page("uia-h2"))
    adapter = Adapter()
    core = GrounderCore(adapter)
    core.states[state.id] = state

    spec, node, resolution = core._resolve_action_target(state, adapter, state.page, {"op": "click", "ref": ref}, strict_refs=True)

    assert node == "uia-h2"
    assert spec["ref"] == ref_for_element(state, state.page.elements[0])
    assert resolution["re_resolved"] is True
    assert resolution["identity_match"] == "exact_role_label_context"
    core.close()


def test_uia_batch_ref_does_not_rebind_when_identity_is_ambiguous():
    from grounder.records import Element, Page
    from grounder_tool.server.core import GrounderCore
    from grounder_tool.server.errors import ServerError
    from grounder_tool.server.refs import SurfaceState, commit_page, make_ref

    def page(elements):
        return Page(
            page_id="fixture", url="uia://Fixture", site="", title="Fixture",
            viewport=[800, 600], doc_size=[800, 600], elements=elements, collections=[], lang="en",
        )

    class Adapter:
        name = "uia"
        capabilities = {"click": True}

        def extract(self, surface):
            return None

        def close(self):
            pass

        def resolve(self, surface, node):
            return {"enabled": True}

    old = Element(1, "button", "Apply", node_id="uia-h1", context="Settings", tag="Button")
    state = SurfaceState("uia-1", "uia", "desktop.window")
    commit_page(state, page([old]))
    ref = make_ref(state.id, state.revision, old.node_id)
    commit_page(state, page([
        Element(1, "button", "Apply", node_id="uia-h2", context="Settings", tag="Button"),
        Element(2, "button", "Apply", node_id="uia-h3", context="Settings", tag="Button"),
    ]))
    adapter = Adapter()
    core = GrounderCore(adapter)
    core.states[state.id] = state
    with pytest.raises(ServerError, match="ambiguous") as caught:
        core._resolve_action_target(state, adapter, state.page, {"op": "click", "ref": ref}, strict_refs=True)
    assert caught.value.code == "stale_revision"
    core.close()


def test_stale_uia_coordinate_frame_recovery_uses_snapshot_not_screenshot():
    from grounder_tool.server.core import GrounderCore
    from grounder_tool.server.errors import ServerError
    from grounder_tool.server.refs import SurfaceState
    from grounder_tool.server.safety import SafetyPolicy

    core = GrounderCore(BatchAdapter())
    core.safety_policy = SafetyPolicy(allow_desktop_click_at=True)
    state = SurfaceState("uia-1", "uia", "desktop.window")
    state.revision = 2
    try:
        core._validate_desktop_click_at(state, 1, {"op": "click_at"})
    except ServerError as exc:
        assert exc.code == "stale_revision"
        assert exc.recovery["corrected_call"] == {
            "tool": "snapshot", "arguments": {"surface": "uia-1"}
        }
    else:
        raise AssertionError("missing coordinate frame should fail")
    core.close()


def test_ax_coordinate_frame_error_keeps_existing_recovery_shape():
    from grounder_tool.server.core import GrounderCore
    from grounder_tool.server.errors import ServerError
    from grounder_tool.server.refs import SurfaceState
    from grounder_tool.server.safety import SafetyPolicy

    core = GrounderCore(BatchAdapter())
    core.safety_policy = SafetyPolicy(allow_desktop_click_at=True)
    state = SurfaceState("ax-1", "ax", "desktop.window")
    try:
        core._validate_desktop_click_at(state, 0, {"op": "click_at"})
    except ServerError as exc:
        assert exc.code == "invalid_argument"
        assert "corrected_call" not in exc.recovery
    else:
        raise AssertionError("missing coordinate frame should fail")
    core.close()


def test_web_batch_that_navigates_reports_arrival_not_element_diffs():
    adapter = BatchAdapter()
    many = [Element(i, "link", f"Item {i}", node_id=f"n{i}", source="dom") for i in range(3, 60)]
    adapter.pages["s-1"] = make_page([
        Element(0, "combobox", "Search", node_id="n1", source="dom"),
        Element(1, "button", "Go", node_id="n2", source="dom"), *many,
    ])

    def effect(surface, action, node_id):
        if action.get("op") == "type" and action.get("submit"):
            moved = [Element(i, "button", f"Other {i}", node_id=f"n{i}", source="dom") for i in range(3, 60)]
            adapter.pages[surface] = make_page(
                [Element(0, "combobox", "Search", node_id="n1", source="dom", value="case"), *moved],
                url=URL + "/search?q=case", title="Search results for: case",
            )

    adapter.effect = effect
    core = GrounderCore(adapter)
    ref = observe_ref(core, "s-1", "n1")
    out = core.act([{"op": "click", "ref": ref}, {"op": "type", "ref": ref, "text": "case", "submit": True}], detail="compact")
    assert "error" not in out, out
    data = out["data"]
    assert data["url"].endswith("/search?q=case") and data["title"] == "Search results for: case"
    assert "url changed" in data["changed"]
    assert "entries" not in data["record_diff"] and data["record_diff"]["changed"] is True
    assert len(json.dumps(out)) < 3000
    core.close()


def test_web_batch_without_navigation_keeps_its_diff_entries():
    adapter = BatchAdapter()

    def effect(surface, action, node_id):
        elements = base_elements()
        elements[2] = Element(2, "static", "busy", node_id="n3", source="dom")
        adapter.pages[surface] = make_page(elements)

    adapter.effect = effect
    core = GrounderCore(adapter)
    ref1 = observe_ref(core, "s-1", "n1")
    out = core.act([{"op": "click", "ref": ref1}], detail="compact")
    assert "error" not in out, out
    assert out["data"]["record_diff"].get("entries")
    core.close()


def test_ref_less_web_act_before_any_read_carries_the_snapshot_once():
    core = GrounderCore(BatchAdapter())
    first = core.act({"op": "hover"})
    assert first["error"]["code"] == "invalid_argument"
    snapshot = first["error"]["recovery"]["snapshot"]
    refs = [item["ref"] for item in snapshot["other_controls"]]
    assert "s-1:r1:n1" in refs
    assert "error" not in core.act({"op": "click", "ref": refs[0]})
    second = GrounderCore(BatchAdapter())
    second.act({"op": "hover"})
    assert "recovery" not in second.act({"op": "click"})["error"]
    second.close()
    core.close()


def test_web_read_rows_waits_briefly_for_a_collection_that_loads_after_a_click():
    adapter = BatchAdapter()
    reviews = Collection(
        id="list-1", kind="list", label="Customer Reviews", columns=[{"id": "author", "label": "Author"}],
        rows=[Row("r1", key_quality="source_id", cells=[Cell("author", "Ann")])],
        coverage={"seen": 1, "total": 1, "complete": True},
    )
    extracts = {"n": 0}
    original = adapter.extract

    def extract(surface):
        extracts["n"] += 1
        page = original(surface)
        if extracts["n"] >= 3:  # the rows render a moment after the first read
            return make_page(page.elements, [reviews])
        return page

    adapter.extract = extract
    core = GrounderCore(adapter)
    core.observe("s-1")
    out = core.read_rows(collection="Customer Reviews", scope="visible")
    assert "error" not in out, out
    assert out["data"]["rows"] == [["Ann"]]
    missing = GrounderCore(BatchAdapter())
    missing.observe("s-1")
    assert missing.read_rows(collection="Customer Reviews")["error"]["code"] == "unknown_collection"
    missing.close()
    core.close()
