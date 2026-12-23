"""Round-3 macOS fixes on the Python side, with scripted AX worlds (no helper, no GUI).

The Swift side (switch row labels, slider end labels, outline-row navigation, floating-panel capture)
is covered by the AXCore XCTest target and was verified in the macOS VM.
"""

from __future__ import annotations

from typing import Any

from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.receipts import desktop_slim_view_state

from tests.test_ax_round2_speed import World, _finder_world, el, make, raw_page


def _sidebar_page(title: str) -> dict[str, Any]:
    elements = [
        el(0, "other", "Recents", "AXRow", [0.01, 0.10, 0.2, 0.04], collection_row=True, selected=title == "Recents", context=title),
        el(1, "other", "Desktop", "AXRow", [0.01, 0.15, 0.2, 0.04], collection_row=True, selected=title == "Desktop", context=title),
    ]
    rows = [
        {"actions": [0], "cells": [{"column": "sidebar", "text": "Recents", "ref": 0, "state": {}}], "key": "Recents@1", "depth": 1},
        {"actions": [1], "cells": [{"column": "sidebar", "text": "Desktop", "ref": 1, "state": {}}], "key": "Desktop@2", "depth": 1},
    ]
    return raw_page(title, elements, [
        {"id": "mac-1", "kind": "list", "label": "sidebar", "columns": [{"id": "sidebar", "label": "sidebar"}],
         "coverage": {"complete": True, "seen": 2, "total": 2}, "rows": rows},
    ])


def test_find_offers_a_direct_select_for_a_sidebar_row_not_a_window_title_path():
    world = World("Finder", _sidebar_page("Recents"))
    core, _adapter, surface = make(world)
    out = core.find_text("Desktop")
    matches = out["data"]["matches"]
    nav = next(m for m in matches if m["type"] == "navigation")
    assert nav["call"] == {"tool": "act", "arguments": {"action": {"op": "select", "ref": nav["ref"]}}}
    assert "Recents > Desktop" not in str(out)
    core.close()


def test_find_and_rooted_snapshot_carry_a_text_area_content_beyond_the_label():
    content = "- Submit weekly report\n- Follow up on pending emails\n- Prepare zoom link\n- Prepare slides\n"
    label = " ".join(content.split())[:80]
    world = World("Finder", raw_page("Quick Look", [el(0, "textbox", label, "AXTextArea", [0.1, 0.1, 0.8, 0.8], value=content)]))
    core, _adapter, surface = make(world)
    found = core.find_text("Prepare slides")
    match = found["data"]["matches"][0]
    assert match["value"] == content
    snap = core.snapshot(surface, root=match["ref"])
    control = snap["data"]["other_controls"][0]
    assert control["value"] == content
    plain = core.snapshot(surface)
    assert "value" not in str(plain["data"].get("other_controls", ""))
    core.close()


def test_desktop_view_state_drops_checked_settings_switches_but_keeps_filter_groups():
    view = {"filters": [
        {"kind": "filter", "field": "Desktop & Dock · Automatically hide and show the Dock", "label": "Animate opening applications", "value": "Animate opening applications", "active": True, "ref": "r1"},
        {"kind": "filter", "field": "Mail · Filter by", "label": "Unread", "value": "Unread", "active": True, "ref": "r2"},
    ]}
    slim = desktop_slim_view_state(view, drop_form_switches=True)
    assert [item["ref"] for item in slim["filters"]] == ["r2"]


def test_new_folder_waits_for_the_name_editor_instead_of_sending_select_all(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.ax.time.sleep", lambda _s: None)
    world = _finder_world()
    original = world.on_action
    misses = {"left": 2}

    def slow_editor(w, action, node):
        if action.get("op") == "type" and misses["left"]:
            misses["left"] -= 1
            raise AdapterError("invalid_argument", "ref-less type needs a focused editable text element", pre_dispatch=True)
        return original(w, action, node)

    world.on_action = slow_editor
    core, _adapter, _surface = make(world)
    out = core.act({"op": "new_folder", "name": "Images"}, detail="compact")
    assert "error" not in out, out
    assert out["data"]["file_op"]["created"] is True
    sent = [a for a, _n in world.actions if a.get("op") in {"key", "type"}]
    assert [a.get("chord") for a in sent if a.get("op") == "key"] == ["cmd+shift+n"]
    assert all(a.get("replace") is True for a in sent if a.get("op") == "type")
    core.close()


def test_move_clears_a_stray_selected_folder_before_selecting_the_files(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.ax.time.sleep", lambda _s: None)
    world = _finder_world()
    world.model["selected"] = {"Docs"}  # Finder reselects the folder it came back from
    core, _adapter, _surface = make(world)
    world.on_action(world, {"op": "noop"}, None)
    out = core.act({"op": "move_files", "names": ["a.txt"], "destination": "Docs"}, detail="compact")
    assert "error" not in out, out
    keys = [a.get("chord") for a, _n in world.actions if a.get("op") == "key"]
    assert keys[0] == "cmd+option+a"
    assert world.model["files"]["Docs"] == ["a.txt"]
    assert "Docs" in world.model["files"]["Work"]
    core.close()


def test_move_reports_a_finder_alert_as_a_failure(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.ax.time.sleep", lambda _s: None)
    world = _finder_world()
    original = world.on_action

    def failing_paste(w, action, node):
        if action.get("op") == "key" and action.get("chord") == "cmd+option+v":
            w.state = raw_page("Copy", [el(0, "button", "OK", "AXButton", [0.4, 0.6, 0.1, 0.05],
                                           context="Copy · The operation can't be completed because an unexpected error occurred")])
            return None
        return original(w, action, node)

    world.on_action = failing_paste
    core, _adapter, _surface = make(world)
    out = core.act({"op": "move_files", "names": ["a.txt"], "destination": "Docs"}, detail="compact")
    assert out["error"]["code"] == "action_failed", out
    assert "unexpected error" in out["error"]["detail"]
    core.close()


def test_opening_an_already_attached_surface_makes_it_the_untargeted_default():
    world = World("Reminders", raw_page("Reminders", [el(0, "button", "Add", "AXButton", [0.1, 0.1, 0.1, 0.05])]))
    _core, adapter, _surface = make(world)
    # The first screenshot attaches the frontmost app by pid; a later open of another app takes over.
    attached = adapter._register("Reminders", pid=42)
    other = adapter._register("TextEdit", pid=43)
    assert [info["id"] for info in adapter.surfaces() if info.get("active")] == [other]
    assert adapter.open_target("surface", attached) == attached
    assert [info["id"] for info in adapter.surfaces() if info.get("active")] == [attached]
