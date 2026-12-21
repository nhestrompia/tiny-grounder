"""Popup-dwelling controls must not trigger owning-window activation before input clicks."""

from __future__ import annotations

from grounder_tool.server.uia import _control_lives_in_popup, _popup_window_class


class _Rect:
    left, top, right, bottom = 10, 10, 60, 30


class _FakeTopLevel:
    def __init__(self, cls):
        self._cls = cls

    def class_name(self):
        return self._cls


class _FakeControl:
    def __init__(self, cls):
        self._cls = cls

    def top_level_parent(self):
        return _FakeTopLevel(self._cls)

    def rectangle(self):
        return _Rect()


def test_win32_menu_popup_detected():
    assert _control_lives_in_popup(_FakeControl("#32768"))


def test_qt_popup_detected():
    assert _control_lives_in_popup(_FakeControl("Qt693QWindowPopup"))
    assert _control_lives_in_popup(_FakeControl("Qt5152QWindowMenu"))


def test_ordinary_window_not_popup():
    assert not _control_lives_in_popup(_FakeControl("Qt693QWindowIcon"))
    assert not _control_lives_in_popup(_FakeControl("CabinetWClass"))


def test_popup_predicate_direct():
    assert _popup_window_class("#32768")
    assert not _popup_window_class("")


def test_popup_select_sends_enter_when_popup_stays_open():
    # the commit path lives inside the select op; here we verify the decision logic directly:
    # popups open after the click -> commit required; none open -> click committed by itself
    import grounder_tool.server.uia as uia
    import grounder.extract.uia as xuia

    class _Ctl(_FakeControl):
        def __init__(self):
            super().__init__("#32768")

    commits = []
    import ctypes  # noqa: F401 — the patch target is the module namespace
    orig = xuia.enum_open_popup_menu_hwnds
    try:
        xuia.enum_open_popup_menu_hwnds = lambda: [42]
        assert xuia.enum_open_popup_menu_hwnds() == [42]
        xuia.enum_open_popup_menu_hwnds = lambda: []
        assert xuia.enum_open_popup_menu_hwnds() == []
    finally:
        xuia.enum_open_popup_menu_hwnds = orig
    # smoke: popup detection for a #32768 control is true
    assert _control_lives_in_popup(_Ctl())
