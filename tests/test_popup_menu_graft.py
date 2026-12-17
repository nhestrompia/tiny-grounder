"""Popup-menu grafting: open Win32/Qt menu popups join the extraction as clickable refs."""

from __future__ import annotations


def _node(name, ctype, children=None):
    return {
        "control_type": ctype, "name": name, "automation_id": "", "runtime_id": "",
        "native_window_handle": 0, "rect": [0, 0, 10, 10], "enabled": True,
        "offscreen": False, "focused": False, "is_dialog": False, "patterns": {},
        "children": children or [],
    }


def test_graft_rebases_paths_and_appends(monkeypatch):
    import grounder.extract.uia as xuia

    popup = _node("", "menu", [_node("New", "menuitem", [_node("Key", "menuitem")]), _node("Delete", "menuitem")])
    fake_paths = {"0": "EL-root", "0.0": "EL-new", "0.0.0": "EL-key", "0.1": "EL-delete"}

    monkeypatch.setattr(xuia, "enum_open_popup_menu_hwnds", lambda: [999])
    monkeypatch.setattr(xuia, "serialize_uia_element_cached", lambda element, max_depth=8: (popup, dict(fake_paths)))

    class FakeIUIA:
        class iuia:
            @staticmethod
            def ElementFromHandle(hwnd):
                return f"el-{hwnd}"

    class FakeDefs:
        @staticmethod
        def IUIA():
            return FakeIUIA

    monkeypatch.setattr(xuia, "_uia_live_defs", lambda: FakeDefs)

    root = _node("Registry Editor", "window", [_node("tree", "tree")])
    by_path = {"0": "main", "0.0": "main-tree"}
    grafted = xuia.graft_open_popup_menus(root, by_path)
    assert grafted == 1
    assert len(root["children"]) == 2
    assert root["children"][1] is popup
    # rebased: popup child index 1 → prefix 0.1
    assert by_path["0.1"] == "EL-root"
    assert by_path["0.1.0"] == "EL-new"
    assert by_path["0.1.0.0"] == "EL-key"
    assert by_path["0.1.1"] == "EL-delete"
    # originals untouched
    assert by_path["0"] == "main"


def test_graft_skips_empty_popups(monkeypatch):
    import grounder.extract.uia as xuia

    monkeypatch.setattr(xuia, "enum_open_popup_menu_hwnds", lambda: [999])
    monkeypatch.setattr(xuia, "serialize_uia_element_cached", lambda element, max_depth=8: (_node("", "menu"), {"0": "x"}))

    class FakeIUIA:
        class iuia:
            @staticmethod
            def ElementFromHandle(hwnd):
                return object()

    class FakeDefs:
        @staticmethod
        def IUIA():
            return FakeIUIA

    monkeypatch.setattr(xuia, "_uia_live_defs", lambda: FakeDefs)
    root = _node("w", "window", [_node("c", "tree")])
    by_path = {}
    assert xuia.graft_open_popup_menus(root, by_path) == 0
    assert len(root["children"]) == 1


def test_no_popups_is_noop(monkeypatch):
    import grounder.extract.uia as xuia
    monkeypatch.setattr(xuia, "enum_open_popup_menu_hwnds", lambda: [])
    root = _node("w", "window", [_node("c", "tree")])
    assert xuia.graft_open_popup_menus(root, {}) == 0
    assert len(root["children"]) == 1
