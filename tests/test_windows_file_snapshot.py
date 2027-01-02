from __future__ import annotations

import json

import pytest

from grounder.extract.uia import page_from_tree
from grounder_tool.server.desktop_file_panel import windows_file_dialog_field
from grounder_tool.server.refs import SurfaceState, commit_page, ref_for_element
from grounder_tool.server.serialization import jsonable
from grounder_tool.server.snapshot import snapshot_data
from grounder_tool.server.view import ViewService
from grounder_tool.views import est_tokens


def dialog(*, commit="Save", shape="nested", edit_name="File name:", focused=False):
    edit = {
        "control_type": "Edit", "name": edit_name, "automation_id": "filename-edit",
        "rect": [22, 502, 470, 26], "patterns": {"Value": {"value": "draft.txt"}},
    }
    combo = {
        "control_type": "ComboBox", "name": "File name:", "automation_id": "filename-combo",
        "rect": [20, 500, 500, 30],
    }
    if shape == "nested":
        combo["children"] = [edit]
        fields = [combo]
    elif shape == "combo":
        fields = [combo]
    elif shape == "ambiguous":
        fields = [combo, edit]
    else:
        fields = [edit]
        if shape == "readonly":
            edit["patterns"]["Value"]["readonly"] = True
        elif shape == "disabled":
            edit["enabled"] = False
    page = page_from_tree({
        "control_type": "Window", "name": "Save As" if commit == "Save" else "Open",
        "rect": [0, 0, 1000, 700],
        "children": [
            {"control_type": "Pane", "name": "Navigation", "children": [
                {"control_type": "Hyperlink", "name": f"Folder {i:02}",
                 "automation_id": f"folder-{i}", "rect": [10, 30 + i * 8, 120, 20]}
                for i in range(50)
            ]},
            {"control_type": "Edit", "name": "Search Documents", "automation_id": "search",
             "rect": [700, 10, 200, 30], "focused": focused},
            {"control_type": "ComboBox", "name": "Address", "automation_id": "address",
             "rect": [200, 10, 400, 30]},
            *fields,
            {"control_type": "Text", "name": "File name:"},
            {"control_type": "ComboBox", "name": "Save as type:", "automation_id": "filetype",
             "rect": [20, 540, 500, 30]},
            {"control_type": "Button", "name": commit, "automation_id": "commit"},
            {"control_type": "Button", "name": "Cancel", "automation_id": "cancel"},
        ],
    })
    state = SurfaceState("files", "uia", "desktop.window")
    commit_page(state, page)
    return state, page


def assert_budget(state, data, budget):
    envelope = json.dumps(jsonable({
        "surface": state.id, "revision": state.revision, "kind": "snapshot", "data": data,
    }), ensure_ascii=False, separators=(",", ":"))
    # Incremental UIA accounting prices descriptors before final compaction, so its estimate
    # can be conservative. The emitted envelope must fit as well as that estimate.
    assert est_tokens(envelope) <= data["budget"]["estimated_tokens"]
    if not data["budget"].get("exceeded"):
        assert data["budget"]["estimated_tokens"] <= budget


@pytest.mark.parametrize("commit", ["Save", "Open"])
@pytest.mark.parametrize("shape", ["nested", "edit", "combo"])
@pytest.mark.parametrize("legacy", [False, True])
def test_unique_editable_filename_survives_crowded_small_snapshot(commit, shape, legacy):
    state, page = dialog(commit=commit, shape=shape)
    field, _ = windows_file_dialog_field(page)
    data = snapshot_data(state, page, budget=500, _legacy_budgeting=legacy)
    assert data["other_controls"][0]["ref"] == ref_for_element(state, field)
    assert data["omitted"]["navigation"] > 0
    assert_budget(state, data, 500)


@pytest.mark.parametrize("edit_name", ["", "draft.txt"])
def test_nested_edit_inherits_identity_and_wins_over_combo_alias(edit_name):
    state, page = dialog(edit_name=edit_name)
    field, _ = windows_file_dialog_field(page)
    assert field.node_id == "uia-filename-edit"
    data = snapshot_data(state, page, budget=350)
    assert data["other_controls"][0]["ref"] == ref_for_element(state, field)
    assert_budget(state, data, 350)


@pytest.mark.parametrize("shape", ["ambiguous", "readonly", "disabled"])
def test_unsafe_filename_candidates_do_not_receive_promotion(shape):
    state, page = dialog(shape=shape)
    assert windows_file_dialog_field(page) is None
    data = snapshot_data(state, page, budget=500)
    assert not any(c["label"] == "File name:" for c in data.get("other_controls", []))
    assert data["navigation"]
    assert_budget(state, data, 500)


def test_focused_search_stays_before_filename_without_mutating_focus():
    state, page = dialog(focused=True)
    search = next(e for e in page.elements if e.node_id == "uia-search")
    assert search.focused
    focus = [e.focused for e in page.elements]
    data = snapshot_data(state, page, budget=500)
    controls = data["other_controls"]
    assert controls[0]["ref"] == ref_for_element(state, search)
    assert any(c["ref"] == ref_for_element(state, windows_file_dialog_field(page)[0]) for c in controls)
    assert [e.focused for e in page.elements] == focus
    assert_budget(state, data, 500)


@pytest.mark.parametrize("kwargs", [{"text": "Folder 49"}, {"root": "uia-folder-0"}])
def test_explicit_text_and_root_keep_navigation_ranking(kwargs):
    state, page = dialog()
    view = ViewService(lambda state: page)
    data = snapshot_data(state, page, budget=500, view_service=view, **kwargs)
    if "text" in kwargs:
        assert data["find"]["matches"][0]["label"] == "Folder 49"
    else:
        assert data["root"] == "uia-folder-0"
        assert data["navigation"]
    assert not any(c["label"] == "File name:" for c in data.get("other_controls", []))
    assert_budget(state, data, 500)


@pytest.mark.parametrize("budget", [80, 200, 350, 500, 1500, 30000])
def test_filename_promotion_respects_complete_envelope_budget(budget):
    state, page = dialog()
    data = snapshot_data(state, page, budget=budget)
    assert_budget(state, data, budget)
    if budget >= 350:
        field, _ = windows_file_dialog_field(page)
        assert any(c["ref"] == ref_for_element(state, field) for c in data["other_controls"])


def test_goal_ranking_still_keeps_primary_filename_reachable():
    state, page = dialog()
    data = snapshot_data(state, page, budget=500, ranking_text="Folder 49")
    field, _ = windows_file_dialog_field(page)
    assert data["other_controls"][0]["ref"] == ref_for_element(state, field)
    assert_budget(state, data, 500)
