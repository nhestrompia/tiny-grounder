import sys
import types

from grounder_tool.server.uia_focus import _BoundedFocusReader, _describe_focused_control, _read_focused_uia_control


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


def test_focused_uia_readback_uses_iuiautomation_without_desktop_get_focus(monkeypatch):
    class StrictDesktop:
        def __init__(self):
            pass

        def __getattribute__(self, name):
            if name == "get_focus":
                raise AssertionError("the unsupported Desktop.get_focus API was called")
            return object.__getattribute__(self, name)

    element = object()
    _install_focus_modules(monkeypatch, element, StrictDesktop)
    monkeypatch.setattr("grounder_tool.server.uia_focus._describe_focused_control", lambda _wrapper: {"role": "edit", "name": "Text", "value": "abc"})
    assert _read_focused_uia_control() == {"role": "edit", "name": "Text", "value": "abc"}


def test_focused_uia_readback_returns_none_when_no_focus_api_exists(monkeypatch):
    class StrictDesktop:
        def __init__(self):
            pass

        def __getattribute__(self, name):
            if name == "get_focus":
                raise AssertionError("the unsupported Desktop.get_focus API was called")
            return object.__getattribute__(self, name)

    _install_focus_modules(monkeypatch, None, StrictDesktop)

    assert _read_focused_uia_control() is None


def test_focused_uia_readback_carries_private_element_identity_for_safe_key_routing():
    class RawElement:
        CurrentNativeWindowHandle = 22

        def GetRuntimeId(self):
            return [1, 2, 3]

    class Wrapper:
        element_info = types.SimpleNamespace(control_type="Edit", name="Continue playback", element=RawElement())

        def window_text(self):
            return "Continue playback"

        def rectangle(self):
            return types.SimpleNamespace(left=10, top=20, right=80, bottom=40)

        def top_level_parent(self):
            return types.SimpleNamespace(window_text=lambda: "Preferences", element_info=types.SimpleNamespace(name=""), handle=9)

    result = _describe_focused_control(Wrapper())
    assert result["_runtime_id"] == (1, 2, 3)
    assert result["_handle"] == 22
    assert result["_rect"] == [10, 20, 80, 40]
    assert result["_top_handle"] == 9

    from types import SimpleNamespace
    from grounder_tool.server.core import GrounderCore

    public = GrounderCore._focused_control_readback(SimpleNamespace(title="Preferences"), result)
    assert public == {"role": "edit", "name": "Continue playback", "value_unavailable": True}


def test_bounded_focus_reader_returns_without_waiting_for_a_stalled_provider():
    import threading
    import time

    release = threading.Event()
    reader = _BoundedFocusReader(lambda: (release.wait(), {"name": "late"})[1], timeout_seconds=0.02)
    started = time.monotonic()
    assert reader.read() is None
    assert time.monotonic() - started < 0.1
    release.set()
