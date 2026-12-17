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
