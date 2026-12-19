from __future__ import annotations

import pytest

from grounder.records import Element, Page
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.errors import ServerError
from grounder_tool.server.refs import SurfaceState
from grounder_tool.server.uia_serialization import compact_uia_act_receipt


def page(*elements: Element, title: str = "Dialog") -> Page:
    return Page("p", "uia://" + title, "", title, [800, 600], [800, 600], list(elements))


def test_ref_less_type_reports_focus_and_verifies_only_matching_value():
    focused = Element(1, "textbox", "Name", value="A1", focused=True, node_id="n1")
    focus = GrounderCore._focused_control_readback(page(focused))
    assert focus == {"role": "textbox", "label": "Name", "value": "A1"}
    assert GrounderCore._focused_type_verification(focus, "A1") == (True, "focused control readback matches typed text")
    assert GrounderCore._focused_type_verification(focus, "B2")[0] is False
    multiline = {"role": "document", "label": "Sheet", "value": "A1\n10"}
    assert GrounderCore._focused_type_verification(multiline, "10")[0] is True
    assert GrounderCore._focused_type_verification({"role": "textbox"}, "x") is None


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
    )
    assert closed["title"] == "Save As"
    assert closed["button"] == "Save"
    assert closed["last_value_status"] == "last value before close"
    assert closed["last_values"][0]["selected"] is True
    assert closed["document_title"] == "report.ods"
    assert closed["document_path"] == "C:/docs/report.ods"
    assert closed["replacement_surface"] == {"surface": "uia-main", "title": "report.ods"}
    assert "uia-dialog" not in core._dialog_control_history


def test_surface_id_as_ref_recovers_with_snapshot_call():
    core = GrounderCore.__new__(GrounderCore)
    state = SurfaceState("uia-1", "uia", "desktop.window")
    with pytest.raises(ServerError) as err:
        core._resolve_action_target(state, object(), page(), {"op": "click", "ref": "uia-1"})
    assert err.value.code == "invalid_ref"
    assert err.value.recovery["next_call"] == {"tool": "snapshot", "arguments": {"surface": "uia-1"}}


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
        state, object(), page(live), {"op": "click", "ref": "uia-1:r1:n1"}, strict_refs=True,
    )
    assert calls == [True, False]
    assert node == "n2" and resolution["re_resolved"]
    assert spec["re_resolved"] is True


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
    assert len(compact["post_state"]["collections"][0]["rows"]) == 1
    assert compact["post_state"]["collections"][0]["rows"][0]["repeated"] == 1
    assert compact["post_state"]["collections"][0]["rows"][0]["ref"] == ref


def test_new_window_receipt_filters_other_process_and_includes_button_refs():
    core = GrounderCore.__new__(GrounderCore)
    parent = SurfaceState("uia-parent", "uia", "desktop.window")
    child = SurfaceState("uia-child", "uia", "desktop.window", page=page(Element(3, "button", "End task", node_id="b1"), title="Confirm"))
    core.states = {"uia-parent": parent, "uia-child": child}
    core.adapters = {"uia": type("A", (), {"_surfaces": {"uia-parent": {"app": "42"}}})()}
    core._sync_surfaces = lambda: [
        {"id": "uia-child", "title": "Confirm", "adapter": "uia", "app": "42"},
        {"id": "uia-foreign", "title": "Other", "adapter": "uia", "app": "88"},
    ]
    opened = core.windows_opened_since({"uia-parent"}, parent_surface="uia-parent")
    assert len(opened) == 1 and opened[0]["title"] == "Confirm"
    assert opened[0]["buttons"] == [{"ref": "r0:b1", "role": "button", "label": "End task"}]

