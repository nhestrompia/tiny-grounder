from __future__ import annotations

from types import SimpleNamespace

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.mcp_app import (
    ACTION_DESCRIPTION,
    DESKTOP_SNAPSHOT_DESCRIPTION,
    MACOS_DESKTOP_ACTION_DESCRIPTION,
    SNAPSHOT_DESCRIPTION,
    WINDOWS_DESKTOP_ACTION_DESCRIPTION,
)
from grounder_tool.server.uia_serialization import compact_uia_control, compact_uia_data
from grounder_tool.server.refs import SurfaceState


def test_unknown_role_is_omitted_but_control_identity_remains():
    assert compact_uia_control({"ref": "r1:n1", "role": "unknown", "label": "Home"}) == {
        "ref": "r1:n1", "label": "Home"
    }


def test_false_control_state_defaults_are_omitted_and_true_state_survives():
    compact = compact_uia_control({
        "label": "Remember", "checked": False, "selected": False, "expanded": False,
        "other": False,
    })
    assert compact == {"label": "Remember", "other": False}
    assert compact_uia_control({"checked": True, "selected": True, "expanded": True}) == {
        "checked": True, "selected": True, "expanded": True
    }


def test_operations_are_omitted_only_when_equal_to_role_or_kind_default():
    assert "operations" not in compact_uia_control({"kind": "tree", "operations": ["select"]})
    assert "operations" not in compact_uia_control({"role": "textbox", "operations": ["type"]})
    assert compact_uia_control({"kind": "tree", "operations": ["select", "expand"]})["operations"] == ["select", "expand"]
    assert compact_uia_control({"role": "menuitem", "operations": ["expand"]})["operations"] == ["expand"]


def test_examples_for_obvious_operations_are_omitted():
    for op in ("click", "select", "expand"):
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
               "post_state": {"controls": [{"label": "Remember", "checked": False}]}}
    assert compact_uia_data(receipt) == {
        "state_changes": [{"ref": "r1:n2", "label": "Home"}],
        "post_state": {"controls": [{"label": "Remember"}]},
    }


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
        "In Windows control lists, absent booleans mean false; absent operations mean defaults for the role or kind. "
        "Unique labels omit parent paths; duplicate labels keep them."
    )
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
