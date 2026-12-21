from __future__ import annotations

import re

import pytest

from grounder.records import Element, Page
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.errors import ServerError
from grounder_tool.server.refs import SurfaceState
from grounder_tool.server.uia_serialization import compact_uia_act_receipt


def page(*elements: Element, title: str = "Dialog") -> Page:
    return Page("p", "uia://" + title, "", title, [800, 600], [800, 600], list(elements))


def test_ref_less_type_reports_focus_and_verifies_only_matching_value():
    focused = _focus_control("Edit", "Name", value="A1", window_title="Dialog")
    focus = GrounderCore._focused_control_readback(page(), focused)
    assert focus == {"role": "edit", "name": "Name", "value": "A1"}
    assert GrounderCore._focused_type_verification(focus, "A1") == (True, "focused control readback matches typed text")
    assert GrounderCore._focused_type_verification(focus, "B2")[0] is False
    multiline = {"role": "document", "label": "Sheet", "value": "A1\n10"}
    assert GrounderCore._focused_type_verification(multiline, "10") is None
    assert GrounderCore._focused_type_verification(multiline, "x") is None
    assert GrounderCore._focused_type_verification(multiline, "xyz")[0] is False
    assert GrounderCore._focused_type_verification(multiline, "A1\n10")[0] is True
    assert GrounderCore._focused_type_verification({"role": "textbox"}, "x") is None


def test_document_focus_readback_includes_name_value_and_final_newline():
    focused = _focus_control("Document", "A4", value="1285\n473\n690\n", window_title="Dialog")
    assert GrounderCore._focused_control_readback(page(), focused) == {
        "role": "document", "name": "A4", "value": "1285\n473\n690\n",
        "ends_with_newline": True,
    }


def _focus_control(role, name, *, value=None, window_title="Dialog"):
    class TopWindow:
        def window_text(self):
            return window_title

        element_info = type("Info", (), {"name": window_title})()

    class Focused:
        element_info = type("Info", (), {"control_type": role, "name": name})()

        def window_text(self):
            return name

        def top_level_parent(self):
            return TopWindow()

    focused = Focused()
    if value is not None:
        focused.iface_value = type("Value", (), {"CurrentValue": value})()
    return focused


def test_focus_readback_uses_real_focus_and_marks_a_different_window(monkeypatch):
    focused = _focus_control("TabItem", "Welcome", window_title="Welcome to LibreOffice!")
    monkeypatch.setattr(GrounderCore, "_system_keyboard_focus", staticmethod(lambda: focused))
    readback = GrounderCore._focused_control_readback(page(title="Untitled 1 — LibreOffice Calc"))
    assert readback == {
        "role": "tabitem", "name": "Welcome", "value_unavailable": True,
        "focus_window": "Welcome to LibreOffice!",
    }


def test_focus_readback_marks_name_only_grid_cell_value_unavailable():
    focused = _focus_control("DataItem", "A1", window_title="Sheet1")
    readback = GrounderCore._focused_control_readback(page(title="Sheet1"), focused)
    assert readback == {"role": "dataitem", "name": "A1", "value_unavailable": True}


def test_focus_readback_from_another_window_cannot_verify_typed_text():
    readback = GrounderCore._focused_control_readback(page(title="Calc"), {
        "role": "edit", "name": "Welcome", "value": "1285", "_window_title": "Welcome to LibreOffice!",
    })
    assert readback["focus_window"] == "Welcome to LibreOffice!"
    assert GrounderCore._focused_type_verification(readback, "1285") is None


def test_focus_readback_includes_bounded_value_pattern_text():
    value = "x" * 500
    focused = _focus_control("Edit", "File name:", value=value, window_title="Open")
    readback = GrounderCore._focused_control_readback(page(title="Open"), focused)
    assert readback["role"] == "edit"
    assert readback["name"] == "File name:"
    assert len(readback["value"]) <= 120
    assert "value_unavailable" not in readback


def test_name_box_and_formula_bar_add_live_cell_readback(monkeypatch):
    core = GrounderCore.__new__(GrounderCore)
    controls = page(
        Element(0, "combobox", "Name Box", node_id="name-box"),
        Element(1, "edit", "Input line", node_id="formula"),
    )
    monkeypatch.setattr(GrounderCore, "_system_keyboard_focus", staticmethod(lambda *, include_cell=False: {
        "role": "grid", "name": "A4", "value_unavailable": True,
        "_cell_readback": {"ref": "A4", "content": "=SUM(A1:A3)"} if include_cell else None,
    }))
    data = {"readback": {}}
    core._add_focus_readback(data, controls, {"op": "type", "text": "=SUM(A1:A3)"})
    assert data["readback"]["cell"] == {"ref": "A4", "content": "=SUM(A1:A3)"}
    assert data["verified"] is True
    assert data["focus_readback"] == {"role": "grid", "name": "A4", "cell": {"ref": "A4", "content": "=SUM(A1:A3)"}}


def test_cell_readback_is_omitted_without_name_box_or_when_focus_read_times_out(monkeypatch):
    core = GrounderCore.__new__(GrounderCore)
    controls = page(Element(0, "edit", "Input line", node_id="formula"))
    calls = []
    monkeypatch.setattr(GrounderCore, "_system_keyboard_focus", staticmethod(lambda *, include_cell=False: calls.append(include_cell) or {
        "role": "edit", "name": "Input line", "value_unavailable": True,
        "_cell_readback": {"ref": "A4", "content": "=SUM(A1:A3)"},
    }))
    data = {}
    core._add_focus_readback(data, controls, {"op": "key", "chord": "ENTER"})
    assert calls == [False]
    assert "cell" not in data.get("readback", {})

    monkeypatch.setattr(GrounderCore, "_system_keyboard_focus", staticmethod(lambda *, include_cell=False: None))
    timed_out = {}
    core._add_focus_readback(timed_out, page(
        Element(0, "combobox", "Name Box", node_id="name-box"),
        Element(1, "edit", "Formula", node_id="formula"),
    ), {"op": "type", "text": "x"})
    assert "cell" not in timed_out.get("readback", {})


def test_dialog_summary_uses_only_recorded_values_and_replacement_title():
    core = GrounderCore.__new__(GrounderCore)
    core._dialog_control_history = {"uia-dialog": {"r1:n2": {"ref": "r1:n2", "label": "Format", "selected": True}}}
    core._sync_surfaces = lambda: [{"id": "uia-main", "title": "report.ods", "path": "C:/docs/report.ods", "adapter": "uia", "app": "42"}]
    core.adapters = {"uia": type("A", (), {"_surfaces": {"uia-dialog": {"app": "42"}}})()}
    core.states = {}
    closed = GrounderCore._dialog_close_summary(
        core, SurfaceState("uia-dialog", "uia", "desktop.window"),
        page(Element(1, "button", "Save", node_id="save")), page(title="report.ods"),
        {"op": "click"}, "save", {"dialog_text": "Save As"},
        [{"surface": "uia-main", "title": "report.ods", "path": "C:/docs/report.ods"}],
    )
    assert closed["title"] == "Save As"
    assert closed["button"] == "Save"
    assert closed["last_value_status"] == "last value before close"
    assert closed["last_values"][0]["selected"] is True
    assert "ref" not in closed["last_values"][0]
    assert closed["document_title"] == "report.ods"
    assert closed["document_path"] == "C:/docs/report.ods"
    assert closed["replacement_surface"] == {"surface": "uia-main", "title": "report.ods"}
    assert "uia-dialog" not in core._dialog_control_history


def test_dialog_summary_states_parent_title_unchanged_after_save_as_close():
    core = GrounderCore.__new__(GrounderCore)
    core._dialog_control_history = {}
    core._sync_surfaces = lambda: []
    core.adapters = {"uia": type("A", (), {"_surfaces": {}})()}
    core.states = {}
    before = page(Element(1, "button", "Save", node_id="save"), title="Untitled 1.ods")
    closed = GrounderCore._dialog_close_summary(
        core, SurfaceState("uia-save", "uia", "desktop.window"), before,
        page(title="Untitled 1.ods"), {"op": "click"}, "save", {"dialog_text": "Save As"}, [],
    )
    assert closed["parent_title_unchanged"] is True
    assert "document_title" not in closed
    assert "document_path" not in closed


def test_batch_step_preserves_dialog_close_summary():
    summary = {"title": "Preferences", "button": "Save", "parent_title_unchanged": True}
    step = GrounderCore._slim_batch_step({
        "action": "click", "status": "settled", "surface_closed": True, "dialog_closed": summary,
    }, uia=True)
    assert step["dialog_closed"] == summary
    newline_step = GrounderCore._slim_batch_step({
        "action": "replace_text", "status": "settled", "ends_with_newline": True,
    }, uia=True)
    assert newline_step["ends_with_newline"] is True


def test_surface_closure_creates_dialog_summary_for_single_and_batch_receipts():
    core = GrounderCore.__new__(GrounderCore)
    core._dialog_control_history = {"uia-dialog": {}}
    core._sync_surfaces = lambda: []
    core.adapters = {"uia": type("A", (), {"_surfaces": {}})()}
    core.states = {}
    before = page(Element(1, "button", "Save", node_id="save"), title="Preferences")
    after = page(title="Preferences")
    data = {}
    core._add_dialog_closed_receipt(
        data, SurfaceState("uia-dialog", "uia", "desktop.window"), before, after,
        {"op": "click"}, "save", True, {}, {}, [],
    )
    assert data["dialog_closed"]["button"] == "Save"
    batch_step = GrounderCore._slim_batch_step({
        "action": "click", "status": "settled", **data,
    }, uia=True)
    assert batch_step["dialog_closed"] == data["dialog_closed"]


def test_surface_id_as_ref_recovers_with_snapshot_call():
    core = GrounderCore.__new__(GrounderCore)
    state = SurfaceState("uia-1", "uia", "desktop.window")
    with pytest.raises(ServerError) as err:
        core._resolve_action_target(state, object(), page(), {"op": "click", "ref": "uia-1"})
    assert err.value.code == "invalid_ref"
    assert err.value.recovery["next_call"] == {"tool": "snapshot", "arguments": {"surface": "uia-1"}}


def test_owned_edit_dialog_receipt_offers_v2_ok_button_and_done_warning():
    from grounder_tool.server.adapter import DesktopAdapter

    dialog_page = page(
        Element(1, "edit", "Value", node_id="edit", value="0x1"),
        Element(2, "button", "OK", node_id="ok"),
        title="Edit DWORD",
    )

    class Adapter(DesktopAdapter):
        name = "uia"

        def surfaces(self):
            return [
                {"id": "uia-parent", "kind": "desktop.window", "title": "Registry Editor", "handle": 11, "pid": 42},
                {"id": "uia-dialog", "kind": "desktop.window", "title": "Edit DWORD", "handle": 22,
                 "owner_handle": 11, "pid": 42, "class_name": "#32770", "active": True},
            ]

        def snapshot(self, surface):
            return dialog_page

        def act(self, surface, action, node_id=None):
            return {}

        def open_target(self, kind, target, disposition="current"):
            return "uia-dialog"

        def crop_bounds(self, surface, node_id):
            return None

    core = GrounderCore(Adapter())
    core._sync_surfaces()
    state = core.states["uia-dialog"]
    state.page = dialog_page
    receipt = core._pending_dialog_receipt(state, {"op": "type", "text": "42"}, "edit", dialog_page)
    assert receipt["title"] == "Edit DWORD"
    assert receipt["button"] == "OK"
    assert receipt["next_call"]["tool"] == "act"
    assert set(receipt["next_call"]["arguments"]) == {"action"}
    assert receipt["next_call"]["arguments"]["action"]["op"] == "click"
    assert receipt["next_call"]["arguments"]["action"]["ref"]
    import asyncio
    from grounder_tool.server.mcp_app import build_mcp

    mcp, pool = build_mcp(core, profile="full")
    try:
        schemas = {tool.name: tool.inputSchema for tool in asyncio.run(mcp.list_tools())}
        call = receipt["next_call"]
        assert call["tool"] in schemas
        assert set(call["arguments"]) <= set(schemas[call["tool"]]["properties"])
        from grounder_tool.server.navigation_model import Destination

        find_call = GrounderCore._open_next_call(
            "ambiguous", state, Destination(("census-note.txt",), kind="file"), None,
        )
        assert find_call["tool"] in schemas
        assert set(find_call["arguments"]) <= set(schemas[find_call["tool"]]["properties"])
    finally:
        pool.shutdown()

    done = core.done({"completed": True})
    assert done["data"]["acknowledged"] is True
    warning = done["data"]["warnings"][0]
    assert warning["kind"] == "pending_dialog"
    assert warning["next_call"]["tool"] == "act"
    assert "check" not in done["data"]


def test_pending_dialog_ignores_unowned_or_foreign_process_windows():
    core = GrounderCore.__new__(GrounderCore)
    core._last_live_surfaces = [
        {"id": "uia-dialog", "title": "Edit", "handle": 22, "owner_handle": 11, "pid": "88", "class_name": "#32770"},
        {"id": "uia-parent", "title": "App", "handle": 11, "pid": "42"},
    ]
    state = SurfaceState("uia-dialog", "uia", "desktop.window")
    dialog_page = page(Element(1, "edit", "Value", node_id="edit"), Element(2, "button", "OK", node_id="ok"))
    core._pending_dialog_edits = {}
    assert core._pending_dialog_receipt(state, {"op": "type", "text": "x"}, "edit", dialog_page) is None


def test_ambiguous_open_offers_current_surface_find_recovery():
    from grounder_tool.server.navigation_model import Destination

    state = SurfaceState("uia-1", "uia", "desktop.window")
    next_call = GrounderCore._open_next_call(
        "ambiguous", state,
        Destination(("Navigation Pane", "census-note.txt"), kind="file"), None,
    )
    assert next_call == {
        "tool": "find", "arguments": {"surface": "uia-1", "subgoal": "census-note.txt"},
    }
    web_call = GrounderCore._open_next_call(
        "ambiguous", SurfaceState("web-1", "web", "browser.tab"),
        Destination(("orders",), kind="url"), None,
    )
    assert web_call == {
        "tool": "open", "arguments": {
            "destination": {"path": ["orders"], "kind": "url"},
            "note": "choose a candidate ref/parent before retrying",
        },
    }


def test_stale_revision_rebind_requires_unique_identity(monkeypatch):
    import grounder_tool.server.core as core_module

    core = GrounderCore.__new__(GrounderCore)
    state = SurfaceState("uia-1", "uia", "desktop.window")
    live = Element(2, "button", "Save", node_id="n2")
    calls = []

    def validate(_state, _adapter, ref, _recover, *, strict):
        calls.append(strict)
        if len(calls) == 1:
            raise ServerError("stale_revision", "revision changed")
        return live, {"re_resolved": True, "identity_match": "exact_role_label_context"}, "n2"

    monkeypatch.setattr(core_module, "validate_ref", validate)
    spec, node, resolution = core._resolve_action_target(
        state, object(), page(live), {"op": "click", "ref": "uia-1:r1:n1"}, strict_refs=False,
    )
    assert calls == [False, False]
    assert node == "n2" and resolution["re_resolved"]
    assert spec["re_resolved"] is True


def test_stale_revision_fuzzy_candidate_returns_original_error(monkeypatch):
    import grounder_tool.server.core as core_module

    core = GrounderCore.__new__(GrounderCore)
    state = SurfaceState("uia-1", "uia", "desktop.window")
    calls = 0

    def validate(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ServerError("stale_revision", "revision changed")
        return Element(2, "button", "Save", node_id="n2"), {"re_resolved": True, "identity_match": "recorded_visible_identity"}, "n2"

    monkeypatch.setattr(core_module, "validate_ref", validate)
    with pytest.raises(ServerError, match="revision changed") as err:
        core._resolve_action_target(state, object(), page(), {"op": "click", "ref": "uia-1:r1:n1"})
    assert err.value.code == "stale_revision"


def test_two_exact_candidates_fail_closed(monkeypatch):
    import grounder_tool.server.core as core_module

    core = GrounderCore.__new__(GrounderCore)
    state = SurfaceState("uia-1", "uia", "desktop.window")
    calls = 0

    def validate(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ServerError("stale_revision", "revision changed")
        raise ServerError("stale_ref", "two exact candidates remain")

    monkeypatch.setattr(core_module, "validate_ref", validate)
    with pytest.raises(ServerError, match="two exact candidates") as err:
        core._resolve_action_target(state, object(), page(), {"op": "click", "ref": "uia-1:r1:n1"})
    assert err.value.code == "stale_ref"


def test_act_compaction_keeps_refs_and_reports_only_current_changed_state():
    ref = "uia-1:r2:n1"
    data = {
        "title": "Dialog",
        "state_changes": [{"ref": ref, "role": "checkbox", "label": "Keep", "changes": {"checked": {"before": False, "after": True}}}],
        "post_state": {"title": "Dialog", "collections": [{"name": "Rows", "rows": [{"label": "x", "ref": ref}, {"label": "x", "ref": ref}], "selected": ["x", "x"]}]},
    }
    compact = compact_uia_act_receipt(data, "uia-1")
    assert compact["state_changes"][0]["changes"]["checked"] == {"after": True}
    assert compact["state_changes"][0]["ref"] == ref
    assert "title" not in compact["post_state"]
    # Act receipts no longer copy collection rows; read_rows returns them on demand.
    collection = compact["post_state"]["collections"][0]
    assert collection["rows"] == "changed"
    assert collection["next_call"]["tool"] == "read_rows"


def test_new_window_receipt_filters_other_process_and_includes_button_refs():
    core = GrounderCore.__new__(GrounderCore)
    parent = SurfaceState("uia-parent", "uia", "desktop.window")
    child = SurfaceState("uia-child", "uia", "desktop.window", page=page(Element(3, "button", "End task", node_id="b1"), title="Confirm"))
    core.states = {"uia-parent": parent, "uia-child": child}
    core.adapters = {"uia": type("A", (), {"_surfaces": {"uia-parent": {"app": "42", "handle": 11}}})()}
    core._sync_surfaces = lambda: [
        {"id": "uia-child", "title": "Confirm", "adapter": "uia", "app": "42", "rect": [0, 0, 500, 300], "owner_handle": 11},
        {"id": "uia-foreign", "title": "Other", "adapter": "uia", "app": "88"},
    ]
    opened = core.windows_opened_since({"uia-parent"}, parent_surface="uia-parent")
    assert len(opened) == 1 and opened[0]["title"] == "Confirm"
    assert re.fullmatch(r"u[0-9a-z]{2}:[0-9a-z]{3}", opened[0]["buttons"][0]["ref"])
    assert {key: value for key, value in opened[0]["buttons"][0].items() if key != "ref"} == {
        "role": "button", "label": "End task",
    }


def test_preexisting_uncached_window_is_not_reported_as_opened():
    core = GrounderCore.__new__(GrounderCore)
    core.states = {}
    core.adapters = {}
    core._sync_surfaces = lambda: pytest.fail("empty before-set must skip detection")
    assert core.windows_opened_since(set()) == []

    core._sync_surfaces = lambda: [{"id": "uia-preexisting", "title": "Already open", "adapter": "uia"}]
    assert core.windows_opened_since({"uia-preexisting"}) == []


def test_new_small_dialog_extracts_synchronously_on_calling_thread():
    import threading

    core = GrounderCore.__new__(GrounderCore)
    parent = SurfaceState("uia-parent", "uia", "desktop.window")
    child = SurfaceState("uia-child", "uia", "desktop.window")
    core.states = {"uia-parent": parent, "uia-child": child}
    caller_thread = threading.get_ident()
    extract_threads = []

    class Adapter:
        _surfaces = {"uia-parent": {"app": "42", "handle": 11}}

        def extract(self, surface):
            extract_threads.append(threading.get_ident())
            return page(Element(3, "button", "Confirm", node_id="b1"), title="Confirm")

    adapter = Adapter()
    core.adapters = {"uia": adapter}
    core._sync_surfaces = lambda: [{
        "id": "uia-child", "title": "Confirm", "adapter": "uia", "app": "42",
        "rect": [0, 0, 500, 300], "owner_handle": 11,
    }]
    opened = core.windows_opened_since({"uia-parent"}, parent_surface="uia-parent")
    assert extract_threads == [caller_thread]
    assert opened[0]["buttons"][0]["label"] == "Confirm"


def test_new_save_format_dialog_offers_matching_extension_button():
    core = GrounderCore.__new__(GrounderCore)
    parent = SurfaceState("uia-parent", "uia", "desktop.window")
    dialog_page = page(
        Element(0, "button", "Keep current format", node_id="keep"),
        Element(1, "button", "Use ODF Format!", node_id="odf"),
        title="Confirm File Format",
    )
    dialog = SurfaceState("uia-dialog", "uia", "desktop.window", page=dialog_page)
    core.states = {"uia-parent": parent, "uia-dialog": dialog}
    core.adapters = {"uia": type("A", (), {"_surfaces": {"uia-parent": {"app": "42", "handle": 11}}})()}
    core._save_as_requested_extension = {"uia-parent": ".ods"}
    core._sync_surfaces = lambda: [{
        "id": "uia-dialog", "title": "Confirm File Format", "app": "42", "owner_handle": 11,
        "rect": [10, 10, 500, 300], "class_name": "#32770",
    }]

    opened = core.windows_opened_since({"uia-parent"}, parent_surface="uia-parent")
    assert opened[0]["buttons"][0]["label"] == "Use ODF Format!"
    assert opened[0]["next_call"] == {
        "tool": "act", "arguments": {"action": {"op": "click", "ref": opened[0]["buttons"][0]["ref"]}},
    }
    assert core._save_as_requested_extension == {}


def test_post_dispatch_timing_records_extraction_phase():
    core = GrounderCore.__new__(GrounderCore)
    state = SurfaceState("uia-1", "uia", "desktop.window", page=page())
    core._extract = lambda _state, **_kwargs: page(title="Updated")
    timing = {}
    result, surface_closed, pending = core._post_dispatch_page(
        state.id, state, page(), "click", phase_timing=timing,
    )
    assert result.title == "Updated"
    assert not surface_closed and pending is None
    assert timing["extract"] >= 0


def test_act_phase_timing_is_logged_in_event_metadata_not_result_text(tmp_path):
    import asyncio
    import json
    from types import SimpleNamespace

    from mcp import types

    from demo.macapps.proxy import BenchLog, DesktopProxy, strip_phase_timing_meta
    from grounder_tool.server.core import ACT_PHASE_TIMING
    from grounder_tool.server.mcp_app import _attach_phase_timing_meta

    async def handler(_request):
        timing = ACT_PHASE_TIMING.get()
        if timing is not None:
            timing.update({"dispatch_ms": 4.0, "settle_ms": 2.0, "extract_ms": 7.0, "receipt_ms": 1.0})
        return types.ServerResult(types.CallToolResult(content=[types.TextContent(type="text", text='{"kind":"act"}')]))

    fake_mcp = SimpleNamespace(_mcp_server=SimpleNamespace(request_handlers={types.CallToolRequest: handler}))
    request = types.CallToolRequest(params=types.CallToolRequestParams(name="act", arguments={}))
    _attach_phase_timing_meta(fake_mcp)
    default_result = asyncio.run(fake_mcp._mcp_server.request_handlers[types.CallToolRequest](request))
    assert default_result.root.meta is None

    _attach_phase_timing_meta(fake_mcp, enabled=True)
    result = asyncio.run(fake_mcp._mcp_server.request_handlers[types.CallToolRequest](request))
    call_result = result.root
    assert call_result.content[0].text == '{"kind":"act"}'
    assert call_result.meta["tiny_grounder_phase_ms"]["extract_ms"] == 7.0

    log = BenchLog(tmp_path / "server.jsonl", "task", "goal", "tiny", 10)
    log.calls = 1
    proxy = DesktopProxy(child=None, log=log, forbidden=[])
    proxy.record("act", {}, call_result, 20.0)
    log.fh.close()
    event = json.loads((tmp_path / "server.jsonl").read_text().splitlines()[0])
    assert event["dispatch_ms"] == 4.0
    assert event["settle_ms"] == 2.0
    assert event["extract_ms"] == 7.0
    assert event["receipt_ms"] == 1.0
    cleaned = strip_phase_timing_meta(call_result)
    assert cleaned.meta is None
    assert "tiny_grounder_phase_ms" not in cleaned.content[0].text


def test_phase_meta_is_opt_in_and_isolated_between_concurrent_requests():
    import asyncio
    from types import SimpleNamespace

    from mcp import types

    from demo.winapps.tools import tool_spec
    from grounder_tool.server.core import ACT_PHASE_TIMING
    from grounder_tool.server.mcp_app import _attach_phase_timing_meta, parse_args

    assert parse_args(["--desktop-only"]).phase_meta is False
    assert parse_args(["--desktop-only", "--phase-meta"]).phase_meta is True
    assert "--phase-meta" in tool_spec("tiny-grounder").launch

    async def handler(request):
        value = float(request.params.arguments["value"])
        timing = ACT_PHASE_TIMING.get()
        assert timing is not None
        timing["extract_ms"] = value
        await asyncio.sleep(0)
        return types.ServerResult(types.CallToolResult(content=[types.TextContent(type="text", text="{}")]))

    fake_mcp = SimpleNamespace(_mcp_server=SimpleNamespace(request_handlers={types.CallToolRequest: handler}))
    _attach_phase_timing_meta(fake_mcp, enabled=True)

    async def run_pair():
        calls = [
            types.CallToolRequest(params=types.CallToolRequestParams(name="act", arguments={"value": value}))
            for value in (3, 9)
        ]
        return await asyncio.gather(*(fake_mcp._mcp_server.request_handlers[types.CallToolRequest](call) for call in calls))

    results = asyncio.run(run_pair())
    assert [result.root.meta["tiny_grounder_phase_ms"]["extract_ms"] for result in results] == [3, 9]


def test_combo_popup_close_does_not_create_dialog_summary():
    combo = Element(1, "combobox", "Encoding", focused=True, node_id="combo")
    before = page(combo, title="Preferences")
    assert not GrounderCore._dialog_closed_for_act(
        False, {"dialog_count": 1}, {"dialog_count": 0}, before,
        {"op": "key", "chord": "ESC"}, None,
    )


def test_step_error_compaction_keeps_recovery_next_call():
    data = {"steps": [{"error": {"code": "stale_ref", "detail": "stale", "recovery": {
        "next_call": {"tool": "snapshot", "arguments": {"surface": "uia-1"}},
        "valid_options": {"operations": ["click"]},
    }}}]}
    compact = compact_uia_act_receipt(data, "uia-1")
    assert compact["steps"][0]["error"]["recovery"]["next_call"] == {
        "tool": "snapshot", "arguments": {"surface": "uia-1"},
    }

