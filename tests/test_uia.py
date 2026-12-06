from __future__ import annotations

import json
from pathlib import Path

from grounder.extract.uia import page_from_tree
from grounder_tool.query import run_query
from grounder_tool.views import render

FIXTURES = Path(__file__).parent / "fixtures" / "uia"


def load(name: str):
    return page_from_tree(json.loads((FIXTURES / name).read_text()), page_id=name, site="fixture")


def test_uia_explorer_details_becomes_queryable_table():
    page = load("explorer_details.json")
    collection = page.collections[0]
    assert collection.kind == "table"
    assert [c["label"] for c in collection.columns] == ["Name", "Size", "Status"]
    assert [row.key for row in collection.rows] == ["file-alpha", "file-beta"]
    assert collection.rows[1].selected is True
    assert collection.rows[0].cells[1].value == 2
    assert collection.rows[0].cells[1].unit == "MB"
    result = run_query(page, collection.id, columns=["name", "size"], where=[("size", "gt", 3)])
    assert result.rows == [["beta.txt", {"value": 4, "unit": "MB"}]]
    assert result.row_keys == ["file-beta"]


def test_uia_settings_exposes_toggle_radio_and_range_state():
    page = load("settings_toggles.json")
    by_text = {element.text: element for element in page.elements}
    assert by_text["Location access"].checked is True
    assert by_text["Diagnostics"].checked == "mixed"
    assert by_text["Dark"].selected is True
    assert by_text["Dark"].group == "Theme"
    assert by_text["Volume"].value == "4"


def test_uia_tree_preserves_hierarchy_and_collapsed_coverage():
    page = load("tree_view.json")
    rows = {row.key: row for row in page.collections[0].rows}
    assert rows["receipts"].depth == 1
    assert rows["receipts"].parent_key == "inbox"
    assert rows["archive"].expanded is False
    assert rows["archive"].unvisited == 3
    assert page.collections[0].coverage["complete"] is False


def test_uia_pages_use_the_same_views_as_web_and_ax():
    page = load("explorer_details.json")
    view = render(page, "files", 250)
    assert "alpha.txt" in view.text
    assert "beta.txt" in view.text
    assert "rows 1-2 of 2" in view.text


class FakeInvoke:
    def __init__(self, log):
        self.log = log

    def Invoke(self):
        self.log.append("Invoke")


class FakeValue:
    def __init__(self, log, value=""):
        self.log = log
        self.CurrentValue = value
        self.CurrentIsReadOnly = False

    def SetValue(self, value):
        self.CurrentValue = value
        self.log.append(("Value.SetValue", value))


class FakeRangeValue:
    def __init__(self, log):
        self.log = log

    def SetValue(self, value):
        self.log.append(("RangeValue.SetValue", value))


class FakeSelectionItem:
    def __init__(self, log, selected=False):
        self.log = log
        self.CurrentIsSelected = selected

    def Select(self):
        self.CurrentIsSelected = True
        self.log.append("SelectionItem.Select")


class FakeToggle:
    def __init__(self, log, state=0):
        self.log = log
        self.CurrentToggleState = state

    def Toggle(self):
        self.CurrentToggleState = 0 if self.CurrentToggleState else 1
        self.log.append("Toggle")


class FakeExpandCollapse:
    def __init__(self, log):
        self.log = log

    def Expand(self):
        self.log.append("Expand")

    def Collapse(self):
        self.log.append("Collapse")


class FakeControl:
    def __init__(self, log):
        self.iface_invoke = FakeInvoke(log)
        self.iface_value = FakeValue(log, "abc")
        self.iface_range_value = FakeRangeValue(log)
        self.iface_selection_item = FakeSelectionItem(log)
        self.iface_toggle = FakeToggle(log)
        self.iface_expand_collapse = FakeExpandCollapse(log)
        self.log = log

    def scroll(self, direction, amount, count=1, retry_interval=0):
        self.log.append(("scroll", direction, amount, count, retry_interval))

    def set_focus(self):
        self.log.append("control focus")


class FakeWindow:
    def __init__(self, log):
        self.log = log

    def menu_select(self, path, exact=False):
        self.log.append(("menu", path, exact))

    def scroll(self, direction, amount, count=1, retry_interval=0):
        self.log.append(("window scroll", direction, amount, count, retry_interval))

    def set_focus(self):
        self.log.append("window focus")


def test_uia_action_dispatch_uses_control_patterns():
    from grounder.records import Element
    from grounder_tool.server.uia import perform_uia_action

    log = []
    control, window = FakeControl(log), FakeWindow(log)
    assert perform_uia_action(window, control, {"op": "click"})["method"] == "Invoke"
    assert perform_uia_action(window, control, {"op": "type", "text": "d", "replace": False})["method"] == "Value.SetValue"
    assert control.iface_value.CurrentValue == "abcd"
    assert perform_uia_action(window, control, {"op": "select"})["method"] == "SelectionItem.Select"
    assert perform_uia_action(window, control, {"op": "set_checked", "checked": True})["method"] == "Toggle"
    assert perform_uia_action(window, control, {"op": "expand", "expanded": True})["method"] == "ExpandCollapse.Expand"
    slider = Element(id=1, role="slider", text="Volume")
    assert perform_uia_action(window, control, {"op": "type", "text": "7"}, slider)["method"] == "RangeValue.SetValue"
    assert ("Invoke" in log) and ("Value.SetValue", "abcd") in log
    assert "SelectionItem.Select" in log and "Toggle" in log and "Expand" in log
    assert ("RangeValue.SetValue", 7.0) in log


def test_uia_action_dispatch_covers_window_menu_focus_scroll_and_radio_rules():
    from grounder.records import Element
    from grounder_tool.server.uia import perform_uia_action

    log = []
    control, window = FakeControl(log), FakeWindow(log)
    radio = Element(id=2, role="radio", text="Dark")
    control.iface_selection_item.CurrentIsSelected = False
    assert perform_uia_action(window, control, {"op": "set_checked", "checked": True}, radio)["method"] == "SelectionItem.Select radio"
    assert perform_uia_action(window, control, {"op": "set_checked", "checked": True}, radio)["method"] == "already-set"
    perform_uia_action(window, control, {"op": "scroll", "direction": "down", "pages": 2})
    perform_uia_action(window, None, {"op": "scroll", "direction": "up"})
    perform_uia_action(window, None, {"op": "menu", "path": ["File", "Close"]})
    perform_uia_action(window, None, {"op": "focus"})
    assert ("scroll", "down", "page", 2, 0) in log
    assert ("window scroll", "up", "page", 1, 0) in log
    assert ("menu", "File->Close", True) in log
    assert "window focus" in log


def test_uia_action_dispatch_rejects_radio_uncheck_and_reports_missing_patterns():
    import pytest

    from grounder.records import Element
    from grounder_tool.server.adapter import AdapterError
    from grounder_tool.server.uia import perform_uia_action

    log = []
    control, window = FakeControl(log), FakeWindow(log)
    radio = Element(id=2, role="radio", text="Dark")
    control.iface_selection_item.CurrentIsSelected = True
    with pytest.raises(AdapterError) as err:
        perform_uia_action(window, control, {"op": "set_checked", "checked": False}, radio)
    assert err.value.code == "unsupported"
    del control.iface_invoke
    with pytest.raises(AdapterError) as err:
        perform_uia_action(window, control, {"op": "click"})
    assert err.value.code == "not_actionable"


def test_validate_live_node_rechecks_identity_and_bounds():
    import pytest

    from grounder.records import Element
    from grounder_tool.server.adapter import AdapterError
    from grounder_tool.server.uia import validate_live_node

    element = Element(id=1, role="button", text="Save later", tag="button", abs_box=[10, 10, 50, 20])
    node = {"control_type": "Button", "name": "Save later", "rect": [11, 10, 50, 20]}
    validate_live_node(node, element)
    with pytest.raises(AdapterError) as err:
        validate_live_node({**node, "name": "Other"}, element)
    assert err.value.code == "stale_ref"
    with pytest.raises(AdapterError) as err:
        validate_live_node({**node, "rect": [100, 10, 50, 20]}, element)
    assert err.value.code == "invalid_bounds"


def test_locate_uia_control_uses_the_same_filtering_and_deduplication_as_extraction(monkeypatch):
    import sys
    import types

    from grounder.extract.uia import serialize_uia_element
    from grounder_tool.server.uia import locate_uia_control

    class Info:
        def __init__(self, control_type, name, children=(), automation_id=""):
            self.control_type = control_type
            self.name = name
            self._children = list(children)
            self.automation_id = automation_id
            self.rectangle = type("Rect", (), {"left": 1, "top": 2, "right": 41, "bottom": 22})()
            self.enabled = True
            self.offscreen = False
            self.runtime_id = None
            self.element = None

        def children(self):
            return list(self._children)

    ignored = Info("Pane", "duplicate")
    first = Info("Button", "duplicate", automation_id="same")
    second = Info("Button", "duplicate", automation_id="same")
    root = Info("Window", "root", [ignored, first, second])
    raw = serialize_uia_element(root)
    node_ids = []
    used = set()

    def walk(node, path):
        if node["control_type"] in {"button"}:
            node_ids.append(node)
        for index, child in enumerate(node["children"]):
            walk(child, f"{path}.{index}")

    class Wrapper:
        def __init__(self, element_info):
            self.element_info = element_info

    monkeypatch.setitem(sys.modules, "pywinauto", types.ModuleType("pywinauto"))
    controls = types.ModuleType("pywinauto.controls")
    uiawrapper = types.ModuleType("pywinauto.controls.uiawrapper")
    uiawrapper.UIAWrapper = Wrapper
    monkeypatch.setitem(sys.modules, "pywinauto.controls", controls)
    monkeypatch.setitem(sys.modules, "pywinauto.controls.uiawrapper", uiawrapper)

    class Window:
        element_info = root

    found = locate_uia_control(Window(), "uia-same-2")
    assert found.control.element_info is second
