"""Data-only continuation evidence for controls revealed by an AX transition."""

from copy import deepcopy

import pytest

from grounder.records import Element, Page
from grounder_tool.server.receipts import (
    compact_act_receipt,
    compact_desktop_batch_receipt,
    desktop_state_changes,
    enrich_desktop_act_receipt,
)
from grounder_tool.server.refs import SurfaceState, commit_page


def _surface(elements, adapter="ax"):
    page = Page("p", "ax://fixture", "fixture", "Fixture", [800, 600], [800, 600], elements)
    state = SurfaceState("fixture", adapter, "desktop.window")
    commit_page(state, page)
    entries = [{"type": "element_added", "node_id": el.node_id, "role": el.role, "label": el.text}
               for el in elements]
    return state, page, {"changed": True, "entries": entries}


@pytest.mark.parametrize("batch", [False, True])
def test_new_submenu_is_actionable_without_a_control_preview_or_another_find(batch):
    element = Element(1, "menuitem", "Options", node_id="n1", submenu=True, context="Item menu")
    state, page, diff = _surface([element])
    data = {"status": "completed" if batch else "settled", "record_diff": diff,
            "action": {"op": "context_menu"}, "readback": {"selected": True},
            "steps": [{"index": 0, "status": "settled", "action": "context_menu"}]}
    before = deepcopy(data)
    if batch:
        out = compact_desktop_batch_receipt(data, state, page, {})
    else:
        out = enrich_desktop_act_receipt(compact_act_receipt(data, desktop=True, uia=False), data, state, page)
    added = out["state_changes"][0]
    assert added["operations"] == ["select_option"]
    assert added["parent"] == "Item menu"
    assert state.refs[added["ref"]] is element
    assert added["ref"].startswith(f"fixture:r{state.revision}:")
    assert "handles" not in out
    assert "next_call" not in out  # The receipt exposes choices, never chooses a user value.
    assert out["readback"] == data["readback"]
    assert data == before
    assert not {"hint", "example", "input_hint"} & added.keys()


@pytest.mark.parametrize("element,expected", [
    (Element(1, "textbox", "Title", node_id="n1", value="", context="Details"),
     {"operations": ["type"], "empty": True, "parent": "Details"}),
    (Element(1, "checkbox", "Flag", node_id="n1", checked=False),
     {"operations": ["set_checked"], "checked": False}),
    (Element(1, "radio", "Choice", node_id="n1", checked="mixed"),
     {"operations": ["set_checked"], "checked": "mixed"}),
    (Element(1, "combobox", "Mode", node_id="n1", value="Initial", expanded=False),
     {"operations": ["select_option", "expand"], "value": "Initial", "expanded": False}),
    (Element(1, "textbox", "Description", node_id="n1", value="line one\nline two"),
     {"operations": ["type"], "value": "line one\nline two"}),
    (Element(1, "textbox", "Name", node_id="n1", readonly=True, value="Fixed"),
     {"readonly": True, "value": "Fixed"}),
    (Element(1, "combobox", "Mode", node_id="n1", readonly=True, value="Fixed"),
     {"readonly": True, "value": "Fixed"}),
])
def test_added_controls_carry_current_state_and_existing_capabilities(element, expected):
    state, page, diff = _surface([element])
    before = deepcopy(diff)
    added = desktop_state_changes(state, page, diff)[0]
    assert {key: added[key] for key in expected} == expected
    assert state.refs[added["ref"]] is element
    if element.readonly:
        assert "operations" not in added
        assert "empty" not in added
    assert diff == before


@pytest.mark.parametrize("extra,expected", [
    ({"enabled": False}, {"enabled": False}),
    ({"in_viewport": False}, {"in_viewport": False}),
    ({"enabled": False, "in_viewport": False}, {"enabled": False, "in_viewport": False}),
])
def test_unavailable_added_controls_do_not_advertise_executable_operations(extra, expected):
    element = Element(1, "checkbox", "Flag", node_id="n1", checked=False, **extra)
    state, page, diff = _surface([element])
    added = desktop_state_changes(state, page, diff)[0]
    assert {key: added[key] for key in expected} == expected
    assert added["checked"] is False
    assert "operations" not in added
    assert "empty" not in added


@pytest.mark.parametrize("mutation", ["label", "role", "context", "node_id", "removed", "uncommitted"])
def test_missing_removed_or_mismatched_diff_identity_cannot_gain_capabilities(mutation):
    state, page, diff = _surface([Element(1, "menuitem", "Options", node_id="n1", submenu=True)])
    if mutation == "removed":
        diff["entries"][0]["type"] = "element_removed"
    elif mutation == "uncommitted":
        page = deepcopy(page)
    else:
        diff["entries"][0][mutation] = "different"
    item = desktop_state_changes(state, page, diff)[0]
    assert "operations" not in item
    if mutation in {"node_id", "removed"}:
        assert "ref" not in item


def test_distinct_equal_controls_keep_each_ref_but_duplicate_entries_still_collapse():
    elements = [Element(i, "checkbox", "Flag", node_id=f"n{i}", checked=False) for i in range(3)]
    state, page, diff = _surface(elements)
    diff["entries"].append(deepcopy(diff["entries"][0]))
    changes = desktop_state_changes(state, page, diff)
    assert len(changes) == 3
    assert len({item["ref"] for item in changes}) == 3
    assert all(item["checked"] is False and item["operations"] == ["set_checked"] for item in changes)


def test_added_control_evidence_stays_bounded_and_uses_stashed_entries():
    elements = [Element(i, "textbox", "Field", node_id=f"n{i}", value="x" * 200,
                        context="y" * 200) for i in range(12)]
    state, page, diff = _surface(elements)
    state.last_diff_entries = diff["entries"]
    changes = desktop_state_changes(state, page, {"changed": True})
    assert len(changes) == 6
    assert all(len(item["value"]) <= 100 and len(item["parent"]) <= 72 for item in changes)
    assert len(desktop_state_changes(state, page, diff, limit=2)) == 2


def test_uia_added_controls_keep_the_baseline_identity_only_shape():
    state, page, diff = _surface([Element(1, "menuitem", "Options", node_id="n1", submenu=True)], "uia")
    changes = desktop_state_changes(state, page, diff)
    assert changes == [{"type": "element_added", "role": "menuitem", "label": "Options",
                        "ref": changes[0]["ref"]}]


def test_non_added_changes_and_removed_refs_keep_baseline_evidence():
    state, page, _ = _surface([Element(1, "checkbox", "Flag", node_id="n1", checked=False)])
    diff = {"entries": [
        {"type": "element_changed", "node_id": "n1", "role": "checkbox", "label": "Flag",
         "changes": {"checked": {"before": True, "after": False}}},
        {"type": "element_removed", "node_id": "n1", "role": "textbox", "label": "Old"},
    ]}
    changes = desktop_state_changes(state, page, diff)
    assert changes[0] == {"ref": changes[0]["ref"], "role": "checkbox", "label": "Flag",
                          "changes": {"checked": {"before": True, "after": False}}}
    assert changes[1] == {"type": "element_removed", "role": "textbox", "label": "Old"}


def test_real_semantic_diff_exposes_new_controls_in_the_committed_revision():
    from grounder_tool.server.diff import diff_pages

    state, before, _ = _surface([])
    page = deepcopy(before)
    page.elements = [Element(1, "menuitem", "Options", node_id="n1", submenu=True, context="Item menu")]
    diff = diff_pages(before, page, semantic_elements=True)
    commit_page(state, page)
    added = desktop_state_changes(state, page, diff)[0]
    assert added["operations"] == ["select_option"]
    assert added["parent"] == "Item menu"
    assert state.refs[added["ref"]] is page.elements[0]


@pytest.mark.parametrize("verified", [True, False])
def test_single_action_keeps_verification_and_false_readback(verified):
    state, page, diff = _surface([Element(1, "checkbox", "Flag", node_id="n1", checked=False)])
    data = {"status": "settled", "action": {"op": "click"}, "record_diff": diff,
            "readback": {"checked": False}, "verified": verified,
            "verification": {"ok": verified, "status": "checked", "observed": {"checked": False}}}
    before = deepcopy(data)
    compact = compact_act_receipt(data, desktop=True, uia=False)
    out = enrich_desktop_act_receipt(compact, data, state, page)
    assert out["verified"] is verified
    assert out["verification"] == data["verification"]
    assert out["readback"] == {"checked": False}
    assert data == before


def test_failed_batch_preserves_errors_verification_and_partial_readback():
    state, page, diff = _surface([Element(1, "checkbox", "Flag", node_id="n1", checked=False)])
    error = {"code": "unknown_outcome", "detail": "No final extraction"}
    data = {"status": "stopped", "stopped_at": 1, "diff_complete": False,
            "final_extraction_error": "extraction failed", "record_diff": diff,
            "steps": [{"index": 0, "status": "settled", "action": "click", "readback": {"checked": False}},
                      {"index": 1, "status": "failed", "action": "click", "error": error}],
            "readback": {"checked": False}}
    before = deepcopy(data)
    out = compact_desktop_batch_receipt(data, state, page, {})
    for key in ("status", "stopped_at", "diff_complete", "final_extraction_error", "readback"):
        assert out[key] == data[key]
    assert out["steps"][0]["readback"] == {"checked": False}
    assert out["steps"][1]["error"] == error
    assert "hint" not in out
    assert "next_call" not in out
    assert data == before


def test_twelve_submenu_transitions_need_no_capability_discovery_reads():
    """A deterministic receipt consumer; this measures discovery needs, not model success."""
    discoveries = 0
    for i in range(12):
        state, page, diff = _surface([Element(i, "menuitem", "Options", node_id=f"n{i}", submenu=True)])
        out = compact_desktop_batch_receipt({"status": "completed", "record_diff": diff}, state, page, {})
        discoveries += not any("select_option" in item.get("operations", [])
                               for item in out["state_changes"])
    assert discoveries == 0


def test_missing_value_is_not_evidence_of_an_empty_editor():
    state, page, diff = _surface([Element(1, "textbox", "Description", node_id="n1", value=None)])
    assert "empty" not in desktop_state_changes(state, page, diff)[0]
