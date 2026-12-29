from __future__ import annotations

from copy import deepcopy

import pytest

from grounder.records import Element, Page
from grounder_tool.server.receipts import (
    DESKTOP_ACT_HINT,
    _compact_ax_action_guidance,
    compact_act_receipt,
    compact_desktop_batch_receipt,
    enrich_desktop_act_receipt,
    enrich_desktop_open_receipt,
)
from grounder_tool.server.refs import SurfaceState, commit_page


def _surface(adapter="ax", elements=()):
    page = Page("p", "ax://fixture", "fixture", "Fixture", [800, 600], [800, 600], list(elements))
    state = SurfaceState(f"{adapter}-fixture", adapter, "desktop.window")
    commit_page(state, page)
    return state, page


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("readback", [{}, {"selected": True}, {"checked": False}, {"value": ""}])
def test_ax_actions_without_a_value_do_not_claim_authoritative_value_readback(batch, readback):
    state, page = _surface()
    data = {"status": "completed" if batch else "settled", "action": {"op": "click"}, "readback": readback}
    if batch:
        out = compact_desktop_batch_receipt(data, state, page, {})
    else:
        out = enrich_desktop_act_receipt(compact_act_receipt(data, desktop=True, uia=False), data, state, page)
    assert "hint" not in out
    assert out.get("readback", {}) == {key: value for key, value in readback.items() if value != ""}


@pytest.mark.parametrize("value", ["typed", 0, False])
def test_ax_settled_value_readback_keeps_the_existing_hint(value):
    state, page = _surface()
    out = compact_desktop_batch_receipt({"status": "completed", "readback": {"value": value}}, state, page, {})
    assert out["readback"] == {"value": value}
    assert out["hint"] == DESKTOP_ACT_HINT


@pytest.mark.parametrize("failure", [
    {"status": "stopped", "stopped_at": 1},
    {"status": "failed"},
    {"status": "completed", "final_extraction_error": "extraction failed"},
    {"status": "completed", "diff_complete": False},
])
def test_ax_failed_batches_keep_failure_evidence_without_the_confirmation_hint(failure):
    state, page = _surface()
    error = {"code": "invalid_argument", "detail": "bad ref", "next_call": {"tool": "snapshot"}}
    data = {
        **failure, "readback": {"value": "earlier successful step"},
        "steps": [{"index": 0, "status": "settled", "readback": {"value": "earlier successful step"}},
                  {"index": 1, "status": "failed", "error": error}],
    }
    out = compact_desktop_batch_receipt(data, state, page, {})
    assert "hint" not in out
    assert all(out[key] == value for key, value in failure.items())
    assert out["steps"][1]["error"] == error
    assert out["readback"] == data["readback"]
    assert out["steps"][0]["readback"] == data["readback"]


def _rename(ref, label="Row", **extra):
    return {
        "ref": ref, "role": "other", "label": label, "selected": True,
        "operations": ["type", "click", "context_menu"],
        "example": {"op": "type", "ref": ref, "text": "<new item name>", "replace": True, "submit": True},
        **extra,
    }


def test_repeated_row_templates_keep_one_example_and_each_refs_capabilities_and_state():
    rows = [_rename("r1", checked=False), _rename("r2", "Different", expanded=True), _rename("r3", value="value")]
    source = {"selected": rows}
    before = deepcopy(source)
    out = _compact_ax_action_guidance(source, "ax")
    assert out["selected"][0] == rows[0]
    for actual, original in zip(out["selected"][1:], rows[1:]):
        assert actual == {key: value for key, value in original.items() if key != "example"}
    assert source == before  # Receipt serialization must not alter shared post-state data.


def test_distinct_or_exceptional_examples_survive_even_when_the_role_matches():
    rows = [
        _rename("r1"),
        _rename("r2", input_hint="Rename only after expanding"),
        _rename("r3", operations=["type", "context_menu"]),
        _rename("r4", example={"op": "type", "ref": "r4", "text": "<new item name>", "submit": False}),
        {"ref": "r5", "role": "menuitem", "operations": ["select_option"],
         "example": {"op": "select_option", "ref": "r5", "values": ["<exact option>"]},
         "input_hint": "select_option opens this submenu directly; do not click or expand first"},
    ]
    assert _compact_ax_action_guidance({"selected": rows}, "ax")["selected"] == rows


def test_guidance_for_one_ref_is_shared_but_distinct_facts_and_instructions_survive():
    focus = _rename("r1", value="typed", editing=True, finish_example={"op": "key", "chord": "CMD+ENTER"})
    selected = {**focus, "expanded": False}
    form = {**focus, "context": "Name field", "input_hint": "Use full date/time"}
    handle = {**focus, "parent": "Dialog", "operations": ["type", "context_menu"], "input_hint": "Different instruction"}
    source = {"focus": focus, "selected": [selected], "form": [form], "handles": {"controls": [handle]}}
    out = _compact_ax_action_guidance(source, "ax")
    assert out["focus"] == focus
    assert out["selected"] == [{key: value for key, value in selected.items() if key not in {"operations", "example", "finish_example"}}]
    assert out["form"][0]["context"] == "Name field"
    assert out["form"][0]["input_hint"] == "Use full date/time"
    assert out["handles"]["controls"][0]["operations"] == ["type", "context_menu"]
    assert out["handles"]["controls"][0]["input_hint"] == "Different instruction"
    assert out["handles"]["controls"][0]["parent"] == "Dialog"
    assert all(item["value"] == "typed" for item in [out["focus"], *out["selected"], *out["form"], *out["handles"]["controls"]])


def test_action_receipt_dedupes_focus_and_selected_guidance_with_real_refs():
    state, page = _surface(elements=[Element(1, "textbox", "Name", node_id="n1", focused=True, selected=True,
                                           collection_row=True, value="typed")])
    data = {"status": "completed", "readback": {"value": "typed"}}
    out = compact_desktop_batch_receipt(data, state, page, {})
    assert out["focus"]["value"] == "typed"
    assert out["focus"]["operations"] == ["type", "context_menu"]
    assert out["selected"][0]["ref"] == out["focus"]["ref"]
    assert out["selected"][0]["selected"] is True
    assert "operations" not in out["selected"][0]
    assert out["focus"]["finish_example"] == {"op": "key", "chord": "ENTER"}


def test_file_panel_early_return_preserves_the_next_call_without_a_value_hint(monkeypatch):
    next_call = {"actions": [{"op": "key", "chord": "CMD+SHIFT+G"}], "reason": "Go to the requested folder"}
    monkeypatch.setattr("grounder_tool.server.receipts.file_panel_next_call", lambda *_: next_call)
    state, page = _surface()
    data = {"status": "settled", "action": {"op": "click"}, "readback": {"selected": True}}
    out = enrich_desktop_act_receipt(compact_act_receipt(data, desktop=True, uia=False), data, state, page)
    assert out["next_call"] == next_call
    assert out["readback"] == {"selected": True}
    assert "hint" not in out


def test_uia_action_guidance_and_ax_open_hint_are_unchanged():
    source = {"status": "stopped", "hint": DESKTOP_ACT_HINT, "selected": [_rename("r1"), _rename("r2")]}
    assert _compact_ax_action_guidance(deepcopy(source), "uia") == source
    state, page = _surface("uia")
    assert compact_desktop_batch_receipt({"status": "stopped"}, state, page, {})["hint"] == DESKTOP_ACT_HINT
    state, page = _surface()
    assert enrich_desktop_open_receipt({}, {}, state, page)["hint"] == DESKTOP_ACT_HINT


def test_completed_ax_batch_offers_the_existing_single_action_row_property_route():
    state, page = _surface(elements=[Element(1, "other", "Row", node_id="n1", selected=True,
                                           collection_row=True, checked=False, expanded=False)])
    data = {"status": "completed", "steps": [{"index": 0, "status": "settled", "action": "click"}],
            "readback": {"selected": True}, "record_diff": {"changed": False}}
    before = deepcopy(data)
    out = compact_desktop_batch_receipt(data, state, page, {}, "Set the selected item's priority")
    single = enrich_desktop_act_receipt({}, {"status": "settled"}, state, page,
                                       "Set the selected item's priority")
    assert out["next_call"] == single["next_call"]
    assert out["next_call"]["actions"] == [{"op": "context_menu", "ref": out["selected"][0]["ref"]}]
    assert state.refs[out["selected"][0]["ref"]] is page.elements[0]
    assert out["selected"][0]["checked"] is False
    assert out["selected"][0]["expanded"] is False
    assert out["readback"] == data["readback"]
    assert out["record_diff"] == data["record_diff"]
    assert out["steps_completed"] == 1
    assert "hint" not in out
    assert data == before
    without_property_goal = compact_desktop_batch_receipt(data, state, page, {}, "Rename the selected item")
    assert {key: value for key, value in out.items() if key != "next_call"} == without_property_goal


@pytest.mark.parametrize("extra", [
    {"status": "stopped", "stopped_at": 0},
    {"status": "failed"},
    {"status": "unknown"},
    {"status": None},
    {"stopped_at": 0},
    {"diff_complete": False},
    {"final_extraction_error": "extraction failed"},
    {"steps": [{"index": 0, "status": "failed", "error": {"code": "unknown_outcome"}}]},
    {"steps": [{"index": 0, "status": "settled", "error": {"code": "unknown_outcome"}}]},
    {"steps": [{"index": 0, "status": "unknown"}]},
])
def test_row_property_batch_guidance_does_not_infer_success_from_selection(extra):
    state, page = _surface(elements=[Element(1, "other", "Row", selected=True, collection_row=True)])
    data = {"status": "completed", **extra}
    out = compact_desktop_batch_receipt(data, state, page, {}, "Flag the selected item")
    assert "next_call" not in out
    assert out["selected"][0]["selected"] is True
    for key in ("stopped_at", "diff_complete", "final_extraction_error"):
        if key in data:
            assert out[key] == data[key]


@pytest.mark.parametrize("adapter,goal,selected,role", [
    ("uia", "Set priority", True, "other"),
    ("ax", "Rename the item", True, "other"),
    ("ax", "Set priority", False, "other"),
    ("ax", "Set priority", True, "menuitem"),
])
def test_row_property_batch_guidance_requires_an_ax_property_goal_and_selected_row(adapter, goal, selected, role):
    state, page = _surface(adapter, [Element(1, role, "Row", selected=selected, collection_row=True)])
    out = compact_desktop_batch_receipt({"status": "completed"}, state, page, {}, goal)
    assert "next_call" not in out


@pytest.mark.parametrize("value", ["", "Title"])
def test_row_property_goal_keeps_pending_inline_editor_guidance_first(value):
    state, page = _surface(elements=[Element(1, "textbox", "Title", selected=True, focused=True,
                                           collection_row=True, value=value)])
    out = compact_desktop_batch_receipt({"status": "completed"}, state, page, {}, "Set priority")
    actions = out["next_call"]["actions"]
    assert actions[0]["op"] == ("type" if value == "" else "key")
    assert all(action["op"] != "context_menu" for action in actions)


@pytest.mark.parametrize("reason", ["ambiguous", "disabled", "menu", "context_menu", "closed", "opened", "empty"])
def test_ax_property_hint_requires_one_current_target_without_a_menu_or_window_transition(reason):
    row = Element(1, "other", "Row", selected=True, collection_row=True, enabled=reason != "disabled")
    elements = [row]
    if reason == "ambiguous":
        elements.append(Element(2, "other", "Second", selected=True, collection_row=True))
    if reason == "menu":
        elements.append(Element(2, "menuitem", "Priority"))
    state, page = _surface(elements=elements)
    step = {"index": 0, "status": "settled", "action": "context_menu" if reason == "context_menu" else "click"}
    if reason == "closed":
        step["surface_closed"] = True
    if reason == "opened":
        step["opened"] = [{"app": "Other"}]
    data = {"status": "completed", "steps": [] if reason == "empty" else [step]}
    out = compact_desktop_batch_receipt(data, state, page, {}, "Flag the selected item")
    assert "next_call" not in out
