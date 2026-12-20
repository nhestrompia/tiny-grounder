from __future__ import annotations

import json
from pathlib import Path

import pytest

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


def test_uia_window_titles_with_brackets_and_spaces_form_valid_urls():
    raw = {"window": {"control_type": "Window", "name": "Hosted", "rect": [0, 0, 100, 100], "children": []}}
    page = page_from_tree(raw, page_id="uia-1", site="Welcome - Visual Studio Code [Administrator]")
    assert page.url == "uia://Welcome%20-%20Visual%20Studio%20Code%20%5BAdministrator%5D"
    from urllib.parse import urlparse

    assert urlparse(page.url).scheme == "uia"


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


def test_multiline_type_to_custom_grid_uses_enter_tab_keys_without_clipboard(monkeypatch):
    from types import SimpleNamespace

    from grounder_tool.server import uia

    control = SimpleNamespace(element_info=SimpleNamespace(control_type="Custom"), set_focus=lambda: None)
    monkeypatch.setattr(uia, "_window_handle", lambda _window: 7)
    monkeypatch.setattr(uia, "foreground_window_handle", lambda: 7)
    calls = []
    monkeypatch.setattr(uia, "_send_key_sequence", lambda _target, sequence, **_kwargs: calls.append(sequence))
    monkeypatch.setattr(uia, "_paste_text_preserving_clipboard", lambda *_args: (_ for _ in ()).throw(AssertionError("clipboard used")))
    monkeypatch.setattr(uia, "_control_text_content", lambda *_args, **_kwargs: "a\nb\tc")
    monkeypatch.setattr(uia.time, "sleep", lambda *_args: None)

    result = uia._type_text_with_input(object(), control, "a\nb\tc", False, False)
    assert calls == ["a{ENTER}b{TAB}c"]
    assert result["method"] == "SendInput keyboard text"


def test_multiline_type_to_edit_uses_enter_tab_keys(monkeypatch):
    from types import SimpleNamespace

    from grounder_tool.server import uia

    control = SimpleNamespace(element_info=SimpleNamespace(control_type="Edit"), set_focus=lambda: None)
    calls = []
    monkeypatch.setattr(uia, "_window_handle", lambda _window: 7)
    monkeypatch.setattr(uia, "foreground_window_handle", lambda: 7)
    monkeypatch.setattr(uia, "_send_key_sequence", lambda _target, sequence, **_kwargs: calls.append(sequence))
    monkeypatch.setattr(uia, "_paste_text_preserving_clipboard", lambda *_args: (_ for _ in ()).throw(AssertionError("clipboard used")))
    monkeypatch.setattr(uia, "_control_text_content", lambda *_args, **_kwargs: "a\nb\tc")
    monkeypatch.setattr(uia.time, "sleep", lambda *_args: None)

    result = uia._type_text_with_input(object(), control, "a\nb\tc", True, False)
    assert calls == ["^a", "a{ENTER}b{TAB}c"]
    assert result["method"] == "SendInput keyboard text"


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

    def type_keys(self, keys, pause=None, with_spaces=False, with_tabs=False, set_foreground=True):
        self.log.append(("type_keys", keys, pause, with_spaces, with_tabs))
        if keys == "^a":
            self.iface_value.CurrentValue = ""
        elif keys == "^{END}":
            pass
        elif keys == "{ENTER}":
            self.iface_value.CurrentValue += "\n"
        else:
            plain = keys.replace("{ENTER}", "\n").replace("{TAB}", "\t")
            for char in "+^%()~":
                plain = plain.replace("{" + char + "}", char)
            plain = plain.replace("{{}", "{").replace("{}}", "}")
            self.iface_value.CurrentValue += plain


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
        self.handle = 1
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

    def type_keys(self, keys, pause=None, with_spaces=False, with_tabs=False, set_foreground=True):
        self.log.append(("window type_keys", keys, pause, with_spaces, with_tabs))


def test_uia_action_dispatch_uses_control_patterns(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.uia.foreground_window_handle", lambda: 1)
    monkeypatch.setattr("grounder_tool.server.uia.activate_uia_window", lambda window: True)
    from grounder.records import Element
    from grounder_tool.server.uia import perform_uia_action

    log = []
    control, window = FakeControl(log), FakeWindow(log)
    assert perform_uia_action(window, control, {"op": "click"})["method"] == "Invoke"
    assert perform_uia_action(window, control, {"op": "type", "text": "d", "replace": False})["method"] == "SendInput keyboard text"
    assert control.iface_value.CurrentValue == "abcd"
    assert perform_uia_action(window, control, {"op": "select"})["method"] == "SelectionItem.Select"
    assert perform_uia_action(window, control, {"op": "set_checked", "checked": True})["method"] == "Toggle"
    assert perform_uia_action(window, control, {"op": "expand", "expanded": True})["method"] == "ExpandCollapse.Expand"
    slider = Element(id=1, role="slider", text="Volume")
    assert perform_uia_action(window, control, {"op": "type", "text": "7"}, slider)["method"] == "RangeValue.SetValue"
    assert "Invoke" in log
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


def test_uia_click_falls_back_to_element_input_when_invoke_is_absent():
    from grounder_tool.server.uia import perform_uia_action

    log = []

    class PlainControl:
        def rectangle(self):
            class Rect:
                left, right, top, bottom = 10, 30, 10, 30
            return Rect()

        def click_input(self):
            log.append("element click")

    result = perform_uia_action(FakeWindow(log), PlainControl(), {"op": "click"})
    assert result["method"] == "SendInput element click"
    assert log == ["element click"]


def test_uia_click_uses_pointer_after_all_patterns_and_parent_activation_fail(monkeypatch):
    from grounder_tool.server.adapter import AdapterError
    from grounder_tool.server.uia import perform_uia_action

    class NoPattern:
        def rectangle(self):
            return type("Rect", (), {"left": 20, "top": 30, "right": 70, "bottom": 50})()

    monkeypatch.setattr("grounder_tool.server.uia._input_click_control", lambda *args, **kwargs: None)
    monkeypatch.setattr("grounder_tool.server.uia._invoke_control", lambda *args, **kwargs: (_ for _ in ()).throw(AdapterError("not_actionable", "no invoke")))
    monkeypatch.setattr("grounder_tool.server.uia._parent_action_control", lambda control: None)
    monkeypatch.setattr("grounder_tool.server.uia._pointer_click_control", lambda control: {"method": "pointer", "point": [45, 40]})
    assert perform_uia_action(FakeWindow([]), NoPattern(), {"op": "click"}) == {"method": "pointer", "point": [45, 40]}


def test_uia_pointer_fallback_clicks_center_of_visible_rectangle(monkeypatch):
    import sys
    from types import SimpleNamespace
    from grounder_tool.server import uia

    clicks = []
    fake_mouse = SimpleNamespace(click=lambda **kwargs: clicks.append(kwargs["coords"]))
    monkeypatch.setitem(sys.modules, "pywinauto", SimpleNamespace(mouse=fake_mouse))
    monkeypatch.setattr(uia, "_uia_screen_size", lambda: (800, 600))
    control = SimpleNamespace(rectangle=lambda: SimpleNamespace(left=10, top=20, right=30, bottom=40))
    assert uia._pointer_click_control(control) == {"method": "pointer", "point": [20, 30]}
    assert clicks == [(20, 30)]


def test_uia_type_with_newline_uses_keystrokes_and_ref_less_keeps_current_focus(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.uia.foreground_window_handle", lambda: 1)
    monkeypatch.setattr("grounder_tool.server.uia.activate_uia_window", lambda window: True)
    monkeypatch.setattr("grounder_tool.server.uia._paste_text_preserving_clipboard", lambda *args: (_ for _ in ()).throw(AssertionError("clipboard used")))
    monkeypatch.setattr("grounder_tool.server.uia._focused_control_type_name", lambda: "custom")
    from grounder_tool.server.uia import perform_uia_action

    log = []
    window = FakeWindow(log)
    result = perform_uia_action(window, None, {"op": "type", "text": "1\t2\n3"})
    assert result["method"] == "SendInput keyboard text"
    assert ("window type_keys", "1{TAB}2{ENTER}3", 0.02, True, True) in log
    assert "window focus" not in log


def test_uia_file_name_write_aligns_save_type_only_on_common_dialog():
    from grounder_tool.server import uia

    class Info:
        def __init__(self, control_type, name):
            self.control_type, self.name = control_type, name

    class Item:
        def __init__(self, name):
            self.element_info = Info("ListItem", name)
            self.selected = False
        def window_text(self): return self.element_info.name
        def iface_selection_item(self): return None

    class Combo:
        def __init__(self, selected):
            self.element_info = Info("ComboBox", "Save as type:")
            self.value = selected
            self.items = [Item("Paint project (*.paint)"), Item("PNG image (*.png)")]
            self.items[0].selected = selected.startswith("Paint")
            self.items[1].selected = selected.startswith("PNG")
            self.iface_value = type("Value", (), {})()
            self.iface_value.CurrentValue = selected
        def window_text(self): return "Save as type:"
        def descendants(self, control_type=None): return self.items

    class Edit:
        def __init__(self, label): self.element_info = Info("Edit", label)
        def window_text(self): return self.element_info.name

    class Window:
        def __init__(self, combo): self.combo = combo
        def descendants(self): return [self.combo]

    edit = Edit("File name:")
    selected = Combo("PNG image (*.png)")
    assert uia._file_dialog_type_after_filename_write(Window(selected), edit, "C:\\out.png") == {"file_type": "PNG image (*.png)"}

    wrong = Combo("Paint project (*.paint)")
    def select_option(window, combo, action, *args, **kwargs):
        wanted = action["values"][0]
        combo.iface_value.CurrentValue = wanted
        for item in combo.items: item.selected = item.window_text() == wanted
        return {"verified": True}
    original = uia.perform_uia_action
    uia.perform_uia_action = select_option
    try:
        assert uia._file_dialog_type_after_filename_write(Window(wrong), edit, "C:\\out.png") == {"file_type": "PNG image (*.png)"}
    finally:
        uia.perform_uia_action = original

    missing = Combo("Paint project (*.paint)")
    missing.items = [missing.items[0]]
    assert uia._file_dialog_type_after_filename_write(Window(missing), edit, "C:\\out.png") == {
        "file_type_mismatch": True, "file_type": "Paint project (*.paint)", "requested_extension": ".png",
    }
    assert uia._file_dialog_type_after_filename_write(Window(selected), Edit("Other field"), "C:\\out.png") == {}


def test_menu_label_ignores_accelerators_ellipsis_and_case():
    from grounder_tool.server.uia import _find_menu_item, _menu_label

    assert _menu_label("&Modify...") == _menu_label("modify")
    window = FakeWindow([])
    expected = FakeMenuItem([], "&Modify...")
    window.menu_items = [expected]
    assert _find_menu_item(window, "modify") is expected


def test_uia_drag_uses_element_frames():
    from grounder_tool.server.uia import perform_uia_action

    log = []

    class Rect:
        def __init__(self, left, top):
            self.left, self.top = left, top
            self.right, self.bottom = left + 20, top + 20

    class DragControl:
        def __init__(self, left, top):
            self.rect = Rect(left, top)

        def rectangle(self):
            return self.rect

        def drag_mouse_input(self, dst, absolute=True):
            log.append((dst, absolute))

    source, target = DragControl(10, 20), DragControl(110, 120)
    result = perform_uia_action(FakeWindow(log), source, {"op": "drag"}, target_control=target)
    assert result["method"] == "SendInput element drag"
    assert log == [((120, 130), True)]


def test_uia_focused_type_uses_keyboard_input(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.uia.foreground_window_handle", lambda: 1)
    monkeypatch.setattr("grounder_tool.server.uia.activate_uia_window", lambda window: True)
    from grounder_tool.server.uia import perform_uia_action

    log = []
    result = perform_uia_action(FakeWindow(log), None, {"op": "type", "text": "a+b\n"})
    assert result["method"] == "SendInput keyboard text"
    assert ("window type_keys", "a{+}b{ENTER}", 0.02, True, True) in log
    assert "window focus" not in log


def test_uia_focusless_key_preserves_the_currently_focused_control(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.uia.foreground_window_handle", lambda: 1)
    from grounder_tool.server.uia import perform_uia_action

    log = []
    result = perform_uia_action(FakeWindow(log), None, {"op": "key", "chord": "ENTER"})
    assert result["method"] == "SendInput"
    assert ("window type_keys", "{ENTER}", 0.02, True, True) in log
    assert "window focus" not in log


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
    child_key = next(key for key, (element, _node) in by_node.items() if element is child)
    assert child_key.startswith("uia-h") and len(child_key.split("-")[1]) == 9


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


def test_hosted_frame_core_pair_prefers_content_projection_and_marks_it_active(monkeypatch):
    import sys
    import types

    import grounder_tool.server.uia as server_uia

    frame, core = 101, 202
    frame_pid, core_pid = 10, 20

    def enum_windows(callback, extra):
        for hwnd in (frame, core):
            callback(hwnd, extra)

    fake_gui = types.SimpleNamespace(
        EnumWindows=enum_windows,
        IsWindowVisible=lambda hwnd: True,
        GetWindowText=lambda hwnd: "Settings",
        GetClassName=lambda hwnd: {frame: "ApplicationFrameWindow", core: "Windows.UI.Core.CoreWindow"}[hwnd],
        GetWindowRect=lambda hwnd: (0, 0, 400, 300) if hwnd == frame else (8, 8, 392, 292),
        GetForegroundWindow=lambda: frame,
    )
    fake_process = types.SimpleNamespace(
        GetWindowThreadProcessId=lambda hwnd: (0, {frame: frame_pid, core: core_pid}[hwnd]),
        GetModuleFileNameEx=lambda process, module: {
            frame_pid: r"C:\Windows\System32\ApplicationFrameHost.exe",
            core_pid: r"C:\Windows\ImmersiveControlPanel\SystemSettings.exe",
        }[process],
    )
    fake_api = types.SimpleNamespace(OpenProcess=lambda access, inherit, pid: pid, CloseHandle=lambda process: None)
    monkeypatch.setitem(sys.modules, "win32gui", fake_gui)
    monkeypatch.setitem(sys.modules, "win32process", fake_process)
    monkeypatch.setitem(sys.modules, "win32api", fake_api)

    class ElementInfo:
        def __init__(self, hwnd):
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
    adapter._surface_metadata = {}
    adapter._surface_replacements = {}
    adapter._process_metadata_cache = {}
    adapter.declared_apps = set()

    surfaces = {item["id"]: item for item in adapter.surfaces()}
    assert surfaces["uia-101"]["active"] is False
    assert surfaces["uia-202"]["active"] is True
    assert adapter.replacement_for("uia-101") == "uia-202"
    assert adapter._preferred_surface_id({"uia-101", "uia-202"}) == "uia-202"
    assert adapter._window_for("uia-101").handle == core


def test_uia_closed_surface_rebinds_to_unique_recent_same_app_window():
    import grounder_tool.server.uia as server_uia

    adapter = object.__new__(server_uia.UIAutomationAdapter)
    now = server_uia.time.monotonic()
    adapter._surface_metadata = {
        11: {
            "handle": 11,
            "pid": 30,
            "title": "Settings",
            "class_name": "Windows.UI.Core.CoreWindow",
            "exe_base": "systemsettings.exe",
            "aumid": "package!app",
            "app_key": "aumid:package!app",
            "app_group": "aumid:package!app",
            "last_seen": now - 0.05,
            "missing_since": now,
        }
    }
    adapter._surface_replacements = {}
    adapter._surfaces = {"uia-11": {"id": "uia-11"}}
    adapter._window_wrappers = {}
    adapter._window_handles = lambda: [22]
    adapter._scan_surface_infos = lambda: [{
        "handle": 22,
        "pid": 30,
        "title": "Settings",
        "class_name": "Windows.UI.Core.CoreWindow",
        "exe_base": "systemsettings.exe",
        "aumid": "package!app",
        "app_key": "aumid:package!app",
        "app_group": "aumid:package!app",
        "first_seen": now - 0.02,
    }]

    class Wrapper:
        def __init__(self, handle):
            self.handle = handle

    adapter._wrap_window_handle = lambda handle: Wrapper(handle)
    assert adapter.resolve_replacement_surface("uia-11") == "uia-22"
    assert adapter._window_for("uia-11").handle == 22
    assert adapter.replacement_for("uia-11") == "uia-22"


def test_uia_content_wait_returns_after_populated_tree_is_stable():
    from grounder.records import Element, Page
    from grounder_tool.server.uia import UIAutomationAdapter

    adapter = object.__new__(UIAutomationAdapter)
    adapter._surface_replacements = {}

    def page_with(count: int) -> Page:
        return Page(
            "uia-1", "uia://uia-1", "windows", "Settings", [800, 600], [800, 600],
            [Element(index, "button", f"Button {index}", node_id=f"n{index}") for index in range(count)],
        )

    sparse = page_with(1)
    rich = page_with(6)
    pages = [sparse, rich, rich]
    calls = []

    def snapshot(surface: str) -> Page:
        calls.append(surface)
        return pages.pop(0) if pages else rich

    adapter.snapshot = snapshot
    surface, page = adapter.wait_for_content_ready("uia-1", timeout=2.0)
    assert surface == "uia-1"
    assert page is rich
    assert calls == ["uia-1", "uia-1", "uia-1"]
    assert adapter.navigation_content_ready(sparse, 0.2) is False
    assert adapter.navigation_content_ready(sparse, 1.0) is True
    assert adapter.navigation_content_ready(rich, 0.0) is True


def test_uia_content_wait_follows_replacement_surface():
    from grounder.records import Element, Page
    from grounder_tool.server.adapter import AdapterError
    from grounder_tool.server.uia import UIAutomationAdapter

    adapter = object.__new__(UIAutomationAdapter)
    adapter._surface_replacements = {}
    rich = Page(
        "uia-2", "uia://uia-2", "windows", "Settings", [800, 600], [800, 600],
        [Element(index, "button", f"Button {index}", node_id=f"n{index}") for index in range(6)],
    )
    calls = []

    def snapshot(surface: str) -> Page:
        calls.append(surface)
        if surface == "uia-1":
            adapter._surface_replacements["uia-1"] = "uia-2"
            raise AdapterError("unavailable", "window closed")
        return rich

    adapter.snapshot = snapshot
    surface, page = adapter.wait_for_content_ready("uia-1", timeout=2.0)
    assert surface == "uia-2"
    assert page is rich
    assert calls[:3] == ["uia-1", "uia-2", "uia-2"]


def test_core_migrates_revision_state_to_adapter_certified_replacement_surface():
    from grounder.records import Element, Page
    from grounder_tool.server import compat_v1
    from grounder_tool.server.adapter import DesktopAdapter
    from grounder_tool.server.core import GrounderCore

    def page(surface: str, label: str = "Open") -> Page:
        return Page(
            surface, f"uia://{surface}", "windows", "Settings", [800, 600], [800, 600],
            [Element(0, "button", label, node_id="n1", abs_box=[1, 2, 30, 20])],
        )

    class RebindingAdapter(DesktopAdapter):
        name = "uia"
        capabilities = {"extract": True, "click": True}
        capability_notes = {}

        def __init__(self):
            self.current = "uia-1"
            self.replacements = {}
            self.dispatched = False
            self.replacement_discovered = False

        def surfaces(self):
            return [{"id": self.current, "kind": "desktop.window", "title": "Settings", "active": True}]

        def replacement_for(self, surface: str):
            target = surface
            seen = {target}
            while target in self.replacements:
                target = self.replacements[target]
                if target in seen:
                    return None
                seen.add(target)
            return target if target != surface else None

        def canonical_surface(self, surface: str):
            return self.replacement_for(surface) or surface

        def resolve_replacement_surface(self, surface: str):
            return self.replacement_for(surface)

        def snapshot(self, surface: str):
            if self.dispatched and not self.replacement_discovered:
                self.replacements["uia-1"] = "uia-2"
                self.current = "uia-2"
                self.replacement_discovered = True
            return page(self.canonical_surface(surface))

        def act(self, surface: str, action, node_id=None):
            self.dispatched = True
            return {"before": {"title": "Settings", "url": "uia://uia-1"}, "after": {"title": "Settings", "url": "uia://uia-1"}}

        def open_target(self, kind: str, target: str, disposition: str = "current"):
            return self.current

        def crop_bounds(self, surface: str, node_id: str):
            return None

    core = GrounderCore(RebindingAdapter())
    observed = core.snapshot("uia-1", budget=200)
    assert "error" not in observed, observed
    revision = observed["revision"]
    acted = compat_v1.act_action(core, "uia-1", revision, {"click": {"ref": f"uia-1:r{revision}:n1"}})
    assert "error" not in acted, acted
    assert acted["surface"] == "uia-2"
    assert acted["data"]["surface_rebound"] == {"from": "uia-1", "to": "uia-2"}
    assert "uia-1" not in core.states
    assert core._state("uia-1") is core.states["uia-2"]
    assert core.states["uia-2"].page is not None
    assert next(iter(core.states["uia-2"].refs)).startswith("uia-2:r")
    core.close()

    late = RebindingAdapter()
    late.current = "uia-2"
    late.replacements["uia-1"] = "uia-2"
    late_core = GrounderCore(late)
    assert late_core._state("uia-1").id == "uia-2"
    late_core.close()


def test_named_empty_list_is_visible_as_element_and_empty_collection():
    from grounder.extract.uia import page_from_tree

    page = page_from_tree({
        "title": "Fixture",
        "rect": [0, 0, 400, 300],
        "children": [
            {"control_type": "list", "name": "Drop target", "rect": [180, 20, 150, 80], "enabled": True, "children": []},
        ],
    })
    target = next(element for element in page.elements if element.text == "Drop target")
    assert target.role == "other"
    assert target.tag == "list"
    collection = next(collection for collection in page.collections if collection.label == "Drop target")
    assert collection.rows == []
    assert collection.coverage["state"] == "empty"

    from grounder_tool.server.core import GrounderCore
    from grounder_tool.server.refs import SurfaceState

    state = SurfaceState("uia-test", "uia", "desktop", revision=3)
    state.page = page
    relevant = GrounderCore._relevant_collections(state, page, {"entries": [{"type": "changed", "collection": collection.id}]})
    import re
    assert re.fullmatch(r"u[0-9a-z]{2}:[0-9a-z]{3}", relevant[0]["ref"])

    from grounder_tool.server.receipts import slim_collection

    assert slim_collection(relevant[0])["ref"] == relevant[0]["ref"]


class FakeRectControl(FakeControl):
    def rectangle(self):
        class Rect:
            left, top, right, bottom = 10, 10, 60, 40
        return Rect()


def test_uia_context_menu_right_clicks_verifies_menu_and_invokes_item(monkeypatch):
    from grounder_tool.server import uia

    log = []
    clicks = []
    monkeypatch.setattr(uia, "_menu_owner_windows", lambda window: [window])
    monkeypatch.setattr(uia, "_send_key_sequence", lambda target, seq: log.append(("esc", seq)))

    class FakeMouse:
        def right_click(self, coords=None):
            clicks.append(coords)
            window.menu_items = [FakeMenuItem(log, "&Mark Context")]

    import sys
    import types

    fake_pywinauto = types.ModuleType("pywinauto")
    fake_pywinauto.mouse = FakeMouse()
    monkeypatch.setitem(sys.modules, "pywinauto", fake_pywinauto)

    window = FakeWindow(log)
    control = FakeRectControl(log)
    outcome = uia.perform_uia_action(window, control, {"op": "context_menu", "path": ["Mark Context"]})
    assert outcome["method"].startswith("right-click context menu")
    assert clicks == [(35, 25)]
    assert "Invoke" in log


def test_uia_context_menu_without_menu_is_not_actionable(monkeypatch):
    from grounder_tool.server import uia

    log = []
    monkeypatch.setattr(uia, "_menu_owner_windows", lambda window: [window])
    monkeypatch.setattr(uia.time, "monotonic", iter([0.0, 0.5, 1.0, 1.5, 2.5]).__next__)

    class FakeMouse:
        def right_click(self, coords=None):
            pass

    import sys
    import types

    fake_pywinauto = types.ModuleType("pywinauto")
    fake_pywinauto.mouse = FakeMouse()
    monkeypatch.setitem(sys.modules, "pywinauto", fake_pywinauto)

    window = FakeWindow(log)
    control = FakeRectControl(log)
    try:
        uia.perform_uia_action(window, control, {"op": "context_menu", "path": ["Nope"]})
        raise AssertionError("expected not_actionable")
    except Exception as exc:
        assert "not_actionable" in str(exc) or getattr(exc, "code", "") == "not_actionable"


def test_uia_context_menu_uses_focused_keyboard_target_without_bounds(monkeypatch):
    from grounder_tool.server import uia

    log = []
    calls = []
    window = FakeWindow(log)
    control = FakeControl(log)
    monkeypatch.setattr(uia, "_control_center", lambda _control: None)
    monkeypatch.setattr(uia, "foreground_window_handle", lambda: window.handle)
    monkeypatch.setattr(uia, "_focused_uia_control", lambda: control)
    monkeypatch.setattr(uia, "_same_uia_control", lambda left, right: left is right)
    monkeypatch.setattr(uia, "_menu_owner_windows", lambda _window: [window])

    def send_key(target, sequence, **kwargs):
        calls.append((target, sequence, kwargs))
        window.menu_items = [FakeMenuItem(log, "Modify")]

    monkeypatch.setattr(uia, "_send_key_sequence", send_key)
    result = uia.perform_uia_action(window, control, {"op": "context_menu", "path": ["Modify"]})

    assert result["method"].startswith("keyboard context menu")
    assert calls == [(control, "+{F10}", {"vk_packet": False})]
    assert "control focus" in log
    assert "Invoke" in log


def test_uia_select_row_verifies_and_repairs_failed_click_selection(monkeypatch):
    from types import SimpleNamespace
    from grounder_tool.server import uia

    log = []
    selected = {"value": False}

    class SelectionPattern:
        @property
        def CurrentIsSelected(self):
            return selected["value"]

        def Select(self):
            log.append("SelectionItem.Select")
            selected["value"] = True

    class Row(FakeControl):
        def __init__(self):
            super().__init__(log)
            self.iface_selection_item = SelectionPattern()
            self.element_info = SimpleNamespace(control_type="ListItem", class_name="ListViewItem")

    row = Row()
    window = FakeWindow(log)
    monkeypatch.setattr(uia, "_input_click_control", lambda _control, _window, **_kwargs: {"method": "SendInput element click"})
    monkeypatch.setattr(uia, "_guarded_provider_call", lambda _window, _control, name, call: (call(), {"method": name})[1])
    result = uia.perform_uia_action(window, row, {"op": "select", "ref": "row-ref"})

    assert result["verified"] is True
    assert result["selected"] is True
    assert result["method"] == "SelectionItem.Select verified"
    assert log == ["SelectionItem.Select"]


def test_uia_click_uses_actionable_parent_when_target_has_no_invoke(monkeypatch):
    from grounder.records import Element
    from grounder_tool.server.adapter import AdapterError
    from grounder_tool.server import uia as uia_module

    calls = []

    class Parent:
        element_info = type("Info", (), {"control_type": "Hyperlink"})()

    parent = Parent()

    class Target:
        element_info = type("Info", (), {"control_type": "Text"})()

        def parent(self):
            return parent

    target = Target()
    monkeypatch.setattr(uia_module, "_input_click_control", lambda *_args, **_kwargs: None)

    def invoke(_window, control):
        calls.append(control)
        if control is target:
            raise AdapterError("not_actionable", "text has no Invoke")
        return {"method": "Invoke"}

    monkeypatch.setattr(uia_module, "_invoke_control", invoke)
    result = uia_module.perform_uia_action(object(), target, {"op": "click"}, Element(1, "static", "Filter"))
    assert result == {"method": "Invoke"}
    assert calls == [target, parent]


def test_uia_menu_leaf_prefers_input_click_over_blocking_invoke(monkeypatch):
    """A modal-opening menu Invoke wedges the worker's COM apartment; the leaf must use input instead."""
    from grounder_tool.server import uia

    log = []
    clicks = []

    class RectItem(FakeMenuItem):
        def rectangle(self):
            class Rect:
                left, top, right, bottom = 10, 10, 50, 30
            return Rect()

    class FakeMouse:
        def click(self, coords=None, button="left"):
            clicks.append(coords)

    import sys
    import types

    fake_pywinauto = types.ModuleType("pywinauto")
    fake_pywinauto.mouse = FakeMouse()
    monkeypatch.setitem(sys.modules, "pywinauto", fake_pywinauto)

    window = FakeWindow(log)
    item = RectItem(log, "Open Fixture Sheet")
    outcome = uia._activate_leaf_menu_item(window, item)
    assert outcome["method"] == "SendInput menuitem click"
    assert clicks == [(30, 20)]
    assert "Invoke" not in log


def test_uia_menu_leaf_falls_back_to_invoke_without_rectangle(monkeypatch):
    from grounder_tool.server import uia

    log = []
    window = FakeWindow(log)
    item = FakeMenuItem(log, "Open Fixture Sheet")
    outcome = uia._activate_leaf_menu_item(window, item)
    assert "Invoke" in outcome["method"]
    assert "Invoke" in log


def test_uia_reset_thread_state_drops_com_caches_but_keeps_surfaces():
    from grounder_tool.server.uia import UIAutomationAdapter

    adapter = object.__new__(UIAutomationAdapter)
    adapter._window_wrappers = {1: object()}
    adapter._last_uia_elements = {"uia-1": {"x": (object(), {})}}
    adapter._surfaces = {"uia-1": {"hwnd": 1, "title": "fixture"}}
    adapter._last_pages = {"uia-1": object()}
    adapter.reset_thread_state()
    assert adapter._window_wrappers == {}
    assert adapter._last_uia_elements == {}
    # Surface registrations are plain metadata: references must stay valid after a reset.
    assert adapter._surfaces == {"uia-1": {"hwnd": 1, "title": "fixture"}}
    assert "uia-1" in adapter._last_pages

def test_direct_rows_join_realized_row_actions_by_name():
    def tree(row_names):
        children = [
            {"control_type": "Header", "name": "", "children": [
                {"control_type": "HeaderItem", "name": "Name"}, {"control_type": "HeaderItem", "name": "Size"},
            ]},
        ]
        for row in row_names:
            children.append({
                "control_type": "DataItem", "name": row, "rect": [110, 160, 880, 24],
                "children": [{"control_type": "Edit", "name": row, "rect": [120, 162, 200, 20]}],
            })
        return {"window": {"control_type": "Window", "name": "scratch", "rect": [0, 0, 900, 600], "children": [
            {"control_type": "Table", "name": "Items", "rect": [110, 130, 880, 500], "children": children},
        ]}}

    def provider(node):
        return {"columns": ["Name", "Size"], "rows": [["alpha.txt", "10"], ["beta.txt", "20"], ["gamma.txt", "30"]], "count": 3}

    page = page_from_tree(tree(["alpha.txt", "beta.txt"]), page_id="uia-1", site="fixture", row_provider=provider)
    collection = page.collections[0]
    rows = {row.cells[0].text: row for row in collection.rows}
    assert rows["alpha.txt"].actions, "visible realized rows must carry actionable elements"
    assert rows["beta.txt"].actions
    assert not rows["gamma.txt"].actions, "unrealized shell rows have no clickable element"


def test_direct_rows_join_matches_extension_hidden_display_names():
    def provider(node):
        return {"columns": ["Name", "Size"], "rows": [["alpha.txt", "10"]], "count": 1}

    raw = {"window": {"control_type": "Window", "name": "scratch", "rect": [0, 0, 900, 600], "children": [
        {"control_type": "Table", "name": "Items", "rect": [110, 130, 880, 500], "children": [
            {"control_type": "Header", "name": "", "children": [{"control_type": "HeaderItem", "name": "Name"}]},
            {"control_type": "DataItem", "name": "alpha", "rect": [110, 160, 880, 24],
             "children": [{"control_type": "Edit", "name": "alpha", "rect": [120, 162, 200, 20]}]},
        ]},
    ]}}
    page = page_from_tree(raw, page_id="uia-1", site="fixture", row_provider=provider)
    assert page.collections[0].rows[0].actions, "extension-hidden Explorer labels join on the filesystem stem"

def test_clipboard_chord_receipts_carry_clipboard_text(monkeypatch):
    """Copy/cut/paste chords must not be blind: the clipboard content is the evidence."""
    import types as _types
    from grounder_tool.server import uia as server_uia

    monkeypatch.setattr(server_uia, "_read_clipboard_text", lambda: "copied line two")

    class FakeControl:
        def set_focus(self):
            pass

    class FakeWindow:
        def set_focus(self):
            pass

    sent = []
    monkeypatch.setattr(server_uia, "_send_key_sequence", lambda target, keys, vk_packet=False: sent.append(keys))
    monkeypatch.setattr(server_uia, "_window_handle", lambda window: 100)
    monkeypatch.setattr(server_uia, "foreground_window_handle", lambda: 100)

    result = server_uia.perform_uia_action(FakeWindow(), FakeControl(), {"op": "key", "chord": "CTRL+C"})
    assert result.get("clipboard") == "copied line two"

    result = server_uia.perform_uia_action(FakeWindow(), FakeControl(), {"op": "key", "chord": "DOWN"})
    assert "clipboard" not in result, "plain navigation chords never pay clipboard reads"



def test_lazy_uia_serialization_caps_fat_list_children_and_reports_truncation(monkeypatch):
    from grounder.extract import uia as uia_module

    class Dll:
        TreeScope_Element = 1
        TreeScope_Subtree = 7
        AutomationElementMode_Full = 1

    for index, name in enumerate(uia_module.UIA_CACHE_PROPERTY_NAMES, 1):
        setattr(Dll, name, index)

    class Request:
        def __init__(self):
            self.TreeScope = None
            self.properties = []

        def AddProperty(self, property_id):
            self.properties.append(property_id)

    class Walker:
        @staticmethod
        def GetFirstChildElement(element):
            return element.children_list[0] if element.children_list else None

        @staticmethod
        def GetNextSiblingElement(element):
            nxt = getattr(element, "next_sibling", None)
            return nxt

    class Iuia:
        ControlViewWalker = Walker

        @staticmethod
        def CreateCacheRequest():
            return Request()

    class IUia:
        UIA_dll = Dll
        iuia = Iuia
        known_control_type_ids = {50000: "window", 50007: "list", 50004: "button", 50017: "listitem"}

    class Defs:
        @staticmethod
        def IUIA():
            return IUia

    monkeypatch.setattr(uia_module, "_uia_live_defs", lambda: Defs)

    class Element:
        def __init__(self, control_type, name, hwnd=0):
            self.control_type = control_type
            self.name = name
            self.hwnd = hwnd
            self.children_list = []
            self.next_sibling = None

        def link_children(self, children):
            self.children_list = list(children)
            for first, second in zip(children, children[1:]):
                first.next_sibling = second
            return self

        def BuildUpdatedCache(self, request):
            return self

        def GetCachedPropertyValue(self, property_id):
            if property_id == Dll.UIA_ControlTypePropertyId:
                return self.control_type
            if property_id == Dll.UIA_NamePropertyId:
                return self.name
            if property_id == Dll.UIA_NativeWindowHandlePropertyId:
                return self.hwnd
            if property_id == Dll.UIA_BoundingRectanglePropertyId:
                return (0, 0, 40, 20)
            if property_id == Dll.UIA_IsEnabledPropertyId:
                return True
            if property_id == Dll.UIA_RuntimeIdPropertyId:
                return (7, 8)
            return None

    fat_items = [Element(50017, f"row {index}") for index in range(12)]
    fat_list = Element(50007, "results", hwnd=777).link_children(fat_items)
    button = Element(50004, "OK")
    root = Element(50000, "root").link_children([fat_list, button])

    node, by_path, meta = uia_module.serialize_uia_element_lazy(
        root, fat_list_hwnds=frozenset({777}), fat_list_child_cap=5
    )
    assert node["control_type"] == "window"
    list_node = node["children"][0]
    assert len(list_node["children"]) == 5
    assert meta["capped_lists"] == 1
    assert meta["truncated"] >= 1
    assert not meta["deadline_exceeded"]
    # the sibling after the fat list is still extracted normally
    assert node["children"][1]["name"] == "OK"
    assert by_path["0"] is root


def test_lazy_uia_serialization_node_budget_stops_expansion(monkeypatch):
    from grounder.extract import uia as uia_module

    class Dll:
        TreeScope_Element = 1
        AutomationElementMode_Full = 1

    for index, name in enumerate(uia_module.UIA_CACHE_PROPERTY_NAMES, 1):
        setattr(Dll, name, index)

    class Request:
        def AddProperty(self, property_id):
            pass

    class Walker:
        @staticmethod
        def GetFirstChildElement(element):
            return element.children_list[0] if element.children_list else None

        @staticmethod
        def GetNextSiblingElement(element):
            return getattr(element, "next_sibling", None)

    class Iuia:
        ControlViewWalker = Walker

        @staticmethod
        def CreateCacheRequest():
            return Request()

    class IUia:
        UIA_dll = Dll
        iuia = Iuia
        known_control_type_ids = {50000: "window", 50004: "button"}

    class Defs:
        @staticmethod
        def IUIA():
            return IUia

    monkeypatch.setattr(uia_module, "_uia_live_defs", lambda: Defs)

    class Element:
        def __init__(self, name):
            self.name = name
            self.children_list = []
            self.next_sibling = None

        def BuildUpdatedCache(self, request):
            return self

        def GetCachedPropertyValue(self, property_id):
            if property_id == Dll.UIA_ControlTypePropertyId:
                return 50004
            if property_id == Dll.UIA_NamePropertyId:
                return self.name
            if property_id == Dll.UIA_BoundingRectanglePropertyId:
                return (0, 0, 40, 20)
            if property_id == Dll.UIA_IsEnabledPropertyId:
                return True
            return None

    children = [Element(f"c{index}") for index in range(20)]
    for first, second in zip(children, children[1:]):
        first.next_sibling = second
    root = Element("root")
    root.children_list = children

    node, _by_path, meta = uia_module.serialize_uia_element_lazy(root, node_budget=6)
    assert meta["nodes"] <= 7
    assert meta["truncated"] >= 1
    assert len(node["children"]) < 20


def test_uia_refless_type_never_selects_all_on_non_edit_focus(monkeypatch):
    """CTRL+A inside a grid or on a canvas selects all cells/objects — the measured wipe of
    LibreOffice sheets and reset of the active cell to A1. Even with explicit replace:true a
    non-editor focus target must never see select-all, and delivery must avoid clipboard paste."""
    monkeypatch.setattr("grounder_tool.server.uia.foreground_window_handle", lambda: 1)
    monkeypatch.setattr("grounder_tool.server.uia.activate_uia_window", lambda window: True)
    monkeypatch.setattr("grounder_tool.server.uia._focused_control_type_name", lambda: "pane")
    from grounder_tool.server.uia import perform_uia_action

    log = []
    perform_uia_action(FakeWindow(log), None, {"op": "type", "text": "42", "replace": True})
    keys = [entry[1] for entry in log if entry[0] == "window type_keys"]
    assert "^a" not in keys, keys
    assert "^v" not in keys, keys


def test_uia_refless_type_selects_all_only_on_explicit_edit_focus(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.uia.foreground_window_handle", lambda: 1)
    monkeypatch.setattr("grounder_tool.server.uia.activate_uia_window", lambda window: True)
    monkeypatch.setattr("grounder_tool.server.uia._focused_control_type_name", lambda: "edit")
    monkeypatch.setattr("grounder_tool.server.uia._write_clipboard_text", lambda text: False)
    from grounder_tool.server.uia import perform_uia_action

    log = []
    perform_uia_action(FakeWindow(log), None, {"op": "type", "text": "42", "replace": True})
    keys = [entry[1] for entry in log if entry[0] == "window type_keys"]
    assert "^a" in keys, keys

    log = []
    perform_uia_action(FakeWindow(log), None, {"op": "type", "text": "42"})
    keys = [entry[1] for entry in log if entry[0] == "window type_keys"]
    assert "^a" not in keys, keys


def test_uia_dead_corewindow_pin_is_evicted(monkeypatch):
    """UWP frame->core pins were never evicted: after the app closed, bare snapshots resolved to a
    dead surface (measured calc cold-start failure). A dead chain end must drop the pin."""
    import grounder_tool.server.uia as server_uia

    adapter = object.__new__(server_uia.UIAutomationAdapter)
    adapter._surface_replacements = {"uia-101": "uia-202"}
    monkeypatch.setattr(server_uia.UIAutomationAdapter, "_surface_handle_alive", staticmethod(lambda surface: surface != "uia-202"))
    assert adapter.replacement_for("uia-101") is None
    assert "uia-101" not in adapter._surface_replacements


def test_uia_rebind_chain_survives_through_dead_intermediate(monkeypatch):
    """A dead intermediate that itself remaps onward keeps the chain: frame -> dead core -> live
    rebind must resolve to the live end, not drop the pin entirely."""
    import grounder_tool.server.uia as server_uia

    adapter = object.__new__(server_uia.UIAutomationAdapter)
    adapter._surface_replacements = {"uia-101": "uia-202", "uia-202": "uia-303"}
    monkeypatch.setattr(server_uia.UIAutomationAdapter, "_surface_handle_alive", staticmethod(lambda surface: surface != "uia-202"))
    assert adapter.replacement_for("uia-101") == "uia-303"


def test_uia_live_corewindow_pin_is_kept(monkeypatch):
    import grounder_tool.server.uia as server_uia

    adapter = object.__new__(server_uia.UIAutomationAdapter)
    adapter._surface_replacements = {"uia-101": "uia-202"}
    monkeypatch.setattr(server_uia.UIAutomationAdapter, "_surface_handle_alive", staticmethod(lambda surface: True))
    assert adapter.replacement_for("uia-101") == "uia-202"


def test_uia_multiline_type_without_explicit_replace_is_refused():
    """A ref'd multi-line type with replace omitted once wiped whole documents silently; it must
    fail loudly instead so the agent says which it means."""
    import grounder_tool.server.uia as server_uia
    from grounder_tool.server.adapter import AdapterError

    log = []
    try:
        server_uia.perform_uia_action(FakeWindow(log), object(), {"op": "type", "text": "line one\nline two"})
    except AdapterError as exc:
        assert exc.code == "invalid_argument"
        assert "replace" in exc.detail
    else:
        raise AssertionError("multi-line type without explicit replace must be refused")


def test_uia_multiline_type_uses_keys(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.uia.foreground_window_handle", lambda: 1)
    monkeypatch.setattr("grounder_tool.server.uia.activate_uia_window", lambda window: True)
    import grounder_tool.server.uia as server_uia

    log = []
    server_uia.perform_uia_action(FakeWindow(log), FakeEditControl(log), {"op": "type", "text": "line one\nline two", "replace": False})
    assert ("type_keys", "line one{ENTER}line two", 0.02, True, True) in log




class _EditInfo:
    control_type = "Edit"


class FakeEditControl(FakeControl):
    element_info = _EditInfo()

def test_uia_singleline_type_keeps_legacy_replace_default(monkeypatch):
    """Single-line form filling is unchanged: ref'd type defaults to replace with select-all."""
    monkeypatch.setattr("grounder_tool.server.uia.foreground_window_handle", lambda: 1)
    monkeypatch.setattr("grounder_tool.server.uia.activate_uia_window", lambda window: True)
    monkeypatch.setattr("grounder_tool.server.uia._write_clipboard_text", lambda text: False)
    import grounder_tool.server.uia as server_uia

    log = []
    server_uia.perform_uia_action(FakeWindow(log), FakeEditControl(log), {"op": "type", "text": "abc"})
    keys = [entry[1] for entry in log if entry[0] == "type_keys"]
    assert "^a" in keys, keys


def test_uia_multiline_type_with_explicit_replace_passes(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.uia.foreground_window_handle", lambda: 1)
    monkeypatch.setattr("grounder_tool.server.uia.activate_uia_window", lambda window: True)
    monkeypatch.setattr("grounder_tool.server.uia._write_clipboard_text", lambda text: False)
    import grounder_tool.server.uia as server_uia

    log = []
    server_uia.perform_uia_action(FakeWindow(log), FakeEditControl(log), {"op": "type", "text": "one\ntwo", "replace": True})
    keys = [entry[1] for entry in log if entry[0] == "type_keys"]
    assert "^a" in keys, keys


class FakeComboItem:
    def __init__(self, label, *, selected=False, select_noop=False):
        self._label = label
        self.iface_selection_item = type(
            "Selection", (), {"CurrentIsSelected": selected, "Select": lambda _self: None if select_noop else setattr(_self, "CurrentIsSelected", True)},
        )()

    def window_text(self):
        return self._label

    @property
    def element_info(self):
        class Info:
            control_type = "ListItem"
            name = ""
            element = type("E", (), {"CurrentNativeWindowHandle": 0})()
        info = Info()
        info.name = self._label
        return info


class FakeQtCombo:
    """Qt5-style combobox: value readable, items enumerable in the collapsed tree,
    SelectionItem a no-op, arrows cycle the value — the measured VLC anatomy."""

    def __init__(self, log, labels, index=0):
        self.log = log
        self.labels = list(labels)
        self.index = index
        self.iface_value = FakeValue(log, self.labels[self.index])
        self.iface_expand_collapse = FakeExpandCollapse(log)
        self.iface_selection_item = FakeSelectionItem(log)

    @property
    def element_info(self):
        combo = self

        class Info:
            control_type = "ComboBox"
            class_name = "Qt5QWindowIcon"
            name = "Continue playback? Down"
            element = type("E", (), {"CurrentNativeWindowHandle": 0, "CurrentProcessId": 99})()
        return Info()

    def set_focus(self):
        self.log.append("combo focus")

    def window_text(self):
        return "Continue playback? Down"

    def descendants(self, control_type=None):
        if control_type == "ListItem":
            return [FakeComboItem(label) for label in self.labels]
        return []

    def type_keys(self, keys, pause=None, with_spaces=False, with_tabs=False, set_foreground=True):
        self.log.append(("combo keys", keys))
        if "{DOWN}" in keys:
            self.index = min(self.index + 1, len(self.labels) - 1)
        elif "{UP}" in keys:
            self.index = max(self.index - 1, 0)
        self.iface_value.CurrentValue = self.labels[self.index]


def test_combo_keyboard_focus_requires_target_identity_or_edit_child(monkeypatch):
    import grounder_tool.server.uia as server_uia

    class TargetCombo:
        element_info = type("Info", (), {
            "name": "Continue playback? Down",
            "element": type("Raw", (), {
                "CurrentNativeWindowHandle": 70,
                "GetRuntimeId": lambda _self: [1, 2, 3],
            })(),
        })()

        def rectangle(self):
            return type("Rect", (), {"left": 10, "top": 20, "right": 110, "bottom": 50})()

        def top_level_parent(self):
            return type("Window", (), {"handle": 9})()

        def window_text(self):
            return "Continue playback? Down"

    combo = TargetCombo()
    monkeypatch.setattr("grounder_tool.server.uia_focus.focused_uia_readback", lambda: {
        "_runtime_id": (1, 2, 3), "role": "combobox", "name": "Continue playback? Down",
        "_handle": 70, "_top_handle": 9,
    })
    assert server_uia._combo_has_keyboard_focus(combo)
    monkeypatch.setattr("grounder_tool.server.uia_focus.focused_uia_readback", lambda: {
        "_runtime_id": (9, 8, 7), "role": "edit", "name": "Continue playback",
        "_top_handle": 9, "_rect": [20, 24, 80, 46],
    })
    assert server_uia._combo_has_keyboard_focus(combo)
    monkeypatch.setattr("grounder_tool.server.uia_focus.focused_uia_readback", lambda: {
        "_runtime_id": (9, 8, 7), "role": "radiobutton", "name": "Simple", "_top_handle": 9,
    })
    assert not server_uia._combo_has_keyboard_focus(combo)

    # An open popup takes focus into its own top-level list window. It counts only when it is the
    # popup that lists the wanted option; another combo's popup (a language list) must not.
    popup_item = type("Item", (), {"top_level_parent": lambda _self: type("Popup", (), {"handle": 41})()})()
    monkeypatch.setattr(
        server_uia, "_owned_option_popup_item",
        lambda _control, wanted, windows=None: popup_item if wanted == "Never" else None,
    )
    monkeypatch.setattr("grounder_tool.server.uia_focus.focused_uia_readback", lambda: {
        "_runtime_id": (5, 5, 5), "role": "listitem", "name": "Ask", "_top_handle": 41,
    })
    assert server_uia._combo_has_keyboard_focus(combo, "Never")
    assert not server_uia._combo_has_keyboard_focus(combo, "Deutsch")
    assert not server_uia._combo_has_keyboard_focus(combo)
    monkeypatch.setattr("grounder_tool.server.uia_focus.focused_uia_readback", lambda: {
        "_runtime_id": (6, 6, 6), "role": "listitem", "name": "Auto", "_top_handle": 77,
    })
    assert not server_uia._combo_has_keyboard_focus(combo, "Never")


def test_combo_focus_mismatch_uses_pointer_popup_and_sends_no_keys(monkeypatch):
    import grounder_tool.server.uia as server_uia

    monkeypatch.setattr(server_uia, "foreground_window_handle", lambda: 1)
    monkeypatch.setattr(server_uia, "activate_uia_window", lambda _window: True)
    monkeypatch.setattr(server_uia, "_combo_has_keyboard_focus", lambda _control, _wanted=None: False)
    log = []

    class PointerCombo(FakeQtCombo):
        def rectangle(self):
            return type("Rect", (), {"left": 10, "top": 20, "right": 110, "bottom": 40})()

    combo = PointerCombo(log, ["Ask", "Always"], index=0)
    del combo.iface_expand_collapse  # Some Qt providers raise AttributeError for this pattern.
    clicks = []

    class PopupItem:
        def rectangle(self):
            return type("Rect", (), {"left": 0, "top": 26, "right": 640, "bottom": 39})()

    popup_item = PopupItem()
    popup = {"hwnd": 9, "class": "Qt5QWindowPopupDropShadowSaveBits", "rect": [10, 41, 110, 82], "items": []}
    monkeypatch.setattr(server_uia, "_owned_option_popup_details", lambda _control, _wanted: ([popup], popup_item))

    def click(point, **_kwargs):
        clicks.append(point)
        if point == (60, 73):
            combo.iface_value.CurrentValue = "Always"

    monkeypatch.setattr(server_uia, "_mouse_click_at_point", click)
    monkeypatch.setattr(server_uia, "_send_key_sequence", lambda target, key, **_kwargs: (
        setattr(target.iface_value, "CurrentValue", "Always") if key == "{DOWN}" else None
    ))
    monkeypatch.setattr(server_uia, "_combo_has_keyboard_focus", lambda _control, _wanted=None: False)
    monkeypatch.setattr(server_uia, "_uia_foreground_info", lambda: {"hwnd": 1, "title": "Simple Preferences", "class": "Qt"})
    result = server_uia.perform_uia_action(FakeWindow(log), combo, {"op": "select_option", "ref": "combo-r", "values": ["Always"]})
    assert result["verified"] is True
    assert result["value"] == "Always"
    assert clicks == [(60, 30), (60, 73)]
    assert not any(isinstance(item, tuple) and item[0] == "combo keys" for item in log)


@pytest.mark.parametrize("focus_after_click", [True, False])
def test_qt_click_popup_rechecks_focus_and_uses_combo_options_not_popup_items(monkeypatch, focus_after_click):
    """Qt popup has no UIA children; its context-scoped options stay under the main window."""
    import sys
    import types
    import grounder_tool.server.uia as server_uia

    monkeypatch.setattr(server_uia, "foreground_window_handle", lambda: 1)
    monkeypatch.setattr(server_uia, "activate_uia_window", lambda _window: True)
    focused = {"value": False}
    log = []

    class Context:
        def __init__(self, name, parent=None):
            self.name = name
            self._parent = parent

        def parent(self):
            return self._parent

        def window_text(self):
            return self.name

        @property
        def element_info(self):
            return types.SimpleNamespace(name=self.name)

    class Item(Context):
        def __init__(self, label, parent, top):
            super().__init__(label, parent)
            self.top = top

        def rectangle(self):
            y = {"Never": 0, "Ask": 13, "Always": 26}.get(self.name, 0)
            return types.SimpleNamespace(left=0, top=y, right=640, bottom=y + 13)

        def top_level_parent(self):
            return self.top

    main = types.SimpleNamespace(handle=1)
    target_context = Context("Continue playback?", main)
    other_context = Context("Language", main)
    target_options = [Item(name, target_context, main) for name in ("Never", "Ask", "Always")]
    language_options = [Item("Always", other_context, main)]

    class MainWindow:
        def process_id(self):
            return 99

        def class_name(self):
            return "VLCMain"

        def descendants(self, control_type=None):
            return language_options + target_options if control_type == "ListItem" else []

    main_window = MainWindow()
    fake_pywinauto = types.ModuleType("pywinauto")
    fake_pywinauto.Desktop = lambda backend: types.SimpleNamespace(windows=lambda: [main_window])
    monkeypatch.setitem(sys.modules, "pywinauto", fake_pywinauto)

    class Combo(FakeQtCombo):
        def __init__(self):
            super().__init__(log, ["Never", "Ask", "Always"], index=1)

        @property
        def element_info(self):
            return types.SimpleNamespace(
                control_type="ComboBox", class_name="Qt5QWindowIcon", name="Continue playback? Down",
                element=types.SimpleNamespace(CurrentNativeWindowHandle=0, CurrentProcessId=99),
            )

        def descendants(self, control_type=None):
            return []  # options are exposed only under the main window

        def rectangle(self):
            return types.SimpleNamespace(left=507, top=562, right=976, bottom=582)

    combo = Combo()
    popup = {"hwnd": 40, "class": "Qt5QWindowPopupDropShadowSaveBits", "rect": [507, 581, 976, 622], "items": []}
    monkeypatch.setattr(server_uia, "_owned_option_popup_details", lambda _control, _wanted: ([popup], None))
    monkeypatch.setattr(server_uia, "_owned_option_popup_item", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(server_uia, "_uia_foreground_info", lambda: {"hwnd": 1, "title": "Simple Preferences"})

    def has_focus(_control, _wanted=None):
        return focused["value"]

    monkeypatch.setattr(server_uia, "_combo_has_keyboard_focus", has_focus)
    clicks = []

    def click(point, **_kwargs):
        clicks.append(point)
        focused["value"] = focus_after_click
        if point == (741, 613):
            combo.iface_value.CurrentValue = "Always"

    monkeypatch.setattr(server_uia, "_mouse_click_at_point", click)

    def send_key(target, key, **_kwargs):
        log.append(("key", key))
        if key == "{DOWN}":
            target.iface_value.CurrentValue = "Always"

    monkeypatch.setattr(server_uia, "_send_key_sequence", send_key)
    result = server_uia.perform_uia_action(FakeWindow(log), combo, {"op": "select_option", "values": ["Always"], "_include_uia_diagnostics": True})
    assert result["verified"] is True
    assert result["value"] == "Always"
    keys = [entry[1] for entry in log if isinstance(entry, tuple) and entry[0] == "key"]
    assert [label.casefold() for label in result["diagnostics"]["pointer"]["context_option_labels"]] == ["never", "ask", "always"]
    if focus_after_click:
        assert clicks == [(741, 572)]
        assert keys == ["{DOWN}", "{ENTER}"]
        assert result["diagnostics"]["pointer"]["selection_path"] == "focused_combo_popup_keys"
    else:
        assert clicks == [(741, 572), (741, 613)]
        assert keys == []


def test_qt_popup_relative_option_click_maps_only_target_context(monkeypatch):
    from grounder_tool.server.uia import _popup_adjacent_to_combo, _popup_option_click_point

    popup = {"class": "Qt5QWindowPopupDropShadowSaveBits", "rect": [507, 581, 976, 622]}
    assert _popup_adjacent_to_combo([popup], [507, 562, 976, 582]) == popup
    assert _popup_option_click_point([0, 26, 640, 39], popup["rect"]) == (741, 613)
    assert _popup_adjacent_to_combo([popup], [100, 100, 200, 120]) is None


def test_uia_select_option_full_detail_contains_internal_keyboard_and_pointer_diagnostics(monkeypatch):
    import grounder_tool.server.uia as server_uia

    monkeypatch.setattr(server_uia, "foreground_window_handle", lambda: 1)
    monkeypatch.setattr(server_uia, "activate_uia_window", lambda _window: True)
    monkeypatch.setattr(server_uia, "_combo_has_keyboard_focus", lambda _control, _wanted=None: False)
    monkeypatch.setattr(server_uia, "_uia_foreground_info", lambda: {"hwnd": 1, "title": "Simple Preferences", "class": "Qt"})
    combo = FakeQtCombo([], ["Ask", "Always"], index=0)
    combo.rectangle = lambda: type("Rect", (), {"left": 400, "top": 500, "right": 600, "bottom": 540})()
    del combo.iface_expand_collapse
    item = type("Item", (), {"rectangle": lambda _self: type("Rect", (), {"left": 500, "top": 550, "right": 620, "bottom": 575})()})()
    monkeypatch.setattr(server_uia, "_owned_option_popup_details", lambda _control, _wanted: ([{
        "hwnd": 10, "class": "Qt5QWindowPopupDropShadowSaveBits", "rect": [400, 541, 600, 580],
        "items": [{"label": "Always", "rect": [500, 550, 620, 575]}],
    }], item))
    clicks = []

    def click(point, **_kwargs):
        clicks.append(point)
        if point == (560, 562):
            combo.iface_value.CurrentValue = "Always"

    monkeypatch.setattr(server_uia, "_mouse_click_at_point", click)
    result = server_uia.perform_uia_action(FakeWindow([]), combo, {
        "op": "select_option", "ref": "combo-r", "values": ["Always"], "_include_uia_diagnostics": True,
    })
    assert result["verified"] is True
    diagnostics = result["diagnostics"]
    assert diagnostics["keyboard"] == ["focus-mismatch"]
    assert diagnostics["pointer"]["combo_rect"] == [400, 500, 600, 540]
    assert diagnostics["pointer"]["combo_click_point"] == [500, 520]
    assert diagnostics["pointer"]["foreground_before_combo_click"]["title"] == "Simple Preferences"
    assert diagnostics["pointer"]["popup_windows"][0]["hwnd"] == 10
    assert diagnostics["pointer"]["wanted_item_rect"] == [500, 550, 620, 575]
    assert diagnostics["pointer"]["wanted_item_click_point"] == [560, 562]
    assert diagnostics["pointer"]["readback"] == "Always"
    assert clicks == [(500, 520), (560, 562)]


def test_uia_qt_combobox_keyboard_first_is_retained_and_verified(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.uia.foreground_window_handle", lambda: 1)
    monkeypatch.setattr("grounder_tool.server.uia.activate_uia_window", lambda window: True)
    monkeypatch.setattr("grounder_tool.server.uia._combo_has_keyboard_focus", lambda _control, _wanted=None: True)
    from grounder_tool.server.uia import perform_uia_action

    log = []
    window = FakeWindow(log)
    combo = FakeQtCombo(log, ["Never", "Ask", "Always"], index=1)
    result = perform_uia_action(window, combo, {"op": "select_option", "values": ["Always"]})
    assert result["method"] == "combobox keyboard-first select"
    assert result["value"] == "Always"
    assert combo.index == 2
    assert ("combo keys", "{DOWN}") in log
    # SelectionItem.Select — the silent no-op on Qt5 — must never be the commit path.
    assert "SelectionItem.Select" not in log


def test_uia_qt_combobox_keyboard_first_walks_up_and_verifies(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.uia.foreground_window_handle", lambda: 1)
    monkeypatch.setattr("grounder_tool.server.uia.activate_uia_window", lambda window: True)
    monkeypatch.setattr("grounder_tool.server.uia._combo_has_keyboard_focus", lambda _control, _wanted=None: True)
    from grounder_tool.server.uia import perform_uia_action

    log = []
    window = FakeWindow(log)
    combo = FakeQtCombo(log, ["Never", "Ask", "Always"], index=2)
    result = perform_uia_action(window, combo, {"op": "select_option", "values": ["Never"]})
    assert result["method"] == "combobox keyboard-first select"
    assert combo.index == 0
    assert ("combo keys", "{UP}") in log


def test_uia_qt_keyboard_first_detects_popup_and_commits_with_enter(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.uia.foreground_window_handle", lambda: 1)
    monkeypatch.setattr("grounder_tool.server.uia.activate_uia_window", lambda window: True)
    monkeypatch.setattr("grounder_tool.server.uia._combo_has_keyboard_focus", lambda _control, _wanted=None: True)
    monkeypatch.setattr("grounder_tool.server.uia._owned_option_popup", lambda _control, _wanted: True)
    from grounder_tool.server.uia import perform_uia_action

    class PopupState:
        CurrentExpandCollapseState = 0

    class PopupCombo(FakeQtCombo):
        def __init__(self, log):
            super().__init__(log, ["Ask", "Always"], index=0)
            self.iface_expand_collapse = PopupState()

        def type_keys(self, keys, pause=None, with_spaces=False, with_tabs=False, set_foreground=True):
            self.log.append(("combo keys", keys))
            if keys == "{ENTER}" and self.index == 1:
                self.iface_value.CurrentValue = "Always"
            elif keys == "{DOWN}":
                self.index = 1
                # The popup highlight changed, but the combo's value remains Ask until ENTER.

    log = []
    combo = PopupCombo(log)
    outcome = perform_uia_action(FakeWindow(log), combo, {"op": "select_option", "values": ["Always"]})
    assert outcome["method"] == "combobox keyboard-first select"
    assert outcome["value"] == "Always"
    assert outcome["verified"] is True
    assert ("combo keys", "{ENTER}") in log


def test_owned_qt_option_popup_uses_imported_desktop_and_popup_shape(monkeypatch):
    import sys
    from types import SimpleNamespace
    from grounder_tool.server.uia import _owned_option_popup

    def window(hwnd, pid, labels, *, title="", visible=True, rect=(0, 0, 320, 420)):
        return SimpleNamespace(
            handle=hwnd,
            is_visible=lambda: visible,
            window_text=lambda: title,
            rectangle=lambda: SimpleNamespace(left=rect[0], top=rect[1], right=rect[2], bottom=rect[3]),
            get_style=lambda: 0,
            get_exstyle=lambda: 0,
            element_info=SimpleNamespace(element=SimpleNamespace(CurrentProcessId=pid)),
            descendants=lambda control_type: [
                SimpleNamespace(window_text=lambda label=label: label, element_info=SimpleNamespace(name=label))
                for label in labels
            ] if control_type == "ListItem" else [],
        )

    combo = SimpleNamespace(element_info=SimpleNamespace(element=SimpleNamespace(CurrentProcessId=17)))
    popup = window(21, 17, ["Ask", "Always"])
    popup.descendants = lambda control_type: [
        SimpleNamespace(
            window_text=lambda label=label: label,
            element_info=SimpleNamespace(name=label),
            rectangle=lambda: SimpleNamespace(left=40, top=50, right=120, bottom=75),
        )
        for label in ["Ask", "Always"]
    ] if control_type == "ListItem" else []
    monkeypatch.setitem(sys.modules, "pywinauto", SimpleNamespace(Desktop=lambda backend: SimpleNamespace(windows=lambda: [popup])))
    assert _owned_option_popup(combo, "Always")
    assert not _owned_option_popup(combo, "Always", [window(22, 18, ["Always"])])
    assert not _owned_option_popup(combo, "Always", [])


def test_owned_qt_option_popup_rejects_titled_main_window_before_descendant_walk():
    from types import SimpleNamespace
    from grounder_tool.server.uia import _owned_option_popup

    calls = []
    main_window = SimpleNamespace(
        handle=21, is_visible=lambda: True, window_text=lambda: "VLC media player",
        rectangle=lambda: SimpleNamespace(left=0, top=0, right=900, bottom=700),
        get_style=lambda: 0, get_exstyle=lambda: 0,
        element_info=SimpleNamespace(element=SimpleNamespace(CurrentProcessId=17)),
        descendants=lambda **_kwargs: calls.append("walk") or [
            SimpleNamespace(window_text=lambda: "Always", element_info=SimpleNamespace(name="Always")),
        ],
    )
    combo = SimpleNamespace(element_info=SimpleNamespace(element=SimpleNamespace(CurrentProcessId=17)))
    assert not _owned_option_popup(combo, "Always", [main_window])
    assert calls == []


def test_owned_option_popup_ignores_hidden_zero_origin_zero_size_and_offscreen_items(monkeypatch):
    from types import SimpleNamespace
    from grounder_tool.server import uia

    monkeypatch.setattr(uia, "_virtual_screen_rect", lambda: (0, 0, 800, 600))

    def item(label, rect):
        return SimpleNamespace(
            window_text=lambda: label,
            element_info=SimpleNamespace(name=label),
            rectangle=lambda: SimpleNamespace(left=rect[0], top=rect[1], right=rect[2], bottom=rect[3]),
        )

    def popup(items):
        return SimpleNamespace(
            handle=21, is_visible=lambda: True, window_text=lambda: "",
            rectangle=lambda: SimpleNamespace(left=450, top=300, right=700, bottom=500),
            get_style=lambda: 0, get_exstyle=lambda: 0,
            element_info=SimpleNamespace(element=SimpleNamespace(CurrentProcessId=17)),
            descendants=lambda control_type: items if control_type == "ListItem" else [],
        )

    combo = SimpleNamespace(element_info=SimpleNamespace(element=SimpleNamespace(CurrentProcessId=17)))
    hidden = item("Always", (0, 0, 623, 13))
    zero_sized = item("Always", (50, 50, 50, 60))
    offscreen = item("Always", (900, 20, 980, 40))
    visible = item("Always", (510, 350, 610, 375))
    assert uia._owned_option_popup_item(combo, "Always", [popup([hidden, zero_sized, offscreen, visible])]) is visible
    assert not uia._owned_option_popup(combo, "Always", [popup([hidden, zero_sized, offscreen])])


def test_uia_qt_keyboard_first_ignores_foreign_process_popup(monkeypatch):
    from grounder_tool.server.uia import _popup_owned_by_process

    foreign_popup = 77
    combo_process = 123
    owners = {foreign_popup: 456}
    assert _popup_owned_by_process([foreign_popup], combo_process, owners.__getitem__) is False
    owners[foreign_popup] = combo_process
    assert _popup_owned_by_process([foreign_popup], combo_process, owners.__getitem__) is True


def test_uia_qt_combobox_fails_when_readback_does_not_match(monkeypatch):
    import pytest
    from grounder_tool.server.adapter import AdapterError
    from grounder_tool.server.uia import perform_uia_action

    monkeypatch.setattr("grounder_tool.server.uia.foreground_window_handle", lambda: 1)
    monkeypatch.setattr("grounder_tool.server.uia.activate_uia_window", lambda window: True)
    monkeypatch.setattr("grounder_tool.server.uia._combo_has_keyboard_focus", lambda _control, _wanted=None: True)

    class StuckCombo(FakeQtCombo):
        def type_keys(self, keys, *args, **kwargs):
            self.log.append(("combo keys", keys))

    combo = StuckCombo([], ["Never", "Ask", "Always"], index=1)
    with pytest.raises(AdapterError, match="readback is 'Ask'.*keyboard-first="):
        perform_uia_action(FakeWindow([]), combo, {"op": "select_option", "values": ["Never"]})


def test_uia_combobox_unreadable_value_is_never_reported_committed(monkeypatch):
    from grounder_tool.server.uia import perform_uia_action

    monkeypatch.setattr("grounder_tool.server.uia.foreground_window_handle", lambda: 1)
    monkeypatch.setattr("grounder_tool.server.uia.activate_uia_window", lambda window: True)
    monkeypatch.setattr("grounder_tool.server.uia._combo_has_keyboard_focus", lambda _control, _wanted=None: True)

    class BlankValue:
        CurrentValue = ""

    class UnreadableCombo(FakeQtCombo):
        def __init__(self, selected):
            super().__init__([], ["Always"], 0)
            self.iface_value = BlankValue()
            self.item = FakeComboItem("Always", selected=selected, select_noop=True)

        def descendants(self, control_type=None):
            return [self.item] if control_type == "ListItem" else []

        def type_keys(self, keys, **kwargs):
            self.log.append(("combo keys", keys))

    selected = UnreadableCombo(selected=True)
    ok = perform_uia_action(FakeWindow([]), selected, {"op": "select_option", "ref": "combo-r", "values": ["Always"]})
    assert ok["verified"] is False
    assert "unreadable" in ok["verification"]
    assert ok["next_call"]["arguments"]["action"]["op"] == "read_text"

    unconfirmed = UnreadableCombo(selected=False)
    outcome = perform_uia_action(FakeWindow([]), unconfirmed, {"op": "select_option", "ref": "combo-r", "values": ["Always"]})
    assert outcome["verified"] is False
    assert outcome["next_call"] == {
        "tool": "act", "arguments": {"action": {"op": "read_text", "ref": "combo-r"}},
    }


def test_uia_combo_expand_failure_uses_alt_down(monkeypatch):
    from grounder_tool.server.uia import perform_uia_action
    monkeypatch.setattr("grounder_tool.server.uia._combo_has_keyboard_focus", lambda _control, _wanted=None: True)

    class BrokenExpand:
        def Expand(self):
            raise RuntimeError("provider does not implement Expand")

    class Win32Combo(FakeQtCombo):
        def __init__(self, log):
            super().__init__(log, ["Ask", "Always"], index=0)
            self.iface_expand_collapse = BrokenExpand()

        @property
        def element_info(self):
            class Info:
                control_type = "ComboBox"
                class_name = "Win32ComboBox"
                name = "Continue playback"
                element = type("E", (), {"CurrentNativeWindowHandle": 0, "CurrentProcessId": 99})()
            return Info()

    log = []
    combo = Win32Combo(log)
    result = perform_uia_action(FakeWindow(log), combo, {"op": "select_option", "values": ["Always"]})
    assert result["verified"] is True
    assert ("combo keys", "%{DOWN}") in log


def test_uia_qt_combobox_already_set_short_circuits(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.uia.foreground_window_handle", lambda: 1)
    monkeypatch.setattr("grounder_tool.server.uia.activate_uia_window", lambda window: True)
    from grounder_tool.server.uia import perform_uia_action

    log = []
    window = FakeWindow(log)
    combo = FakeQtCombo(log, ["Never", "Ask", "Always"], index=1)
    result = perform_uia_action(window, combo, {"op": "select_option", "values": ["Ask"]})
    assert result["method"] == "already-set"
    assert not [entry for entry in log if isinstance(entry, tuple) and entry[0] == "combo keys"]


def test_uia_grid_cell_type_uses_one_based_grid_pattern_and_readback(monkeypatch):
    from grounder_tool.server import uia

    class Cell(FakeControl):
        pass

    cell = Cell([])
    class Grid:
        def __init__(self):
            self.iface_grid = type("GridPattern", (), {"GetItem": lambda _self, row, column: (row, column)})()

    grid = Grid()
    calls = []
    monkeypatch.setattr(uia, "_uia_wrapper_for_element", lambda raw: calls.append(raw) or cell)
    result = uia.perform_uia_action(FakeWindow([]), grid, {
        "op": "type", "ref": "grid-ref", "row": 2, "column": 3, "text": "42",
    })
    assert calls == [(1, 2)]
    assert cell.iface_value.CurrentValue == "42"
    assert result["verified"] is True
    assert result["readback"] == {"value": "42"}


@pytest.mark.parametrize(
    ("entered", "displayed"),
    [("=A1*2", "18"), ("1000", "1,000"), ("3.0", "3")],
)
def test_uia_grid_cell_changed_with_formatted_or_computed_readback_is_not_retried(monkeypatch, entered, displayed):
    import pytest
    from grounder_tool.server import uia

    class FormulaValue(FakeValue):
        def __init__(self):
            super().__init__([], "0")

        def SetValue(self, value):
            self.CurrentValue = displayed

    cell = FakeControl([])
    cell.iface_value = FormulaValue()
    grid = type("Grid", (), {"iface_grid": type("GridPattern", (), {"GetItem": lambda _self, _row, _column: object()})()})()
    monkeypatch.setattr(uia, "_uia_wrapper_for_element", lambda raw: cell)
    result = uia.perform_uia_action(
        FakeWindow([]), grid, {"op": "type", "row": 1, "column": 1, "text": entered},
    )
    assert result["written"] is True
    assert result["verified"] is False
    assert result["readback"]["value"] == displayed


def test_uia_grid_cell_unchanged_value_is_a_write_failure(monkeypatch):
    import pytest
    from grounder_tool.server import uia
    from grounder_tool.server.adapter import AdapterError

    class UnchangedValue(FakeValue):
        def __init__(self):
            super().__init__([], "0")

        def SetValue(self, value):
            pass

    cell = FakeControl([])
    cell.iface_value = UnchangedValue()
    grid = type("Grid", (), {"iface_grid": type("GridPattern", (), {"GetItem": lambda _self, _row, _column: object()})()})()
    monkeypatch.setattr(uia, "_uia_wrapper_for_element", lambda raw: cell)
    with pytest.raises(AdapterError, match="did not change"):
        uia.perform_uia_action(FakeWindow([]), grid, {"op": "type", "row": 1, "column": 1, "text": "42"})


def test_uia_grid_cell_type_requires_positive_one_based_coordinates():
    import pytest
    from grounder_tool.server.adapter import AdapterError
    from grounder_tool.server.uia import _type_grid_cell

    with pytest.raises(AdapterError, match="positive 1-based"):
        _type_grid_cell(FakeWindow([]), object(), {"row": 0, "column": 1, "text": "x"})


def test_uia_replace_type_does_not_verify_only_a_matching_tail(monkeypatch):
    import grounder_tool.server.uia as server_uia

    class BrokenReplace(FakeEditControl):
        def type_keys(self, keys, *args, **kwargs):
            if keys != "^a":
                super().type_keys(keys, *args, **kwargs)

    monkeypatch.setattr(server_uia, "foreground_window_handle", lambda: 1)
    monkeypatch.setattr(server_uia, "activate_uia_window", lambda window: True)
    monkeypatch.setattr(server_uia, "_write_clipboard_text", lambda text: False)
    control = BrokenReplace([])
    control.iface_value.CurrentValue = "previous value"
    result = server_uia.perform_uia_action(
        FakeWindow([]), control, {"op": "type", "text": "value", "replace": True},
    )
    assert control.iface_value.CurrentValue == "previous valuevalue"
    assert result["verified"] is False


def test_uia_replace_readback_normalizes_crlf_and_trailing_newline(monkeypatch):
    import grounder_tool.server.uia as server_uia

    class CRLFEdit(FakeEditControl):
        def type_keys(self, keys, *args, **kwargs):
            super().type_keys(keys, *args, **kwargs)
            if keys != "^a":
                self.iface_value.CurrentValue = self.iface_value.CurrentValue.replace("\n", "\r\n")

    monkeypatch.setattr(server_uia, "foreground_window_handle", lambda: 1)
    monkeypatch.setattr(server_uia, "activate_uia_window", lambda window: True)
    monkeypatch.setattr(server_uia, "_write_clipboard_text", lambda text: False)
    control = CRLFEdit([])
    result = server_uia.perform_uia_action(
        FakeWindow([]), control,
        {"op": "type", "text": "line one\nline two\n", "replace": True},
    )
    assert control.iface_value.CurrentValue == "line one\r\nline two\r\n"
    assert result["verified"] is True


def test_uia_long_replace_uses_bounded_tail_readback(monkeypatch):
    import grounder_tool.server.uia as server_uia

    monkeypatch.setattr(server_uia, "foreground_window_handle", lambda: 1)
    monkeypatch.setattr(server_uia, "activate_uia_window", lambda window: True)
    monkeypatch.setattr(server_uia, "_write_clipboard_text", lambda text: False)
    text = "x" * 4100
    result = server_uia.perform_uia_action(
        FakeWindow([]), FakeEditControl([]), {"op": "type", "text": text, "replace": True},
    )
    assert result["verified"] is True


class RenameParent:
    def __init__(self, names):
        self.names = list(names)
        self.item = None
        self.element_info = type("Info", (), {"control_type": "List", "class_name": ""})()

    def children(self):
        return [self.item, *[RenameSibling(self, name) for name in self.names if name != self.item.label]]


class RenameSibling:
    def __init__(self, parent, label):
        self.parent_container = parent
        self.label = label
        self.element_info = type("Info", (), {"control_type": "ListItem", "name": label, "handle": 0})()

    def window_text(self):
        return self.label

    def parent(self):
        return self.parent_container


class RenameSelection:
    def __init__(self, owner):
        self.owner = owner
        self.CurrentIsSelected = False

    def Select(self):
        self.CurrentIsSelected = True


class RenameValue:
    def __init__(self, owner, value):
        self.owner = owner
        self.CurrentValue = value
        self.CurrentIsReadOnly = False


class RenameItem:
    def __init__(self, parent, label="New Value #1", control_type="ListItem"):
        self.parent_container = parent
        self.label = label
        self.element_info = type("Info", (), {"control_type": control_type, "name": label, "handle": 0})()
        self.iface_selection_item = RenameSelection(self)
        self.iface_value = RenameValue(self, label)
        parent.item = self

    def window_text(self):
        return self.label if self.element_info.control_type == "ListItem" else self.iface_value.CurrentValue

    def parent(self):
        return self.parent_container


class RenameWindow:
    def __init__(self, item, open_editor=True, commit=True):
        self.item = item
        self.open_editor = open_editor
        self.commit = commit
        self.display_rename_as = None
        self.focused = item
        self.editor = None


class RenameEditor:
    def __init__(self, value):
        self.element_info = type("Info", (), {"control_type": "Edit", "name": value, "handle": 0})()
        self.iface_value = RenameValue(self, value)

    def window_text(self):
        return self.iface_value.CurrentValue


def _install_rename_fakes(monkeypatch, window):
    import grounder_tool.server.uia as server_uia

    monkeypatch.setattr(server_uia, "activate_uia_window", lambda _window: True)
    monkeypatch.setattr(server_uia, "_focused_uia_control", lambda: window.focused)
    monkeypatch.setattr(server_uia, "_paste_text_preserving_clipboard", lambda editor, text: setattr(editor.iface_value, "CurrentValue", text) is None)

    def send(target, sequence, **_kwargs):
        if sequence == "{F2}" and window.open_editor:
            window.editor = RenameEditor(window.item.label)
            window.focused = window.editor
        elif sequence == "^a":
            target.iface_value.CurrentValue = ""
        elif sequence == "{ENTER}" and window.commit:
            window.item.label = window.display_rename_as or target.iface_value.CurrentValue
            window.item.element_info.name = window.item.label
            window.item.iface_value.CurrentValue = window.item.label
            window.focused = window.item
        else:
            target.iface_value.CurrentValue += sequence

    monkeypatch.setattr(server_uia, "_send_key_sequence", send)


def _rename_fixture(monkeypatch, *, open_editor=True, commit=True, already_editing=False, siblings=(), old_label="New Value #1", name="SampleRate", display_rename_as=None):
    from grounder.records import Element
    from grounder_tool.server.uia import perform_uia_action

    parent = RenameParent(siblings)
    item = RenameItem(parent, label=old_label, control_type="Edit" if already_editing else "ListItem")
    window = RenameWindow(item, open_editor=open_editor, commit=commit)
    window.display_rename_as = display_rename_as
    _install_rename_fakes(monkeypatch, window)
    element = Element(id=1, node_id="uia-hitem", role="textbox" if already_editing else "listitem", text=old_label)
    result = perform_uia_action(
        window, item, {"op": "rename", "ref": "u00:000", "name": name}, element,
    )
    return result, window


def test_uia_rename_selects_f2_types_and_verifies(monkeypatch):
    from grounder.records import Element
    from grounder_tool.server.actions import normalise_action
    from grounder_tool.server.control_ops import semantic_operations
    from grounder_tool.server.core import GrounderCore

    assert normalise_action({"op": "rename", "ref": "u00:000", "name": "SampleRate"}) == {
        "op": "rename", "ref": "u00:000", "name": "SampleRate",
    }
    assert "rename" not in semantic_operations(Element(id=2, role="treeitem", text="New Key #1"), kind="tree")
    result, window = _rename_fixture(monkeypatch)
    assert window.item.label == "SampleRate"
    assert result["verified"] is True
    assert result["renamed_ref"] == "u00:000"
    assert result["rename_readback"] == {"old": "New Value #1", "new": "SampleRate"}
    receipt = {}
    GrounderCore._add_outcome_receipts(receipt, result, {"op": "rename", "ref": "u00:000"}, "uia-hitem")
    assert receipt["renamed_ref"] == "u00:000"
    assert receipt["rename_readback"] == {"old": "New Value #1", "new": "SampleRate"}


def test_uia_rename_clicks_when_selection_pattern_is_a_silent_noop(monkeypatch):
    from grounder.records import Element
    from grounder_tool.server.uia import perform_uia_action

    parent = RenameParent(())
    item = RenameItem(parent)
    window = RenameWindow(item)
    item.iface_selection_item.Select = lambda: None
    clicked = []

    def click_input():
        clicked.append(True)
        item.iface_selection_item.CurrentIsSelected = True

    item.click_input = click_input
    _install_rename_fakes(monkeypatch, window)
    result = perform_uia_action(window, item, {"op": "rename", "name": "SampleRate"}, Element(id=1, role="listitem", text="New Value #1"))
    assert clicked == [True]
    assert result["verified"] is True


def test_uia_rename_moves_focus_out_of_another_pane_before_f2(monkeypatch):
    from grounder.records import Element
    from grounder_tool.server.uia import perform_uia_action

    parent = RenameParent(())
    item = RenameItem(parent)
    window = RenameWindow(item)
    other_pane = type("OtherPane", (), {"element_info": type("Info", (), {"control_type": "Tree", "name": "Registry tree", "handle": 0})()})()
    window.focused = other_pane
    item.set_focus = lambda: None
    focus_clicks = []

    def click_input():
        focus_clicks.append(True)
        window.focused = item

    item.click_input = click_input
    _install_rename_fakes(monkeypatch, window)
    import grounder_tool.server.uia as server_uia

    original_send = server_uia._send_key_sequence
    f2_focus = []

    def assert_focus_at_f2(target, sequence, **kwargs):
        if sequence == "{F2}":
            f2_focus.append(window.focused)
        return original_send(target, sequence, **kwargs)

    monkeypatch.setattr(server_uia, "_send_key_sequence", assert_focus_at_f2)
    result = perform_uia_action(window, item, {"op": "rename", "name": "SampleRate"}, Element(id=1, role="listitem", text=item.label))
    assert focus_clicks == [True]
    assert f2_focus == [item]
    assert result["verified"] is True


def test_uia_rename_accepts_r66_same_name_list_item_focus_wrapper(monkeypatch):
    from grounder.records import Element
    from grounder_tool.server.uia import perform_uia_action

    parent = RenameParent(())
    item = RenameItem(parent)
    window = RenameWindow(item)
    item.iface_selection_item.CurrentIsSelected = True

    # r66 reported role=option/name="New Value #1". The focused ListView wrapper can
    # have a different runtime identity while representing the same selected row.
    focused_cell = type("FocusedCell", (), {
        "element_info": type("Info", (), {"control_type": "ListItem", "name": "New Value #1", "class_name": ""})(),
        "window_text": lambda self: "New Value #1",
        "parent": lambda self: parent,
    })()
    window.focused = focused_cell
    _install_rename_fakes(monkeypatch, window)
    result = perform_uia_action(
        window, item, {"op": "rename", "ref": "u00:000", "name": "SampleRate"},
        Element(id=1, node_id="value-row", role="option", text="New Value #1"),
    )
    assert result["verified"] is True
    assert result["rename_readback"] == {"old": "New Value #1", "new": "SampleRate"}


def test_uia_rename_does_not_send_f2_when_focus_stays_in_wrong_pane(monkeypatch):
    from grounder.records import Element
    from grounder_tool.server.adapter import AdapterError
    from grounder_tool.server.uia import perform_uia_action

    parent = RenameParent(())
    item = RenameItem(parent)
    window = RenameWindow(item)
    wrong_pane = type("OtherPane", (), {
        "element_info": type("Info", (), {"control_type": "Tree", "name": "Registry tree", "class_name": ""})(),
        "window_text": lambda self: "Registry tree",
    })()
    window.focused = wrong_pane
    item.click_input = lambda: None
    _install_rename_fakes(monkeypatch, window)
    sent = []
    import grounder_tool.server.uia as server_uia
    send = server_uia._send_key_sequence

    def track(target, sequence, **kwargs):
        sent.append(sequence)
        return send(target, sequence, **kwargs)

    monkeypatch.setattr(server_uia, "_send_key_sequence", track)
    with pytest.raises(AdapterError, match="step 2: focus not on item"):
        perform_uia_action(
            window, item, {"op": "rename", "name": "SampleRate"},
            Element(id=1, role="listitem", text="New Value #1"),
        )
    assert "{F2}" not in sent


def test_uia_rename_skips_f2_when_item_is_already_in_edit_mode(monkeypatch):
    result, window = _rename_fixture(monkeypatch, already_editing=True)
    assert window.item.iface_value.CurrentValue == "SampleRate"
    assert result["verified"] is True


def test_uia_rename_reports_f2_without_editor(monkeypatch):
    from grounder_tool.server.adapter import AdapterError
    from grounder_tool.server.uia import perform_uia_action
    from grounder.records import Element

    parent = RenameParent(())
    item = RenameItem(parent)
    window = RenameWindow(item, open_editor=False)
    _install_rename_fakes(monkeypatch, window)
    with pytest.raises(AdapterError, match="step 3: F2 opened no editor") as err:
        perform_uia_action(window, item, {"op": "rename", "name": "SampleRate"}, Element(id=1, role="listitem", text=item.label))
    assert "dispatched=true" in err.value.detail


def test_uia_rename_rejects_sibling_name_conflict_before_dispatch(monkeypatch):
    from grounder.records import Element
    from grounder_tool.server.adapter import AdapterError
    from grounder_tool.server.uia import perform_uia_action

    parent = RenameParent(("SampleRate",))
    item = RenameItem(parent)
    with pytest.raises(AdapterError, match="sibling 'SampleRate' already exists") as err:
        perform_uia_action(RenameWindow(item), item, {"op": "rename", "name": "SampleRate"}, Element(id=1, role="listitem", text=item.label))
    assert err.value.code == "invalid_argument"
    assert err.value.pre_dispatch is True


def test_uia_rename_reports_readback_mismatch(monkeypatch):
    from grounder.records import Element
    from grounder_tool.server.adapter import AdapterError
    from grounder_tool.server.uia import perform_uia_action

    parent = RenameParent(())
    item = RenameItem(parent)
    window = RenameWindow(item, commit=False)
    _install_rename_fakes(monkeypatch, window)
    with pytest.raises(AdapterError, match="step 5: readback mismatch") as err:
        perform_uia_action(window, item, {"op": "rename", "name": "SampleRate"}, Element(id=1, role="listitem", text=item.label))
    assert "dispatched=true" in err.value.detail


def test_uia_rename_accepts_hidden_extension_stem_readback(monkeypatch):
    result, window = _rename_fixture(
        monkeypatch, old_label="a", name="b.txt", display_rename_as="b",
    )
    assert window.item.label == "b"
    assert result["verified"] is True
    assert result["rename_readback"] == {"old": "a", "new": "b"}
