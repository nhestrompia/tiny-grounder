from __future__ import annotations

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.errors import ServerError
from grounder_tool.server.receipts import _compact_desktop_batch_step, compact_act_receipt, compact_desktop_error
from grounder_tool.server.snapshot_first import DEFAULT_AX_SNAPSHOT_BUDGET, DEFAULT_UIA_SNAPSHOT_BUDGET


class _Adapter:
    def __init__(self, name: str):
        self.name = name
        self.capabilities = {}

    def extract(self, surface):
        raise AssertionError("not used")


def test_snapshot_default_budgets_keep_ax_and_uia_contracts():
    assert DEFAULT_AX_SNAPSHOT_BUDGET == 1200
    assert DEFAULT_UIA_SNAPSHOT_BUDGET == 600


def test_compact_receipt_keeps_uia_diagnostics_and_omits_them_for_ax():
    data = {
        "status": "settled",
        "action": "click",
        "confirmed": ["state confirmed: Save (button)"],
        "no_progress": {"count": 2},
        "post_state": {"controls": [{"label": "Other", "checked": False}]},
    }
    ax = compact_act_receipt(data, desktop=True, uia=False)
    uia = compact_act_receipt(data, desktop=True, uia=True)
    assert "confirmed" not in ax and "no_progress" not in ax and "handles" not in ax
    assert uia["confirmed"] == data["confirmed"]
    assert uia["no_progress"] == data["no_progress"]
    assert uia["handles"]["controls"] == data["post_state"]["controls"]


def test_desktop_error_compaction_keeps_uia_recovery_only():
    error = {
        "code": "invalid_argument",
        "detail": "bad action",
        "corrected_call": {"tool": "act", "arguments": {"action": {"op": "click"}}},
        "recovery": {"action": "retry", "corrected_call": {"tool": "act"}},
    }
    assert "corrected_call" not in compact_desktop_error(error, uia=False)
    assert compact_desktop_error(error, uia=True)["corrected_call"] == error["corrected_call"]


def test_batch_step_verbs_survive_for_ax_and_uia_but_corrected_call_is_uia_only():
    step = {
        "index": 2,
        "status": "failed",
        "action": "set_checked",
        "error": {
            "code": "invalid_argument",
            "detail": "field action.ref must be string, got NoneType",
            "corrected_call": {"tool": "act"},
        },
    }
    ax = _compact_desktop_batch_step(step, uia=False)
    uia = _compact_desktop_batch_step(step, uia=True)
    assert ax["action"] == uia["action"] == "set_checked"
    assert "corrected_call" not in ax["error"]
    assert uia["error"]["corrected_call"] == {"tool": "act"}


def test_ax_error_valid_operations_drop_windows_ops_but_uia_keeps_them():
    options = {"operations": ["click", "copy_files", "move_files", "type"]}
    ax = GrounderCore(_Adapter("ax"))._error_envelope(
        "", ServerError("invalid_argument", "bad action", {"valid_options": options}), tool="act", arguments={},
    )["error"]
    uia = GrounderCore(_Adapter("uia"))._error_envelope(
        "", ServerError("invalid_argument", "bad action", {"valid_options": options}), tool="act", arguments={},
    )["error"]
    assert ax["valid_options"]["operations"] == [
        "adjust", "back", "click", "click_at", "context_menu", "drag", "expand", "fill",
        "focus", "hover", "key", "menu", "scroll", "select", "select_option", "set_checked", "type",
    ]
    assert ax["recovery"]["valid_options"]["operations"] == ax["valid_options"]["operations"]
    assert {"copy_files", "move_files"} <= set(uia["valid_options"]["operations"])


def test_ax_snapshot_keeps_every_control_example():
    """Real-data Mac A/B: the uia example dedupe also ran on ax and dropped examples main keeps."""
    from grounder.records import Element, Page
    from grounder_tool.server.refs import SurfaceState, commit_page
    from grounder_tool.server.snapshot import snapshot_data

    elements = [
        Element(1, "checkbox", "Bold", node_id="ax1", checked=False),
        Element(2, "checkbox", "Italic", node_id="ax2", checked=False),
    ]
    page = Page(page_id="p", url="ax://x", site="x", title="t", viewport=[800, 600], doc_size=[800, 600], elements=elements)
    for adapter, expected in (("ax", 2), ("uia", 1)):
        state = SurfaceState(f"{adapter}-1", adapter, "desktop.window")
        commit_page(state, page)
        data = snapshot_data(state, page, budget=3000)
        controls = [c for key in ("controls", "other_controls") for c in data.get(key) or []]
        examples = sum(1 for c in controls if "example" in c)
        assert examples == expected if adapter == "ax" else examples <= expected, (adapter, controls)


def test_navigation_trigger_projection_is_uia_only():
    from grounder.records import Element, Page
    from grounder_tool.server.refs import SurfaceState
    from grounder_tool.server.semantic import navigation_edges

    def edges(adapter: str):
        page = Page(
            page_id=f"{adapter}-1", url=f"{adapter}://Fixture", site="Fixture", title="Fixture",
            viewport=[800, 600], doc_size=[800, 600],
            elements=[Element(1, "button", "Show Sidebar", node_id="n1", enabled=True)],
        )
        return navigation_edges(page, SurfaceState(f"{adapter}-1", adapter, "desktop.window"))

    assert not edges("ax")
    uia = edges("uia")
    assert [(edge.label, edge.kind) for edge in uia] == [("Show Sidebar", "menu")]


def test_navigation_parent_compaction_is_uia_only():
    from grounder_tool.server.snapshot import _compact_navigation_payload

    payload = {"label": "Calendar", "parent": "Calendar Sources", "openable": "Calendar Sources > Calendar"}
    assert _compact_navigation_payload(payload)["parent"] == "Calendar Sources"
    assert "parent" not in _compact_navigation_payload(payload, uia=True)


def test_find_row_expansion_is_uia_only():
    from grounder.records import Cell, Collection, Row
    from grounder_tool.server.find_text import _row_match
    from grounder_tool.server.refs import SurfaceState

    cells = [Cell(column=f"c{index}", text="") for index in range(5)]
    collection = Collection(id="rows", kind="list", label="Rows", rows=[Row(key="r1", cells=cells)])
    handles = {"rows": "C1"}
    names = {"rows": "Rows"}

    ax = _row_match(SurfaceState("ax-1", "ax", "desktop.window"), names, handles, {}, (1.0, collection, collection.rows[0]), "missing")
    uia = _row_match(SurfaceState("uia-1", "uia", "desktop.window"), names, handles, {}, (1.0, collection, collection.rows[0]), "missing")
    assert ax["cells"] == [{"column": f"c{index}", "text": ""} for index in range(3)]
    # A label-less ref-less macOS row (a section separator) is not actionable: keep the read_rows pointer.
    assert ax["call"]["tool"] == "read_rows"
    assert uia["cells"] == [{"column": f"c{index}", "text": ""} for index in range(5)]
    assert uia["call"] == {"tool": "act", "arguments": {"action": {"op": "click", "ref": "r1", "collection": "C1"}}}


def test_repeated_validation_failure_wording_keeps_ax_contract_and_uia_guidance():
    from grounder_tool.server.refs import SurfaceState

    def repeated(adapter: str) -> str:
        core = GrounderCore(_Adapter(adapter))
        core.states["surface-1"] = SurfaceState("surface-1", adapter, "desktop.window")
        error = ServerError("disabled", "target is disabled", {"action": "choose an enabled control"})
        core._record_validation_failure("surface-1", 1, {"op": "click", "ref": "r1:n1"}, error)
        result = core._record_validation_failure("surface-1", 1, {"op": "click", "ref": "r1:n1"}, error)
        return result.recovery["action"]

    assert repeated("ax") == "choose an enabled control; the same validated action has already failed without dispatch, so do not retry it unchanged"
    assert repeated("uia") == "do not retry this action unchanged; use a different route or report the step blocked"


def test_ax_compact_receipt_keeps_collection_preview_and_drops_uia_resolution():
    data = {
        "status": "settled",
        "action": "click",
        "resolution": {"re_resolved": True},
        "collections": [{
            "handle": "C1", "name": "Items", "kind": "list", "state": "loaded",
            "visible": 1, "total": 1, "complete": True,
            "first_rows": [{"key": "Row 1", "cells": {"Items": {"text": "Row 1"}}}],
        }],
    }
    ax = compact_act_receipt(data, desktop=True, uia=False)
    uia = compact_act_receipt(data, desktop=True, uia=True)
    assert ax["collections"][0]["first_rows"][0]["key"] == "Row 1"
    assert "resolution" not in ax
    assert uia["resolution"] == data["resolution"]


def test_strict_ax_batch_stale_ref_uses_main_recovery_contract():
    import pytest
    from grounder.records import Element, Page
    from grounder_tool.server.refs import SurfaceState, make_ref, validate_ref

    state = SurfaceState("ax-1", "ax", "desktop.window", revision=2)
    old = Element(1, "button", "Save", node_id="n1")
    ref = make_ref(state.id, 1, "n1")
    state.refs[ref] = old
    state.ref_history[ref] = old
    state.page = Page(page_id="p2", url="ax://x", site="x", title="t", viewport=[800, 600], doc_size=[800, 600], elements=[])

    with pytest.raises(ServerError) as raised:
        validate_ref(state, _Adapter("ax"), ref, lambda stale: {"action": "uia recovery"}, strict=True)
    assert raised.value.recovery == {"action": "capture a fresh snapshot before continuing", "dispatched": False}


def test_row_property_batch_hint_runs_on_ax_like_main(monkeypatch):
    """main computes the row property next_call on every desktop adapter; gating it to uia broke the Reminders notes flow."""
    import grounder_tool.server.receipts as receipts
    from grounder.records import Page
    from grounder_tool.server.refs import SurfaceState

    for name in (
        "desktop_inline_creation_batch", "desktop_calendar_apply_batch",
        "desktop_calendar_event_editor_commit_batch", "desktop_inline_commit_batch",
        "desktop_datetime_editor_commit_batch", "desktop_uncommitted_submit_batch",
    ):
        monkeypatch.setattr(receipts, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(receipts, "desktop_row_property_batch", lambda *args, **kwargs: {"actions": [{"op": "key", "chord": "ENTER"}]})
    page = Page(page_id="p", url="ax://x", site="x", title="t", viewport=[800, 600], doc_size=[800, 600], elements=[])

    ax = receipts.enrich_desktop_act_receipt({}, {"action": {"op": "click"}}, SurfaceState("ax-1", "ax", "desktop.window"), page)
    uia = receipts.enrich_desktop_act_receipt({}, {"action": {"op": "click"}}, SurfaceState("uia-1", "uia", "desktop.window"), page)
    assert ax["next_call"] == {"actions": [{"op": "key", "chord": "ENTER"}]}
    assert uia["next_call"] == {"actions": [{"op": "key", "chord": "ENTER"}]}


def test_batch_receipt_uses_stashed_ax_diff_entries(monkeypatch):
    import grounder_tool.server.receipts as receipts
    from grounder.records import Page
    from grounder_tool.server.refs import SurfaceState

    seen = []
    monkeypatch.setattr(receipts, "desktop_state_changes", lambda state, page, diff: seen.append(diff) or [{"type": "element_added", "label": "Row"}])
    state = SurfaceState("ax-1", "ax", "desktop.window")
    state.last_diff_entries = [{"kind": "added", "label": "Row"}]
    page = Page(page_id="p", url="ax://x", site="x", title="t", viewport=[800, 600], doc_size=[800, 600], elements=[])
    result = receipts.compact_desktop_batch_receipt(
        {"status": "settled", "steps": [], "record_diff": {"changed": True}}, state, page, {},
    )
    assert seen[0]["entries"] == state.last_diff_entries
    assert result["state_changes"] == [{"type": "element_added", "label": "Row"}]
    assert "record_diff" not in result


def test_non_uia_collection_fields_keep_main_query_boost():
    """Main boosts a collection's field list when the query oracle matches the collection; only uia uses the fixed schema priority."""
    import inspect
    import grounder_tool.server.snapshot as snapmod

    source = inspect.getsource(snapmod.snapshot_data)
    assert "field_boosted = collection_boost" in source
