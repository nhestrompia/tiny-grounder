from __future__ import annotations

from types import SimpleNamespace

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.mcp_app import (
    ACTION_DESCRIPTION,
    adapter_action_schema,
    DESKTOP_SNAPSHOT_DESCRIPTION,
    MACOS_DESKTOP_ACTION_DESCRIPTION,
    SNAPSHOT_DESCRIPTION,
    WINDOWS_DESKTOP_INSTRUCTIONS,
    WINDOWS_DESKTOP_ACTION_DESCRIPTION,
)
from grounder.records import Element, ROLE_TO_ID
from grounder_tool.server.control_ops import semantic_operations
from grounder_tool.server.uia_serialization import (
    compact_uia_act_receipt,
    compact_uia_control,
    compact_uia_data,
    compact_uia_envelope,
    compact_uia_ocr,
    compact_uia_read_rows,
    default_operations_by_role,
    default_operations_description,
)
from grounder_tool.server.refs import SurfaceState


def test_unknown_role_is_omitted_but_control_identity_remains():
    assert compact_uia_control({"ref": "r1:n1", "role": "unknown", "label": "Home"}) == {
        "ref": "r1:n1", "label": "Home"
    }


def test_false_control_state_defaults_are_omitted_and_true_state_survives():
    compact = compact_uia_control({
        "label": "Remember", "role": "button", "checked": False, "selected": False, "expanded": False,
        "other": False,
    })
    assert compact == {"label": "Remember", "role": "button", "other": False}
    assert compact_uia_control({"checked": True, "selected": True, "expanded": True}) == {
        "checked": True, "selected": True, "expanded": True
    }
    assert compact_uia_control({"role": "unknown", "checked": False})["checked"] is False
    assert compact_uia_control({"role": "checkbox", "checked": False, "operations": ["set_checked"]})["checked"] is False
    assert compact_uia_control({"role": "button", "checked": False}, default_operations=("set_checked",))["checked"] is False


def test_role_defaults_are_derived_from_semantic_operations_for_every_role():
    defaults = default_operations_by_role()
    assert set(defaults) == set(ROLE_TO_ID)
    for role in ROLE_TO_ID:
        expected = tuple(op for op in semantic_operations(Element(id=0, role=role, text=""), role_defaults=True) if op not in {"click", "hover", "focus"})
        assert defaults[role] == expected
    assert "operations" not in compact_uia_control({"role": "textbox", "operations": ["type"]}, default_operations=defaults["textbox"])
    assert compact_uia_control({"kind": "tree", "operations": ["select"]})["operations"] == ["select"]
    assert compact_uia_control({"role": "textbox", "operations": ["fill"]}, default_operations=defaults["textbox"])["operations"] == ["fill"]
    assert "kind" not in compact_uia_data({"navigation": [{"kind": "tree", "label": "Documents"}]})["navigation"][0]


def test_examples_for_obvious_operations_are_omitted():
    for op in ("click", "select", "expand", "set_checked"):
        assert "example" not in compact_uia_control({"example": {"op": op, "ref": "r1:n1"}})
    assert compact_uia_control({"example": {"op": "type", "ref": "r1:n1", "text": "text"}})["example"]["op"] == "type"


def test_parent_and_openable_paths_survive_only_for_duplicate_labels():
    unique = compact_uia_data({"navigation": [{
        "ref": "r1:n1", "kind": "tree", "role": "unknown", "label": "Home",
        "parent": "Navigation Pane / Desktop", "openable": "Navigation Pane > Desktop > Home",
        "selected": False, "operations": ["select"],
    }]})["navigation"][0]
    assert "parent" not in unique
    assert "openable" not in unique

    duplicate = compact_uia_data({"navigation": [
        {"ref": "r1:n2", "kind": "tree", "role": "unknown", "label": "Home",
         "parent": "Quick Access / Home", "openable": "Quick Access > Home", "selected": False,
         "operations": ["select"]},
        {"ref": "r1:n3", "kind": "tree", "role": "unknown", "label": "Home",
         "parent": "This PC / Home", "openable": "This PC > Home", "selected": False,
         "operations": ["select"]},
    ]})["navigation"]
    assert [item["openable"] for item in duplicate] == ["Quick Access > Home", "This PC > Home"]


def test_unique_path_is_kept_when_next_call_uses_it_and_nested_child_label_resolves():
    data = compact_uia_data({
        "navigation": [{"ref": "r1:n1", "kind": "tree", "role": "unknown", "label": "Documents",
                        "openable": "This PC > Documents"}],
        "next_call": {"tool": "open", "arguments": {"destination": "This PC > Documents"}},
    })
    assert data["navigation"][0]["openable"] == data["next_call"]["arguments"]["destination"]

    duplicated_path = compact_uia_data({"navigation": [{
        "label": "Documents", "hidden": True, "openable": "This PC > Documents",
        "next_call": {"tool": "open", "arguments": {"destination": "This PC > Documents"}},
    }]})["navigation"][0]
    assert "openable" not in duplicated_path
    assert duplicated_path["next_call"]["arguments"]["destination"] == "This PC > Documents"

    from grounder_tool.server.navigation import DestinationNavigator
    from grounder_tool.server.semantic import NavigationEdge
    from grounder_tool.server.safety import SafetyPolicy

    navigator = DestinationNavigator(extract=lambda _state: None, adapter_for=lambda _state: None,
                                     safety_policy=SafetyPolicy.default(), allowed_schemes=set())
    edge = NavigationEdge(1, "node-documents", "Documents", "documents", "other", "TreeItem",
                          ("This PC",), kind="tree", ref="r1:n1")
    chosen, ambiguous, _suggestions = navigator._choose_edge("Documents", [edge], (), set())
    assert chosen is not None and chosen.edge is edge
    assert not ambiguous


def test_other_control_parent_is_kept_for_duplicate_labels():
    controls = compact_uia_data({"other_controls": [
        {"ref": "r1:n1", "role": "button", "label": "Open", "parent": "Toolbar"},
        {"ref": "r1:n2", "role": "button", "label": "Open", "parent": "Dialog"},
    ]})["other_controls"]
    assert [item["parent"] for item in controls] == ["Toolbar", "Dialog"]

    receipt_controls = compact_uia_data({"post_state": {"controls": [
        {"label": "Open", "checked": False, "parent": "Toolbar"},
        {"label": "Open", "checked": True, "parent": "Dialog"},
    ]}})["post_state"]["controls"]
    assert [item["parent"] for item in receipt_controls] == ["Toolbar", "Dialog"]


def test_unique_other_control_label_drops_redundant_parent():
    item = compact_uia_data({"other_controls": [{
        "ref": "r1:n1", "role": "button", "label": "Save", "parent": "Toolbar",
    }]})["other_controls"][0]
    assert "parent" not in item


def test_same_defaults_are_compacted_in_nested_act_receipts():
    receipt = {"state_changes": [{"ref": "r1:n2", "role": "unknown", "label": "Home", "expanded": False}],
               "post_state": {"controls": [{"ref": "r1:n3", "role": "button", "label": "Remember", "selected": False}]}}
    assert compact_uia_data(receipt) == {
        "state_changes": [{"ref": "r1:n2", "label": "Home"}],
        "post_state": {"controls": [{"ref": "r1:n3", "role": "button", "label": "Remember"}]},
    }


def test_compaction_does_not_rewrite_unlisted_nested_payloads():
    data = {"surface_switch": {"role": "unknown", "checked": False, "openable": "A > B"},
            "resolution": {"operations": ["select"], "selected": False}}
    assert compact_uia_data(data) == data


def test_synthetic_uia_surface_url_is_omitted_when_title_is_identical():
    surface = {"id": "uia-1", "title": "Save as", "url": "uia://Save%20as", "adapter": "uia"}
    assert compact_uia_data({"surface": surface}) == {
        "surface": {"id": "uia-1", "title": "Save as", "adapter": "uia"}
    }
    custom = {"surface": {**surface, "url": "uia://document-path"}}
    assert compact_uia_data(custom)["surface"]["url"] == "uia://document-path"


def test_uia_act_drops_only_repeated_receipt_facts():
    receipt = compact_uia_act_receipt({
        "url": "uia://Example%20App", "title": "Example App",
        "action": {"op": "click", "ref": "r1:n1"}, "target_ref": "uia-1:r1:n1",
        "changed": ["same revision content; no record changes observed"],
        "resolution": {"identity_match": "exact_role_label_context"},
        "no_progress": {"warning": "keep this warning"},
    }, "uia-1")
    assert "url" not in receipt and "target_ref" not in receipt
    assert "changed" not in receipt and "resolution" not in receipt
    assert receipt["no_progress"]["warning"] == "keep this warning"


def test_act_collection_rows_become_a_count_and_read_rows_call():
    receipt = compact_uia_act_receipt({
        "post_state": {"collections": [
            {"name": "Items View", "rows": [{"label": "a.txt", "ref": "u00:001"}, "b.txt"], "more": 3,
             "selected": ["a.txt"], "kind": "list"},
            {"name": "Archive", "rows": "unchanged", "row_count": 12, "id": "internal-id"},
        ]},
    })
    assert receipt["post_state"]["collections"] == [
        {"name": "Items View", "row_count": 5, "rows": "changed",
         "next_call": {"tool": "read_rows", "arguments": {"collection": "Items View"}}},
        {"name": "Archive", "row_count": 12, "rows": "unchanged",
         "next_call": {"tool": "read_rows", "arguments": {"collection": "Archive"}}},
    ]


def test_act_state_change_wins_over_duplicate_post_state_control():
    receipt = compact_uia_act_receipt({
        "state_changes": [{"ref": "u00:001", "role": "checkbox", "label": "Show files",
                           "changes": {"checked": {"before": False, "after": True}}}],
        "post_state": {"controls": [
            {"role": "checkbox", "label": "Show files", "checked": True},
            {"role": "checkbox", "label": "Show folders", "checked": True},
        ]},
    })
    assert receipt["state_changes"][0]["changes"]["checked"]["after"] is True
    assert receipt["post_state"]["controls"] == [
        {"role": "checkbox", "label": "Show folders", "checked": True},
    ]


def test_committed_fact_removes_duplicate_state_value_but_keeps_ref_and_other_changes():
    receipt = compact_uia_act_receipt({
        "committed": ['checkbox "Display playlist tree" = on (committed)'],
        "state_changes": [{"ref": "u00:001", "role": "checkbox", "label": "Display playlist tree",
                           "changes": {"checked": {"before": False, "after": True},
                                       "selected": {"before": False, "after": True}}}],
    })
    assert receipt["committed"] == ['checkbox "Display playlist tree" = on (committed)']
    assert receipt["state_changes"] == [{
        "ref": "u00:001", "role": "checkbox", "label": "Display playlist tree",
        "changes": {"selected": {"after": True}},
    }]


def test_find_drops_a_call_repeated_by_next_call():
    call = {"tool": "act", "arguments": {"action": {"op": "click", "ref": "uia-1:r1:n1"}}}
    result = compact_uia_data({"matches": [
        {"type": "control", "text": "Open", "role": "button", "ref": "uia-1:r1:n1", "call": call},
        {"type": "control", "text": "Save", "role": "button", "ref": "uia-1:r1:n2", "call": {"tool": "act"}},
    ], "next_call": call})
    assert "call" not in result["matches"][0]
    assert result["matches"][0]["ref"] == "uia-1:r1:n1"
    assert result["matches"][1]["call"] == {"tool": "act"}


def test_record_diff_omits_zero_counts_and_false_page_replaced():
    receipt = compact_uia_act_receipt({"record_diff": {
        "changed": False, "counts": {"elements_added": 0, "elements_removed": 0, "total": 0},
        "page_replaced": False,
    }})
    assert receipt["record_diff"] == {"changed": False}


def test_completed_steps_keep_the_submitted_operations():
    receipt = compact_uia_act_receipt({
        "status": "completed", "steps": [{"op": "click"}, {"op": "type", "readback": {"value": "x"}}],
    })
    assert receipt["steps"] == [{"op": "click"}, {"op": "type", "readback": {"value": "x"}}]
    stopped = compact_uia_act_receipt({"status": "stopped", "steps": [{"op": "click"}]})
    assert stopped["steps"] == [{"op": "click"}]


def test_post_state_keeps_title_and_focus_even_when_they_repeat():
    core = GrounderCore([SimpleNamespace(name="uia")])
    core._last_post_state_obj = {"uia-1": {"title": "Settings", "focused": "Name"}}
    post = core._slim_post_state_deltas("uia-1", {"title": "Settings", "focused": "Name"})
    assert post == {"title": "Settings", "focused": "Name"}


def test_core_uia_result_envelopes_are_idempotent_for_each_tool_path():
    core = GrounderCore([SimpleNamespace(name="uia")])
    state = SurfaceState(id="uia-1", adapter="uia", kind="desktop.window")
    core.states[state.id] = state
    cases = {
        "snapshot": compact_uia_data({"navigation": [{"ref": "uia-1:r1:n1", "role": "unknown", "label": "Home"}]}),
        "find": compact_uia_data({"matches": [{"type": "control", "ref": "uia-1:r1:n2", "text": "Open", "score": 1}]}),
        "single_act": compact_uia_act_receipt({"status": "settled", "steps": [{"op": "click"}]}, state.id),
        "batch_act": compact_uia_act_receipt({"status": "completed", "steps": [{"op": "click"}], "record_diff": {"counts": {"total": 0}}}, state.id),
        "ocr": compact_uia_ocr({"coordinate_frame": {"origin": "window_top_left", "box_origin": "window_top_left"}, "lines": []}),
    }
    kinds = {"single_act": "act", "batch_act": "act"}
    for name, data in cases.items():
        kind = kinds.get(name, name)
        envelope = core._envelope(state.id, state.revision, kind, data)
        assert compact_uia_envelope(envelope) == envelope, name
    single = core._finish_act_receipt(
        core._envelope(state.id, state.revision, "act", {"status": "settled", "action": "click"}),
        {"op": "click"}, [], "full",
    )
    assert compact_uia_envelope(single) == single


def test_state_changes_omit_only_the_default_addition_type():
    compact = compact_uia_data({"state_changes": [
        {"type": "element_added", "ref": "r1:n1", "role": "button", "label": "New"},
        {"type": "element_removed", "ref": "r1:n2", "role": "button", "label": "Old"},
    ]})["state_changes"]
    assert compact == [
        {"ref": "r1:n1", "role": "button", "label": "New"},
        {"type": "element_removed", "ref": "r1:n2", "role": "button", "label": "Old"},
    ]


def test_ocr_omits_only_duplicate_frame_fields():
    source = {"coordinate_frame": {"origin": "window_top_left", "box_origin": "window_top_left",
                                   "viewport": [100, 80], "image_size": [100, 80], "window_id": 9},
              "lines": [{"text": "OK", "box": [10, 20, 20, 10], "center": [20, 25]},
                        {"text": "Other", "box": [0, 0, 4, 4], "center": [3, 3]}]}
    assert compact_uia_ocr(source) == {
        "coordinate_frame": {"origin": "window_top_left", "viewport": [100, 80], "window_id": 9},
        "lines": [{"text": "OK", "box": [10, 20, 20, 10], "center": [20, 25]},
                  {"text": "Other", "box": [0, 0, 4, 4], "center": [3, 3]}],
    }


def test_read_rows_drops_examples_only_when_rows_are_present_and_coverage_complete():
    result = compact_uia_read_rows({
        "answer_format": {"columns": {"name": {"id": "name", "kind": "string", "examples": ["a"], "example_count": 1}}},
        "rows": [["a"]], "coverage": {"complete": True}, "coverage_guidance": "all rows were read",
    })
    assert result["answer_format"]["columns"]["name"] == {"id": "name", "kind": "string"}
    assert "coverage_guidance" not in result
    partial = compact_uia_read_rows({"answer_format": {"columns": {"name": {"examples": ["a"]}}},
                                     "rows": [], "coverage": {"complete": False}, "coverage_guidance": "partial"})
    assert partial["answer_format"]["columns"]["name"]["examples"] == ["a"]
    assert partial["coverage_guidance"] == "partial"


def test_uia_act_readback_value_is_bounded_like_other_receipt_values():
    value = "line\n" * 2000
    result = compact_uia_act_receipt({"readback": {"value": value, "checked": True}})
    assert result["readback"]["value"] == value[:97] + "..."
    assert result["readback"]["checked"] is True


def test_web_and_macos_advertised_text_and_receipts_remain_unchanged():
    assert ACTION_DESCRIPTION == (
        'Run action as one op object or actions as a batch of 1-16; batches stop at the first failure or target change. '
        'Single {"op":"click","ref":"R"}; batch [{"op":"click","ref":"R"},{"op":"key","chord":"ENTER"}].'
    )
    assert SNAPSHOT_DESCRIPTION == "Capture initial/stale/missing state; open/act receipts are current."
    assert MACOS_DESKTOP_ACTION_DESCRIPTION == (
        'Run action or batch of 1-16. Typing focuses its target: do not pre-click it, and replace=true already selects existing text. '
        'Example actions=[{"op":"type","ref":"R","text":"x","replace":true},{"op":"key","chord":"CMD+S"}]. Batches stop at first failure.'
    )
    assert DESKTOP_SNAPSHOT_DESCRIPTION == "Capture missing/stale state after open; open/act receipts are current."
    assert WINDOWS_DESKTOP_ACTION_DESCRIPTION.endswith(
        f"Absent booleans are false; absent operations use defaults: {default_operations_description()}."
    )
    # addc845's Windows action text was 1,324 chars; the net growth stays under 150 chars.
    assert len(WINDOWS_DESKTOP_ACTION_DESCRIPTION) - 1324 <= 150
    assert default_operations_description() in WINDOWS_DESKTOP_ACTION_DESCRIPTION
    assert "ocr reads visible text as lines with click-ready centers, far cheaper than screenshot guessing loops" in WINDOWS_DESKTOP_INSTRUCTIONS
    assert "new_folder(name) creates and names a folder in one op" in WINDOWS_DESKTOP_ACTION_DESCRIPTION
    assert "Act result line is the verified outcome; snapshot or screenshot again only if it says not applied or unverified." in WINDOWS_DESKTOP_ACTION_DESCRIPTION
    assert 'End a batch with {"op":"snapshot"}, {"op":"find","text":"…"}, {"op":"screenshot"} or {"op":"ocr"} to read in one call.' in WINDOWS_DESKTOP_ACTION_DESCRIPTION
    assert "For UIA grids, type on the grid ref with 1-based row and column." not in WINDOWS_DESKTOP_ACTION_DESCRIPTION


def test_grid_cell_arguments_are_advertised_only_on_uia():
    operations = ["type", "click"]
    web_or_mac = adapter_action_schema(operations)
    uia = adapter_action_schema(operations, uia_grid=True)
    assert "row" not in web_or_mac["properties"]
    assert "column" not in web_or_mac["properties"]
    assert uia["properties"]["row"] == {"type": "integer"}
    assert uia["properties"]["column"] == {"type": "integer"}
    original = {"surface": "ax-window", "revision": 1, "kind": "act", "data": {
        "state_changes": [{"role": "unknown", "checked": False}],
        "record_diff": {"page_replaced": False},
    }}
    for adapter_name, adapter_surface in (("web", "web-1"), ("ax", "ax-window")):
        adapter = SimpleNamespace(name=adapter_name, extract=lambda _surface: None)
        core = GrounderCore(adapter)
        core.states[adapter_surface] = SurfaceState(
            id=adapter_surface, adapter=adapter_name, kind="web.page" if adapter_name == "web" else "desktop.window"
        )
        result = core._envelope(adapter_surface, 1, "find", original["data"])
        assert result["data"] == original["data"]


def test_refs_are_preserved_byte_for_byte():
    ref = "uia-81920764:r1:uia-hf74046e7"
    compact = compact_uia_data({"navigation": [{
        "ref": ref, "role": "unknown", "kind": "tree", "label": "Home",
        "selected": False, "operations": ["select"],
    }]})
    assert compact["navigation"][0]["ref"] == ref
