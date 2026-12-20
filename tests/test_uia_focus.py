import sys
import types

from grounder_tool.server.uia_focus import focused_uia_control


def _install_focus_modules(monkeypatch, element, desktop_type):
    package = types.ModuleType("pywinauto")
    package.__path__ = []
    package.Desktop = lambda backend: desktop_type()

    uia_defines = types.ModuleType("pywinauto.uia_defines")
    uia_defines.IUIA = lambda: types.SimpleNamespace(iuia=types.SimpleNamespace(GetFocusedElement=lambda: element))
    element_info = types.ModuleType("pywinauto.uia_element_info")
    element_info.UIAElementInfo = lambda value: ("info", value)
    wrappers = types.ModuleType("pywinauto.controls.uiawrapper")
    wrappers.UIAWrapper = lambda value: ("wrapper", value)
    controls = types.ModuleType("pywinauto.controls")
    controls.__path__ = []
    for name, module in (
        ("pywinauto", package),
        ("pywinauto.uia_defines", uia_defines),
        ("pywinauto.uia_element_info", element_info),
        ("pywinauto.controls", controls),
        ("pywinauto.controls.uiawrapper", wrappers),
    ):
        monkeypatch.setitem(sys.modules, name, module)


def test_focused_uia_control_wraps_iuiautomation_focused_element(monkeypatch):
    class StrictDesktop:
        def __init__(self):
            pass

        def __getattribute__(self, name):
            if name == "get_focus":
                raise AssertionError("the unsupported Desktop.get_focus API was called")
            return object.__getattribute__(self, name)

    element = object()
    _install_focus_modules(monkeypatch, element, StrictDesktop)

    assert focused_uia_control() == ("wrapper", ("info", element))


def test_focused_uia_control_returns_none_when_iuiautomation_has_no_focus_and_desktop_has_no_get_focus(monkeypatch):
    class StrictDesktop:
        def __init__(self):
            pass

        def __getattribute__(self, name):
            if name == "get_focus":
                raise AssertionError("the unsupported Desktop.get_focus API was called")
            return object.__getattribute__(self, name)

    _install_focus_modules(monkeypatch, None, StrictDesktop)

    assert focused_uia_control() is None
