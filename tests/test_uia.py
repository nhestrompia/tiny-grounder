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


class FakeMenuItem:
    def __init__(self, log, label, invoke=None, expand=None):
        self.log = log
        self.label = label
        self.iface_invoke = invoke if invoke is not None else FakeInvoke(log)
        if expand is not None:
            self.iface_expand_collapse = expand
        self.clicked = False

    def window_text(self):
        return self.label

    def click_input(self):
        self.clicked = True
        self.log.append(("menu click_input", self.label))


class FakeWindow:
    def __init__(self, log):
        self.log = log
        self.menu_items = []

    def descendants(self, control_type=None):
        if control_type == "MenuItem":
            return list(self.menu_items)
        return []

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
    window.menu_items = [
        FakeMenuItem(log, "&File", expand=FakeExpandCollapse(log)),
        FakeMenuItem(log, "&Close\tCtrl+W"),
    ]
    perform_uia_action(window, None, {"op": "menu", "path": ["File", "Close"]})
    perform_uia_action(window, None, {"op": "focus"})
    assert ("scroll", "down", "page", 2, 0) in log
    assert ("window scroll", "up", "page", 1, 0) in log
    assert "Expand" in log
    assert "Invoke" in log
    assert ("menu", "File->Close", True) not in log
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


def test_uia_document_treeitem_and_radio_state_are_exposed_with_canonical_roles():
    raw = {
        "control_type": "Window",
        "name": "root",
        "rect": [0, 0, 200, 100],
        "children": [
            {
                "control_type": "Document",
                "name": "Text editor",
                "rect": [0, 0, 100, 20],
                "patterns": {"Value": {"value": "abc", "readonly": False}},
            },
            {
                "control_type": "TreeItem",
                "name": "Fixture parent",
                "rect": [0, 20, 100, 20],
                "patterns": {"ExpandCollapse": {"state": 0}},
            },
            {
                "control_type": "RadioButton",
                "name": "Choice Beta",
                "rect": [0, 40, 100, 20],
                "patterns": {"SelectionItem": {"selected": True}},
            },
        ],
    }
    page = page_from_tree(raw)
    by_text = {element.text: element for element in page.elements}
    assert by_text["Text editor"].role == "textbox"
    assert by_text["Fixture parent"].role == "unknown"
    assert by_text["Fixture parent"].tag == "treeitem"
    assert by_text["Fixture parent"].expanded is False
    assert by_text["Choice Beta"].checked is True
    assert by_text["Choice Beta"].selected is True


def test_cached_uia_serialization_uses_bulk_properties_and_indexes_live_elements():
    from grounder.extract.uia import (
        UIA_CACHE_PROPERTY_NAMES,
        live_uia_elements_by_node_id,
        serialize_cached_uia_tree,
    )

    class Dll:
        pass

    for index, name in enumerate(UIA_CACHE_PROPERTY_NAMES, 1):
        setattr(Dll, name, index)

    class IUia:
        UIA_dll = Dll
        known_control_type_ids = {50000: "window", 50004: "button", 50017: "treeitem"}

    class Defs:
        @staticmethod
        def IUIA():
            return IUia

    class Array:
        def __init__(self, values):
            self.values = values
            self.Length = len(values)

        def GetElement(self, index):
            return self.values[index]

    class Element:
        def __init__(self, props, children=()):
            self.props = props
            self.child_array = Array(list(children))

        def GetCachedPropertyValue(self, property_id):
            return self.props.get(property_id)

        def GetCachedChildren(self):
            return self.child_array

    def props(control_type, name, **extra):
        out = {
            Dll.UIA_ControlTypePropertyId: control_type,
            Dll.UIA_NamePropertyId: name,
            Dll.UIA_BoundingRectanglePropertyId: (0, 0, 40, 20),
            Dll.UIA_IsEnabledPropertyId: True,
            Dll.UIA_RuntimeIdPropertyId: (7, 8),
        }
        out.update(extra)
        return out

    child_props = props(50017, "Fixture parent")
    child_props.update({
        Dll.UIA_IsExpandCollapsePatternAvailablePropertyId: True,
        Dll.UIA_ExpandCollapseExpandCollapseStatePropertyId: 0,
    })
    child = Element(child_props)
    root = Element(props(50000, "root"), [child])
    serialized, elements_by_path = serialize_cached_uia_tree(root, Defs)
    assert serialized["children"][0]["control_type"] == "treeitem"
    assert serialized["children"][0]["patterns"]["ExpandCollapse"]["state"] == 0
    assert elements_by_path["0.0"] is child
    by_node = live_uia_elements_by_node_id(serialized, elements_by_path)
    assert by_node["uia-_7_8_"][0] is child


def test_scroll_prefers_nearest_scrollable_owner_and_menu_timeout_invoke_can_be_verified(monkeypatch):
    from grounder_tool.server.uia import _invoke_control, _perform_uia_scroll

    log = []

    class Scroll:
        CurrentVerticallyScrollable = True

    class Owner:
        iface_scroll = Scroll()

        def scroll(self, direction, amount, count=1, retry_interval=0):
            log.append(("owner scroll", direction, count))

        def parent(self):
            return None

    class Row:
        def __init__(self):
            self.owner = Owner()

        def parent(self):
            return self.owner

    class Window:
        pass

    result = _perform_uia_scroll(Window(), Row(), {"direction": "down", "pages": 2})
    assert result["method"] == "Scroll"
    assert ("owner scroll", "down", 2) in log

    class TimeoutInvoke:
        def Invoke(self):
            raise RuntimeError("COM timeout -2146233083")

    class Control:
        iface_invoke = TimeoutInvoke()

        def rectangle(self):
            return object()

    monkeypatch.setattr("grounder_tool.server.uia._modal_or_transition_for_window", lambda window: True)
    outcome = _invoke_control(Window(), Control())
    assert outcome["timeout_tolerated"] is True


def test_visible_and_semantic_names_drive_extraction_and_validation():
    from grounder.records import Element
    from grounder_tool.server.uia import validate_live_node

    raw = {
        "control_type": "Window",
        "name": "root",
        "rect": [0, 0, 200, 100],
        "children": [
            {"control_type": "Text", "name": "Accessible label", "visible_text": "Visible caption", "rect": [0, 0, 100, 20]},
            {"control_type": "ListItem", "name": "alpha", "semantic_name": "alpha.txt", "rect": [0, 20, 100, 20]},
        ],
    }
    page = page_from_tree(raw)
    by_text = {element.text for element in page.elements}
    assert "Visible caption" in by_text
    assert "alpha.txt" in by_text
    element = Element(id=1, role="option", text="alpha.txt", tag="listitem", abs_box=[0, 20, 100, 20])
    validate_live_node({"control_type": "ListItem", "name": "alpha", "semantic_name": "alpha.txt", "rect": [0, 20, 100, 20]}, element)


def test_edit_value_descendants_become_collection_cells():
    raw = {
        "control_type": "Window",
        "name": "root",
        "rect": [0, 0, 300, 120],
        "children": [{
            "control_type": "List",
            "name": "Items View",
            "rect": [0, 0, 300, 100],
            "children": [{
                "control_type": "ListItem",
                "name": "alpha",
                "automation_id": "0",
                "rect": [0, 0, 300, 20],
                "children": [
                    {"control_type": "Edit", "name": "Name", "rect": [0, 0, 100, 20], "patterns": {"Value": {"value": "alpha"}}},
                    {"control_type": "Edit", "name": "Type", "rect": [100, 0, 100, 20], "patterns": {"Value": {"value": "Text Document"}}},
                ],
            }],
        }],
    }
    page = page_from_tree(raw)
    row = page.collections[0].rows[0]
    assert [cell.text for cell in row.cells] == ["alpha", "Text Document"]


def test_explorer_shell_items_supply_filesystem_names_without_hardcoding_extensions():
    from grounder_tool.server.uia import augment_explorer_shell_item_names

    row = {
        "control_type": "ListItem",
        "name": "alpha",
        "automation_id": "0",
        "children": [{"control_type": "Edit", "name": "Name", "patterns": {"Value": {"value": "alpha"}}, "children": []}],
    }
    root = {"control_type": "Window", "name": "folder", "children": [{"control_type": "List", "name": "Items View", "children": [row]}]}
    changed = augment_explorer_shell_item_names(root, [("alpha", "alpha.log", r"C:\scratch\alpha.log")])
    assert changed == 1
    assert row["semantic_name"] == "alpha.log"
    assert row["children"][0]["semantic_name"] == "alpha.log"
    page = page_from_tree({"window": root, "title": "folder"})
    assert "alpha.log" in {element.text for element in page.elements}
    assert page.collections[0].rows[0].cells[0].text == "alpha.log"


def test_wait_for_new_surface_ignores_transient_launch_windows():
    from grounder_tool.server.uia import UIAutomationAdapter

    states = [
        [{"id": "uia-old"}],
        [{"id": "uia-old"}, {"id": "uia-transient"}],
        [{"id": "uia-old"}],
        [{"id": "uia-old"}, {"id": "uia-stable"}],
        [{"id": "uia-old"}, {"id": "uia-stable"}],
        [{"id": "uia-old"}, {"id": "uia-stable"}],
    ]

    class FakeAdapter(UIAutomationAdapter):
        def __init__(self):
            pass

        def surfaces(self):
            return states.pop(0) if states else [{"id": "uia-old"}, {"id": "uia-stable"}]

    assert FakeAdapter().wait_for_new_surface({"uia-old"}, timeout=2.0) == "uia-stable"


def test_activate_uia_window_uses_win32_foreground_activation(monkeypatch):
    import types

    import grounder_tool.server.uia as server_uia

    calls = []
    hwnd = 77
    fake = types.SimpleNamespace(
        IsIconic=lambda value: False,
        ShowWindow=lambda value, command: calls.append(("show", value, command)),
        BringWindowToTop=lambda value: calls.append(("top", value)),
        SetForegroundWindow=lambda value: calls.append(("foreground", value)),
        GetForegroundWindow=lambda: hwnd,
    )
    monkeypatch.setitem(__import__("sys").modules, "win32gui", fake)
    monkeypatch.setattr(server_uia.sys, "platform", "win32")

    class Window:
        handle = hwnd

    assert server_uia.activate_uia_window(Window()) is True
    assert ("show", hwnd, 5) in calls
    assert ("foreground", hwnd) in calls


def test_native_button_click_falls_back_when_the_message_is_not_delivered(monkeypatch):
    import grounder_tool.server.uia as server_uia

    monkeypatch.setattr(server_uia, "_native_window_handle", lambda control: 55)
    monkeypatch.setattr(server_uia, "_send_message_timeout", lambda *args: False)
    assert server_uia._native_button_click(object()) is None
    monkeypatch.setattr(server_uia, "_send_message_timeout", lambda *args: True)
    assert server_uia._native_button_click(object()) == {"method": "BM_CLICK", "windowed": True}


def test_cached_uia_action_resolution_reuses_the_full_reference_element(monkeypatch):
    import sys
    import types

    import grounder_tool.server.uia as server_uia
    from grounder_tool.server.adapter import AdapterError

    class ElementInfo:
        def __init__(self, element):
            self.element = element

    class Wrapper:
        def __init__(self, element_info):
            self.element_info = element_info

    uiawrapper = types.ModuleType("pywinauto.controls.uiawrapper")
    uiawrapper.UIAWrapper = Wrapper
    element_info_module = types.ModuleType("pywinauto.uia_element_info")
    element_info_module.UIAElementInfo = ElementInfo
    monkeypatch.setitem(sys.modules, "pywinauto.controls.uiawrapper", uiawrapper)
    monkeypatch.setitem(sys.modules, "pywinauto.uia_element_info", element_info_module)

    live_element = object()
    captured = {"control_type": "Button", "name": "Open", "semantic_name": "Open file", "rect": [1, 2, 30, 20]}
    monkeypatch.setattr(
        server_uia,
        "shallow_current_uia_element",
        lambda element: {"control_type": "Button", "name": "Open", "rect": [1, 2, 30, 20], "native_window_handle": 0},
    )
    found = server_uia.locate_uia_control(
        object(), "uia-open", cached_elements={"uia-open": (live_element, captured)}
    )
    assert found.control.element_info.element is live_element
    assert found.node["semantic_name"] == "Open file"

    def dead(element):
        raise RuntimeError("dead element")

    monkeypatch.setattr(server_uia, "shallow_current_uia_element", dead)
    try:
        server_uia.locate_uia_control(object(), "uia-open", cached_elements={"uia-open": (live_element, captured)})
    except AdapterError as exc:
        assert exc.code == "stale_ref"
    else:
        raise AssertionError("dead cached UIA elements must not be reused")


def test_uia_surface_enumeration_does_not_construct_uia_wrappers(monkeypatch):
    import sys
    import types

    import grounder_tool.server.uia as server_uia

    handles = [101, 202]

    def enum_windows(callback, extra):
        for hwnd in handles:
            callback(hwnd, extra)

    fake_gui = types.SimpleNamespace(
        EnumWindows=enum_windows,
        IsWindowVisible=lambda hwnd: True,
        GetWindowText=lambda hwnd: {101: "One", 202: "Two"}[hwnd],
        GetForegroundWindow=lambda: 202,
    )
    fake_process = types.SimpleNamespace(GetWindowThreadProcessId=lambda hwnd: (1, 9000 + hwnd))
    monkeypatch.setitem(sys.modules, "win32gui", fake_gui)
    monkeypatch.setitem(sys.modules, "win32process", fake_process)

    constructions = []

    class ElementInfo:
        def __init__(self, hwnd):
            constructions.append(hwnd)
            self.handle = hwnd

    class Wrapper:
        def __init__(self, element_info):
            self.element_info = element_info
            self.handle = element_info.handle

    uiawrapper = types.ModuleType("pywinauto.controls.uiawrapper")
    uiawrapper.UIAWrapper = Wrapper
    element_info_module = types.ModuleType("pywinauto.uia_element_info")
    element_info_module.UIAElementInfo = ElementInfo
    monkeypatch.setitem(sys.modules, "pywinauto.controls.uiawrapper", uiawrapper)
    monkeypatch.setitem(sys.modules, "pywinauto.uia_element_info", element_info_module)

    adapter = object.__new__(server_uia.UIAutomationAdapter)
    adapter._surfaces = {}
    adapter._last_pages = {}
    adapter._last_uia_elements = {}
    adapter._window_wrappers = {}
    adapter.declared_apps = set()

    surfaces = adapter.surfaces()
    assert [item["id"] for item in surfaces] == ["uia-101", "uia-202"]
    assert surfaces[1]["active"] is True
    assert constructions == []

    first = adapter._window_for("uia-101")
    second = adapter._window_for("uia-101")
    assert first is second
    assert constructions == [101]
