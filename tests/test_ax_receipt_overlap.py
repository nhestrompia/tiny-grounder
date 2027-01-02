from copy import deepcopy
import json

import pytest

from grounder.records import Element, Page
from grounder_tool.server.receipts import (
    _compact_ax_action_guidance,
    compact_desktop_batch_receipt,
    enrich_desktop_act_receipt,
)
from grounder_tool.server.refs import SurfaceState, commit_page


def _control(ref="r1", **extra):
    return {"ref": ref, "role": "textbox", "label": "Title", "value": "",
            "checked": False, "operations": ["type"], **extra}


@pytest.mark.parametrize("section", ["focus", "selected", "form", "state_changes"])
def test_fully_covered_handle_keeps_its_complete_current_description(section):
    control = _control()
    description = {**control, "type": "element_added"} if section == "state_changes" else control
    source = {section: description if section == "focus" else [description],
              "handles": {"controls": [control], "navigation": [{"ref": "back", "label": "Back"}]}}
    before = deepcopy(source)
    out = _compact_ax_action_guidance(source, "ax")
    assert out[section] == source[section]
    assert out["handles"] == {"navigation": [{"ref": "back", "label": "Back"}]}
    assert source == before


@pytest.mark.parametrize("extra", [
    {"ref": "r2"}, {"role": "combobox"}, {"label": "Other title"}, {"value": "other"},
    {"parent": "Dialog"}, {"checked": 0}, {"operations": ["type", "select_option"]},
    {"example": {"op": "type", "ref": "r1", "text": "<replacement>", "replace": True}},
    {"input_hint": "Finish with Enter"}, {"error": {"code": "read_only"}},
])
def test_distinct_or_additional_handle_information_prevents_elision(extra):
    control = _control(**extra)
    out = _compact_ax_action_guidance({"focus": _control(), "handles": {"controls": [control]}}, "ax")
    assert len(out["handles"]["controls"]) == 1
    # Existing guidance sharing can still remove exact repeated operations.
    assert {key: value for key, value in out["handles"]["controls"][0].items() if key != "operations"} == {
        key: value for key, value in control.items() if key != "operations"}


def test_handle_coverage_requires_one_complete_description_and_explicit_identity():
    handle = _control(parent="Dialog")
    source = {"focus": _control(), "selected": [{"ref": "r1", "role": "textbox", "label": "Title", "parent": "Dialog"}],
              "handles": {"controls": [handle, {"ref": "r1"}, {"label": "Title"}]}}
    out = _compact_ax_action_guidance(source, "ax")
    assert len(out["handles"]["controls"]) == 3


def test_nested_instruction_types_are_not_equal():
    focus = _control(example={"op": "type", "replace": False})
    handle = _control(example={"op": "type", "replace": 0})
    out = _compact_ax_action_guidance({"focus": focus, "handles": {"controls": [handle]}}, "ax")
    assert len(out["handles"]["controls"]) == 1
    assert type(out["handles"]["controls"][0]["example"]["replace"]) is int


def test_added_control_shares_guidance_but_preserves_transition_identity_and_false_empty_state():
    control = _control(empty=True, expanded=False, selected=False)
    change = {**control, "type": "element_added", "enabled": False, "parent": "Editor"}
    source = {"focus": control, "selected": [control], "state_changes": [change],
              "status": "stopped", "stopped_at": 0, "diff_complete": False,
              "final_extraction_error": "fixture error", "next_call": {"tool": "snapshot"}}
    before = deepcopy(source)
    out = _compact_ax_action_guidance(source, "ax")
    assert out["focus"] == control
    assert out["selected"][0] == {key: value for key, value in control.items() if key != "operations"}
    assert out["state_changes"] == [{key: value for key, value in change.items() if key != "operations"}]
    for key in ("status", "stopped_at", "diff_complete", "final_extraction_error", "next_call"):
        assert out[key] == source[key]
    assert source == before


@pytest.mark.parametrize("difference", [{"ref": "r2"}, {"role": "combobox"}, {"label": "Other"},
                                         {"operations": ["select_option"]}, {"type": "element_removed"}])
def test_distinct_added_guidance_and_other_transition_types_survive(difference):
    change = {**_control(), "type": "element_added", **difference}
    out = _compact_ax_action_guidance({"focus": _control(), "state_changes": [change]}, "ax")
    assert out["state_changes"] == [change]


def test_standalone_sections_and_uia_are_unchanged():
    control = _control()
    for source in ({"handles": {"controls": [control]}},
                   {"state_changes": [{**control, "type": "element_added"}]},
                   {"focus": control}, {"selected": [control]}):
        assert _compact_ax_action_guidance(source, "ax") == source
    source = {"focus": control, "handles": {"controls": [control]},
              "state_changes": [{**control, "type": "element_added"}]}
    assert _compact_ax_action_guidance(source, "uia") == source


@pytest.mark.parametrize("batch", [False, True])
def test_current_added_control_covers_handle_in_real_action_receipt(batch):
    element = Element(1, "textbox", "Title", node_id="n1", value="typed")
    page = Page("p", "ax://fixture", "fixture", "Fixture", [800, 600], [800, 600], [element])
    state = SurfaceState("ax-fixture", "ax", "desktop.window")
    commit_page(state, page)
    ref = next(iter(state.refs))
    post = {"controls": [{"ref": ref, "role": "textbox", "label": "Title"}]}
    data = {"status": "completed" if batch else "settled", "post_state": post,
            "record_diff": {"entries": [{"type": "element_added", "node_id": "n1",
                                         "role": "textbox", "label": "Title"}]}}
    if batch:
        out = compact_desktop_batch_receipt(data, state, page, post)
    else:
        out = enrich_desktop_act_receipt({}, data, state, page)
    assert "handles" not in out
    assert out["state_changes"][0]["ref"] == ref
    assert out["state_changes"][0]["operations"] == ["type"]
    assert out["state_changes"][0]["value"] == "typed"


def test_synthetic_overlap_size_reduction_against_previous_projection():
    controls = [_control(f"r{i}", label=f"Field {i}", value="fixture value " * 5) for i in range(4)]
    source = {"form": controls, "handles": {"controls": controls},
              "state_changes": [{**control, "type": "element_added"} for control in controls]}
    # The previous projection shared handle guidance with form but did not project
    # duplicate controls or share guidance with state_changes.
    previous = {**source, "handles": {"controls": [
        {key: value for key, value in control.items() if key != "operations"} for control in controls]}}
    out = _compact_ax_action_guidance(source, "ax")
    size = lambda value: len(json.dumps(value, separators=(",", ":")).encode())
    assert size(out) <= size(previous) * .70
    assert len(out["form"]) == len(out["state_changes"]) == 4
    assert all("operations" in control for control in out["form"])
    assert all("operations" not in control for control in out["state_changes"])
