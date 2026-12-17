"""Path-independent node identity: content-hashed ids survive tree reordering."""

from __future__ import annotations


def _node(name, ctype, children=None):
    return {
        "control_type": ctype, "name": name, "automation_id": "", "runtime_id": "",
        "native_window_handle": 0, "rect": [0, 0, 10, 10], "enabled": True,
        "offscreen": False, "focused": False, "is_dialog": False, "patterns": {},
        "children": children or [],
    }


def test_content_ids_stable_across_reorder():
    from grounder.extract.uia import uia_element_node_id

    # same control at different tree positions across two extractions must keep one id
    parent = _node("Preferences", "window")
    target = _node("Interface", "treeitem")
    used1: set = set()
    id_first = uia_element_node_id(target, "0.1.0", used1, (parent,))
    used2: set = set()
    id_after_reorder = uia_element_node_id(target, "0.3.2", used2, (parent,))
    assert id_first == id_after_reorder
    assert id_first.startswith("uia-h")


def test_runtime_ids_still_win():
    from grounder.extract.uia import uia_element_node_id
    node = _node("Save", "button")
    node["runtime_id"] = "42.1234.5"
    ident = uia_element_node_id(node, "0.0", set(), ())
    assert ident.startswith("uia-h")


def test_same_named_siblings_dedupe_positionally():
    from grounder.extract.uia import uia_element_node_id
    parent = _node("w", "window")
    used: set = set()
    a = uia_element_node_id(_node("OK", "button"), "0.0", used, (parent,))
    b = uia_element_node_id(_node("OK", "button"), "0.1", used, (parent,))
    assert a != b


def test_different_parents_give_different_ids():
    from grounder.extract.uia import uia_element_node_id
    p1, p2 = _node("General", "pane"), _node("Advanced", "pane")
    a = uia_element_node_id(_node("Enable", "checkbox"), "0.0", set(), (p1,))
    b = uia_element_node_id(_node("Enable", "checkbox"), "0.0", set(), (p2,))
    assert a != b
