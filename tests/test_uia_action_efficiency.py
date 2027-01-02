"""Offline action parity and call counts against the pinned Windows-trace implementation."""
from __future__ import annotations

from collections import Counter
from types import SimpleNamespace

import pytest

from grounder_tool.server import uia
from grounder_tool.server.adapter import AdapterError


def _exercise(monkeypatch, *, focused=True, foreground=7):
    counts = Counter()
    events = []
    state = {"focused": focused, "foreground": foreground}

    class Raw:
        @property
        def CurrentHasKeyboardFocus(self):
            counts["focus_state_read"] += 1
            return state["focused"]

    class Control:
        element_info = SimpleNamespace(control_type="Edit", element=Raw())
        iface_value = SimpleNamespace(CurrentIsReadOnly=False)

        def set_focus(self):
            counts["set_focus"] += 1
            state["focused"] = True

        def rectangle(self):
            counts["rectangle"] += 1
            return SimpleNamespace(left=10, top=20, right=80, bottom=40)

        def click_input(self, **kwargs):
            events.append(("click", kwargs))

    control = Control()
    window = SimpleNamespace(handle=7, class_name=lambda: "Window")

    def activate(_window):
        counts["activate"] += 1
        state["foreground"] = 7
        return True

    patches = {
        "_window_handle": lambda window: window.handle,
        "foreground_window_handle": lambda: state["foreground"],
        "activate_uia_window": activate,
        "window_from_point_ancestor": lambda point: 7,
        "_control_lives_in_popup": lambda control: False,
        "_point_in_owned_popup": lambda window, point: False,
        "_send_key_sequence": lambda target, sequence, **kwargs: events.append(("keys", sequence)),
        "_paste_text_preserving_clipboard": lambda target, text: events.append(("paste", text)) or True,
        "_control_text_content": lambda control, **kwargs: "sample",
        "_file_dialog_type_after_filename_write": lambda *args: {},
        "_mouse_click_at_point": lambda point, **kwargs: events.append(("point", point, kwargs)),
    }
    for key, value in patches.items():
        monkeypatch.setattr(uia, key, value)
    monkeypatch.setattr(uia.time, "sleep", lambda seconds: None)
    actions = [
        {"op": "key", "chord": "CTRL+HOME"},
        {"op": "key", "chord": "CTRL+END"},
        {"op": "type", "text": "sample", "replace": True},
        {"op": "click"},
        {"op": "click", "additive": True},
        {"op": "click", "button": "right"},
        {"op": "click", "clicks": 2},
    ]
    receipts = [uia.perform_uia_action(window, control, action) for action in actions]
    return counts, events, receipts


@pytest.mark.parametrize("focused,foreground,expected", [(True, 7, 0), (False, 99, 1)])
def test_seven_actions_keep_the_same_input_events_and_only_focus_when_needed(
    monkeypatch, focused, foreground, expected,
):
    counts, events, receipts = _exercise(monkeypatch, focused=focused, foreground=foreground)
    assert counts["set_focus"] == counts["activate"] == expected
    assert counts["focus_state_read"] == 3 - expected
    assert counts["rectangle"] == 4
    assert receipts[2]["verified"] is True
    assert events == [
        ("keys", "^{HOME}"), ("keys", "^{END}"), ("keys", "^a"), ("paste", "sample"),
        ("click", {}), ("click", {"pressed": "ctrl"}),
        ("point", (45, 30), {"button": "right", "clicks": 1}),
        ("point", (45, 30), {"button": "left", "clicks": 2}),
    ]


def test_null_hwnd_is_never_foreground_evidence(monkeypatch):
    counts, _, _ = _exercise(monkeypatch, foreground=0)
    assert counts["activate"] == 1
    calls = []
    control = SimpleNamespace(element_info=SimpleNamespace(element=SimpleNamespace(CurrentHasKeyboardFocus=True)),
                              set_focus=lambda: calls.append("focus"))
    monkeypatch.setattr(uia, "foreground_window_handle", lambda: 0)
    uia._focus_control_for_input(SimpleNamespace(handle=0), control)
    assert calls == ["focus"]


@pytest.mark.parametrize("value", [False, 0, None, "true", object()])
def test_focus_requires_positive_native_state(monkeypatch, value):
    calls = []
    control = SimpleNamespace(
        element_info=SimpleNamespace(element=SimpleNamespace(CurrentHasKeyboardFocus=value)),
        set_focus=lambda: calls.append("focus"),
    )
    monkeypatch.setattr(uia, "foreground_window_handle", lambda: 7)
    uia._focus_control_for_input(SimpleNamespace(handle=7), control)
    assert calls == ["focus"]


def test_stale_focus_read_falls_back_and_preserves_focus_failure(monkeypatch):
    class Raw:
        @property
        def CurrentHasKeyboardFocus(self):
            raise RuntimeError("stale")

    def focus():
        raise RuntimeError("focus failed")

    control = SimpleNamespace(element_info=SimpleNamespace(element=Raw()), set_focus=focus)
    monkeypatch.setattr(uia, "foreground_window_handle", lambda: 7)
    with pytest.raises(RuntimeError, match="focus failed"):
        uia._focus_control_for_input(SimpleNamespace(handle=7), control)


def test_focus_is_rechecked_after_each_dispatch(monkeypatch):
    state = {"focused": True}
    calls = []

    class Raw:
        @property
        def CurrentHasKeyboardFocus(self):
            return state["focused"]

    control = SimpleNamespace(element_info=SimpleNamespace(element=Raw()), set_focus=lambda: calls.append("focus"))
    monkeypatch.setattr(uia, "foreground_window_handle", lambda: 7)
    window = SimpleNamespace(handle=7)
    uia._focus_control_for_input(window, control)
    state["focused"] = False
    uia._focus_control_for_input(window, control)
    assert calls == ["focus"]


@pytest.mark.parametrize("op", ["key", "type"])
def test_positive_focus_never_bypasses_foreground_refusal(monkeypatch, op):
    sent = []
    control = SimpleNamespace(
        element_info=SimpleNamespace(element=SimpleNamespace(CurrentHasKeyboardFocus=True)),
        set_focus=lambda: None,
    )
    window = SimpleNamespace(handle=7, class_name=lambda: "Window")
    monkeypatch.setattr(uia, "foreground_window_handle", lambda: 99)
    monkeypatch.setattr(uia, "activate_uia_window", lambda window: False)
    monkeypatch.setattr(uia, "_foreground_owned_modal", lambda window: None)
    monkeypatch.setattr(uia, "_send_key_sequence", lambda *args, **kwargs: sent.append(args))
    with pytest.raises(AdapterError, match="foreground focus"):
        uia.perform_uia_action(window, control, {"op": op, "chord": "ENTER", "text": "sample"})
    assert sent == []


@pytest.mark.parametrize("popup", ["control", "point"])
def test_popup_click_preserves_owner_activation_exemption(monkeypatch, popup):
    calls = []
    control = SimpleNamespace(
        rectangle=lambda: SimpleNamespace(left=10, top=20, right=80, bottom=40),
        click_input=lambda: calls.append("click"),
    )
    monkeypatch.setattr(uia, "_control_lives_in_popup", lambda control: popup == "control")
    monkeypatch.setattr(uia, "_point_in_owned_popup", lambda window, point: popup == "point")
    monkeypatch.setattr(uia, "activate_uia_window", lambda window: calls.append("activate"))
    monkeypatch.setattr(uia, "foreground_window_handle", lambda: 99)
    assert uia._input_click_control(control, SimpleNamespace(handle=7)) is not None
    assert calls == ["click"]


@pytest.mark.parametrize("handle,foreground,cover", [(7, 99, 7), (None, 99, 7), (0, 0, 0), (7, 7, 99), (7, 7, None)])
def test_nonforeground_or_unknown_click_owner_still_activates(monkeypatch, handle, foreground, cover):
    calls = []
    control = SimpleNamespace(
        rectangle=lambda: SimpleNamespace(left=10, top=20, right=80, bottom=40),
        click_input=lambda: calls.append("click"),
    )
    monkeypatch.setattr(uia, "_control_lives_in_popup", lambda control: False)
    monkeypatch.setattr(uia, "_point_in_owned_popup", lambda window, point: False)
    monkeypatch.setattr(uia, "activate_uia_window", lambda window: calls.append("activate"))
    monkeypatch.setattr(uia, "foreground_window_handle", lambda: foreground)
    monkeypatch.setattr(uia, "window_from_point_ancestor", lambda point: cover)
    assert uia._input_click_control(control, SimpleNamespace(handle=handle)) is not None
    assert calls == ["activate", "click"]


def test_invalid_chord_does_not_read_focus_or_dispatch(monkeypatch):
    control = SimpleNamespace(set_focus=lambda: pytest.fail("focus changed"))
    monkeypatch.setattr(uia, "_focus_control_for_input", lambda *args: pytest.fail("focus read"))
    monkeypatch.setattr(uia, "_send_key_sequence", lambda *args, **kwargs: pytest.fail("input sent"))
    with pytest.raises(AdapterError):
        uia.perform_uia_action(SimpleNamespace(), control, {"op": "key", "chord": "NOT_A_KEY"})


def test_read_only_precondition_stops_before_focus_optimization(monkeypatch):
    control = SimpleNamespace(iface_value=SimpleNamespace(CurrentIsReadOnly=True))
    monkeypatch.setattr(uia, "_focus_control_for_input", lambda *args: pytest.fail("focus read"))
    with pytest.raises(AdapterError, match="read-only"):
        uia.perform_uia_action(SimpleNamespace(), control, {"op": "type", "text": "sample"})


def test_uncertain_key_dispatch_is_not_retried(monkeypatch):
    calls = []
    control = SimpleNamespace(
        element_info=SimpleNamespace(element=SimpleNamespace(CurrentHasKeyboardFocus=True)),
        set_focus=lambda: pytest.fail("redundant focus"),
    )

    def send(*args, **kwargs):
        calls.append("send")
        raise AdapterError("action_failed", "delivery uncertain")

    monkeypatch.setattr(uia, "foreground_window_handle", lambda: 7)
    monkeypatch.setattr(uia, "_send_key_sequence", send)
    with pytest.raises(AdapterError, match="delivery uncertain"):
        uia.perform_uia_action(SimpleNamespace(handle=7, class_name=lambda: "Window"), control,
                               {"op": "key", "chord": "ENTER"})
    assert calls == ["send"]
