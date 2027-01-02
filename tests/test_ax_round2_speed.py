"""Round-2 macOS speed fixes, exercised on the host with scripted AX worlds (no helper, no GUI).

Each test drives GrounderCore + AXAdapter through injected dumper/action_runner/window_lister fakes, so
the only behaviour under test is the Python side of the AX adapter and core; the Swift helper is covered
by its own XCTest target.
"""

from __future__ import annotations

import copy
import dataclasses
import json
from typing import Any, Callable

import pytest

from grounder.extract.ax import ax_action_arguments, page_from_dump
from grounder_tool.server import core as core_module
from grounder_tool.server.actions import normalise_action
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.ax import AXAdapter
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.errors import ServerError
from grounder_tool.server.safety import SafetyPolicy


def el(id: int, role: str, text: str, tag: str, box: list[float], **extra: Any) -> dict[str, Any]:
    vw, vh = 800.0, 600.0
    return {
        "id": id, "role": role, "text": text, "context": "", "tag": tag,
        "box": box, "abs_box": [box[0] * vw, box[1] * vh, box[2] * vw, box[3] * vh],
        "in_viewport": True, "enabled": True, "source": "ax", **extra,
    }


def raw_page(title: str, elements: list[dict[str, Any]], collections: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"viewport": [800, 600], "doc_size": [800, 600], "title": title, "app": "App",
            "origin": [0.0, 0.0], "elements": elements, "collections": collections or []}


class World:
    """A scripted app: `state` is the current raw dump; `on_action` mutates it per dispatched action."""

    def __init__(self, app: str, state: dict[str, Any], on_action: Callable[["World", dict[str, Any], str | None], dict[str, Any] | None] | None = None):
        self.app = app
        self.state = state
        self.on_action = on_action
        self.actions: list[tuple[dict[str, Any], str | None]] = []
        self.dumps = 0
        self.windows: list[dict[str, Any]] = [{"title": state.get("title", ""), "minimized": False}]

    def dump(self, **_kwargs: Any):
        self.dumps += 1
        return page_from_dump(copy.deepcopy(self.state), "ax-app", "app")

    def run(self, *, action: dict[str, Any], node_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
        self.actions.append((dict(action, **({"_window_title": kwargs.get("window_title")} if action.get("op") == "window_info" else {})), node_id))
        if action.get("op") == "window_info":
            return {"pid": 42, "window_id": 7, "bounds": [0.0, 0.0, 800.0, 600.0], "surface_bounds": [0.0, 0.0, 800.0, 600.0]}
        result = self.on_action(self, action, node_id) if self.on_action else None
        return result or {"ok": True, "method": "AX", "window_changed": False}

    def list_windows(self, **_kwargs: Any) -> dict[str, Any]:
        return {"windows": self.windows}


def make(world: World, *, policy: SafetyPolicy | None = None, **adapter_kwargs: Any):
    adapter = AXAdapter(
        opener=lambda app: None, dumper=world.dump, action_runner=world.run,
        open_timeout=0.1, safety_policy=policy, **adapter_kwargs,
    )
    surface = adapter.open_target("app", world.app)
    core = GrounderCore(adapter, safety_policy=policy)
    return core, adapter, surface


def ref(core: GrounderCore, surface: str, node: str) -> str:
    state = core.states[surface]
    return f"{surface}:r{state.revision}:{node}"


def dispatched_ops(world: World) -> list[str]:
    return [action.get("op") for action, _node in world.actions if action.get("op") != "window_info"]


# ---- 1. fresh reads after asynchronous UI changes ----------------------------------------------------


def _settings_world(loaded_after: int) -> World:
    """A sidebar row whose pane (and window title) loads `loaded_after` dumps after the click."""
    sidebar = [
        el(0, "other", "Sidebar", "AXOutline", [0.01, 0.1, 0.25, 0.8]),
        el(1, "other", "General", "AXRow", [0.01, 0.1, 0.25, 0.05], collection_row=True, selected=True),
        el(2, "other", "Sound", "AXRow", [0.01, 0.16, 0.25, 0.05], collection_row=True, selected=False),
    ]
    collections = [{
        "id": "mac-1", "kind": "list", "label": "Sidebar", "columns": [{"id": "sidebar", "label": "sidebar"}],
        "coverage": {"complete": True, "seen": 2, "total": 2},
        "rows": [
            {"actions": [1], "cells": [{"column": "sidebar", "text": "General", "ref": 1, "state": {}}], "key": "General@1", "selected": True},
            {"actions": [2], "cells": [{"column": "sidebar", "text": "Sound", "ref": 2, "state": {}}], "key": "Sound@2", "selected": False},
        ],
    }]
    general = raw_page("", sidebar + [el(3, "button", "About", "AXButton", [0.4, 0.2, 0.2, 0.05])], collections)
    general["title"] = "General"
    clicked = copy.deepcopy(general)
    clicked["title"] = ""
    clicked["elements"][1]["selected"] = False
    clicked["elements"][2]["selected"] = True
    loaded = copy.deepcopy(clicked)
    loaded["title"] = "Sound"
    loaded["elements"][3] = el(3, "slider", "Output volume", "AXSlider", [0.4, 0.2, 0.3, 0.05], value="0.25 (min 0, max 1)")
    pending = {"dumps_left": None}

    def on_action(world: World, action: dict[str, Any], node: str | None):
        if action.get("op") in {"click", "select"} and node == "ax2":
            world.state = clicked
            pending["dumps_left"] = loaded_after
        return None

    world = World("System Settings", general, on_action)
    original_dump = world.dump

    def dump(**kwargs: Any):
        if pending["dumps_left"] is not None:
            if pending["dumps_left"] <= 0:
                world.state = loaded
                pending["dumps_left"] = None
            else:
                pending["dumps_left"] -= 1
        return original_dump(**kwargs)

    world.dump = dump  # type: ignore[method-assign]
    return world


def test_sidebar_click_polls_until_the_pane_and_title_load(monkeypatch):
    world = _settings_world(loaded_after=2)
    core, _adapter, surface = make(world)
    core.snapshot(surface)
    out = core.act({"op": "click", "ref": ref(core, surface, "ax2")}, detail="compact")
    assert "error" not in out, out
    page = core.states[surface].page
    assert page.title == "Sound"
    assert any(element.role == "slider" for element in page.elements)
    core.close()


def test_sidebar_poll_is_bounded_when_the_pane_never_loads(monkeypatch):
    monkeypatch.setattr(core_module, "AX_NAVIGATION_SETTLE_SECONDS", 0.3)
    world = _settings_world(loaded_after=10_000)
    core, _adapter, surface = make(world)
    core.snapshot(surface)
    out = core.act({"op": "click", "ref": ref(core, surface, "ax2")}, detail="compact")
    assert "error" not in out, out
    assert core.states[surface].page.title == ""
    core.close()


def test_reads_rewalk_a_page_committed_right_after_a_dispatch_or_with_an_empty_title():
    world = _settings_world(loaded_after=0)
    core, _adapter, surface = make(world)
    state = core.states.get(surface) or core._state(surface)
    core.find_text("General")
    before = world.dumps
    core.find_text("General")
    assert world.dumps == before, "a settled, titled page with no dispatch since is reused"
    # A post-act extraction inside the settle window is a race: the next read walks again.
    state.last_dispatch_at = state.extracted_at - 0.2
    core.find_text("General")
    assert world.dumps == before + 1
    # ...and is reused once it was taken long enough after the dispatch.
    state.last_dispatch_at = state.extracted_at - 5.0
    core.find_text("General")
    assert world.dumps == before + 1
    # An empty window title always forces a walk.
    state.page.title = ""
    core.find_text("General")
    assert world.dumps == before + 2
    core.close()


def test_explicit_snapshot_always_rewalks_on_ax():
    world = _settings_world(loaded_after=0)
    core, _adapter, surface = make(world)
    core.snapshot(surface)
    before = world.dumps
    core.snapshot(surface)
    core.snapshot(surface)
    assert world.dumps == before + 2
    core.close()


# ---- 2. sliders --------------------------------------------------------------------------------------


def test_adjust_accepts_exactly_one_of_amount_or_value():
    assert normalise_action({"op": "adjust", "ref": "r", "value": 0.5})["value"] == 0.5
    assert normalise_action({"op": "adjust", "ref": "r", "value": "50%"})["value"] == 50.0
    assert normalise_action({"op": "adjust", "ref": "r", "amount": -3})["amount"] == -3
    for bad in ({"op": "adjust", "ref": "r"}, {"op": "adjust", "ref": "r", "amount": 1, "value": 2},
                {"op": "adjust", "ref": "r", "amount": 0}):
        with pytest.raises(ServerError):
            normalise_action(bad)


def test_adjust_value_reaches_the_helper_as_set_value():
    args = ax_action_arguments("App", {"op": "adjust", "value": 0.5}, node_id="ax3")
    assert args[args.index("--set-value") + 1] == "0.5"
    assert "--amount" not in args
    stepped = ax_action_arguments("App", {"op": "adjust", "amount": 2}, node_id="ax3")
    assert stepped[stepped.index("--amount") + 1] == "2" and "--set-value" not in stepped


def test_find_shows_slider_value_and_suggests_adjust_not_click():
    world = _settings_world(loaded_after=0)
    world.state = copy.deepcopy(world.state)
    world.state["elements"][3] = el(3, "slider", "Output volume", "AXSlider", [0.4, 0.2, 0.3, 0.05], value="0.25 (min 0, max 1)")
    core, _adapter, surface = make(world)
    data = core.find_text("Output volume")["data"]
    match = next(item for item in data["matches"] if item.get("role") == "slider")
    assert match["value"] == "0.25 (min 0, max 1)"
    assert match["call"]["arguments"]["action"]["op"] == "adjust"
    assert "value" in match["call"]["arguments"]["action"]
    core.close()


def test_adjust_receipt_reads_back_the_new_slider_value():
    world = _settings_world(loaded_after=0)
    world.state["elements"][3] = el(3, "slider", "Output volume", "AXSlider", [0.4, 0.2, 0.3, 0.05], value="0.25 (min 0, max 1)")

    def on_action(w: World, action: dict[str, Any], node: str | None):
        if action.get("op") == "adjust":
            w.state = copy.deepcopy(w.state)
            w.state["elements"][3]["value"] = f"{action['value']:g} (min 0, max 1)"
        return None

    world.on_action = on_action
    core, _adapter, surface = make(world)
    core.snapshot(surface)
    out = core.act({"op": "adjust", "ref": ref(core, surface, "ax3"), "value": 0.5}, detail="compact")
    assert "error" not in out, out
    assert out["data"]["readback"]["value"] == "0.5 (min 0, max 1)"
    assert ("adjust", "ax3") in [(a.get("op"), n) for a, n in world.actions]
    core.close()


# ---- 3. Finder file operations -----------------------------------------------------------------------


def _finder_world() -> World:
    def listing(title: str, names: list[str], selected: set[str] = frozenset()) -> dict[str, Any]:
        elements = [el(0, "other", "Favorites", "AXRow", [0.01, 0.1, 0.2, 0.05], collection_row=True, selected=False)]
        rows = []
        for index, name in enumerate(names, start=1):
            elements.append(el(index, "image", name, "AXImage", [0.3 + 0.1 * index, 0.2, 0.08, 0.1],
                               collection_row=True, selected=name in selected))
            rows.append({"actions": [index], "cells": [{"column": "items", "text": "", "ref": index, "state": {}}],
                         "key": name, "selected": name in selected})
        return raw_page(title, elements, [
            {"id": "mac-1", "kind": "list", "label": "sidebar", "columns": [{"id": "sidebar", "label": "sidebar"}],
             "coverage": {"complete": True, "seen": 1, "total": 1},
             "rows": [{"actions": [0], "cells": [{"column": "sidebar", "text": "Favorites", "ref": 0, "state": {}}], "key": "Favorites@1"}]},
            {"id": "mac-2", "kind": "list", "label": "", "columns": [{"id": "items", "label": "Items"}],
             "coverage": {"complete": True, "seen": len(rows), "total": len(rows)}, "rows": rows},
        ])

    model = {"folder": "Work", "selected": set(), "clipboard": [], "files": {"Work": ["a.txt", "b.md", "Docs"], "Docs": []}}

    def render(world: World) -> None:
        world.state = listing(model["folder"], model["files"][model["folder"]], model["selected"])

    def on_action(world: World, action: dict[str, Any], node: str | None):
        names = model["files"][model["folder"]]
        op, chord = action.get("op"), str(action.get("chord") or "")
        if op == "select" and node:
            name = names[int(node.removeprefix("ax")) - 1]
            model["selected"] = (model["selected"] | {name}) if action.get("additive") else {name}
        elif op == "key" and chord == "cmd+c":
            model["clipboard"] = sorted(model["selected"])
        elif op == "key" and chord == "cmd+down":
            (folder,) = model["selected"]
            model["folder"], model["selected"] = folder, set()
        elif op == "key" and chord in {"cmd+option+v", "cmd+v"}:
            model["files"][model["folder"]].extend(model["clipboard"])
            if chord == "cmd+option+v":
                model["files"]["Work"] = [n for n in model["files"]["Work"] if n not in model["clipboard"]]
        elif op == "key" and chord == "cmd+option+a":
            model["selected"] = set()
        elif op == "key" and chord == "cmd+shift+n":
            names.append("untitled folder")
        elif op == "type" and action.get("submit") and "untitled folder" in names:
            names[names.index("untitled folder")] = action["text"]
        render(world)
        return None

    world = World("Finder", listing("Work", model["files"]["Work"]), on_action)
    world.model = model  # type: ignore[attr-defined]
    return world


def test_move_files_selects_by_name_copies_enters_the_folder_and_pastes_as_move(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.ax.time.sleep", lambda _s: None)
    world = _finder_world()
    core, _adapter, surface = make(world)
    out = core.act({"op": "move_files", "names": ["a.txt", "b"], "destination": "Docs"}, detail="compact")
    assert "error" not in out, out
    report = out["data"]["file_op"]
    assert report["observed_arrivals"] == ["a.txt", "b"] and report["unverified"] == ["a.txt", "b"] and report["destination"] == "Docs"
    assert world.model["files"]["Docs"] == ["a.txt", "b.md"]
    assert world.model["files"]["Work"] == ["Docs"]
    keys = [a.get("chord") for a, _n in world.actions if a.get("op") == "key"]
    assert keys == ["cmd+c", "cmd+down", "cmd+option+v"]
    selects = [a for a, _n in world.actions if a.get("op") == "select"]
    assert selects[0].get("additive") is None and selects[1].get("additive") is True
    core.close()


def test_copy_files_pastes_without_removing_and_reports_missing_names(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.ax.time.sleep", lambda _s: None)
    world = _finder_world()
    core, _adapter, surface = make(world)
    missing = core.act({"op": "copy_files", "names": ["nope.txt"], "destination": "Docs"}, detail="compact")
    assert missing.get("error", {}).get("code") == "action_failed", missing
    assert "nope.txt" in missing["error"]["detail"]
    out = core.act({"op": "copy_files", "names": ["a.txt"], "destination": "Docs"}, detail="compact")
    assert "error" not in out, out
    assert world.model["files"]["Docs"] == ["a.txt"] and "a.txt" in world.model["files"]["Work"]
    core.close()


def test_new_folder_and_non_finder_refusal(monkeypatch):
    monkeypatch.setattr("grounder_tool.server.ax.time.sleep", lambda _s: None)
    world = _finder_world()
    core, _adapter, surface = make(world)
    out = core.act({"op": "new_folder", "name": "Reports"}, detail="compact")
    assert "error" not in out, out
    assert out["data"]["file_op"] == {"op": "new_folder", "name": "Reports", "created": True}
    assert [a.get("chord") or a.get("text") for a, _n in world.actions if a.get("op") in {"key", "type"}] == ["cmd+shift+n", "Reports"]
    core.close()

    other = World("TextEdit", raw_page("Untitled", [el(0, "textbox", "", "AXTextArea", [0.1, 0.1, 0.8, 0.8])]))
    core, _adapter, _surface = make(other)
    refused = core.act({"op": "move_files", "names": ["a"], "destination": "b"}, detail="compact")
    assert refused["error"]["code"] == "unsupported"
    core.close()


# ---- 4. clickable sidebar rows -----------------------------------------------------------------------


def _offscreen_sidebar_world() -> World:
    rows = [{"actions": [1], "cells": [{"column": "sidebar", "text": "General", "ref": 1, "state": {}}], "key": "General@1"},
            {"actions": [], "cells": [{"column": "sidebar", "text": "Sound", "state": {}}], "key": "Sound@2"}]
    page = raw_page("General", [
        el(0, "other", "Sidebar", "AXOutline", [0.01, 0.1, 0.25, 0.8]),
        el(1, "other", "General", "AXRow", [0.01, 0.1, 0.25, 0.05], collection_row=True, selected=True),
    ], [{"id": "mac-1", "kind": "list", "label": "Sidebar", "columns": [{"id": "sidebar", "label": "sidebar"}],
         "coverage": {"complete": True, "seen": 2, "total": 2}, "rows": rows}])

    def on_action(world: World, action: dict[str, Any], node: str | None):
        if action.get("op") == "scroll" and action.get("direction") == "down":
            scrolled = copy.deepcopy(world.state)
            scrolled["elements"].append(el(2, "other", "Sound", "AXRow", [0.01, 0.16, 0.25, 0.05], collection_row=True, selected=False))
            scrolled["collections"][0]["rows"][1]["actions"] = [2]
            scrolled["collections"][0]["rows"][1]["cells"][0]["ref"] = 2
            world.state = scrolled
        if action.get("op") == "select" and node == "ax2":
            selected = copy.deepcopy(world.state)
            selected["title"] = "Sound"
            world.state = selected
        return None

    return World("System Settings", page, on_action)


def test_find_offers_a_select_for_an_offscreen_row_and_act_scrolls_it_into_view():
    world = _offscreen_sidebar_world()
    core, _adapter, surface = make(world)
    data = core.find_text("Sound")["data"]
    row = next(item for item in data["matches"] if item["type"] == "row")
    assert row["call"] == {"tool": "act", "arguments": {"action": {"op": "select", "ref": "Sound@2", "collection": row["collection"]}}}
    out = core.act(row["call"]["arguments"]["action"], detail="compact")
    assert "error" not in out, out
    assert dispatched_ops(world) == ["scroll", "select"]
    assert world.actions[-1][1] == "ax2"
    core.close()


def test_click_on_unpressable_row_text_selects_the_owning_row():
    page = raw_page("General", [
        el(0, "other", "Sound", "AXRow", [0.01, 0.1, 0.25, 0.05], collection_row=True, selected=False),
        el(1, "text", "Sound", "AXStaticText", [0.02, 0.1, 0.2, 0.05], collection_row=True),
    ], [{"id": "mac-1", "kind": "list", "label": "Sidebar", "columns": [{"id": "sidebar", "label": "sidebar"}],
         "coverage": {"complete": True, "seen": 1, "total": 1},
         "rows": [{"actions": [0, 1], "cells": [{"column": "sidebar", "text": "Sound", "ref": 1, "state": {}}], "key": "Sound@1"}]}])

    def on_action(world: World, action: dict[str, Any], node: str | None):
        if action.get("op") == "click" and node == "ax1":
            raise AdapterError("not_actionable", "the element does not support AXPress")
        return None

    world = World("System Settings", page, on_action)
    core, _adapter, surface = make(world)
    core.snapshot(surface)
    out = core.act({"op": "click", "ref": ref(core, surface, "ax1")}, detail="compact")
    assert "error" not in out, out
    assert [(a.get("op"), n) for a, n in world.actions] == [("click", "ax1"), ("select", "ax0")]
    core.close()


# ---- 5. screenshot/OCR binding by process ------------------------------------------------------------


def test_window_info_binds_by_process_when_the_title_is_empty_and_the_window_is_unique():
    world = World("System Settings", raw_page("", [el(0, "button", "OK", "AXButton", [0.1, 0.1, 0.1, 0.05])]))
    adapter = AXAdapter(opener=lambda app: None, dumper=world.dump, action_runner=world.run,
                        window_lister=world.list_windows, open_timeout=0.1)
    surface = adapter.open_target("app", "System Settings")
    adapter.snapshot(surface)
    info = adapter._window_info(surface)
    assert info["window_id"] == 7
    assert world.actions[-1][0]["_window_title"] == ""
    world.windows = [{"title": "", "minimized": False}, {"title": "Other", "minimized": False}]
    with pytest.raises(AdapterError) as refused:
        adapter._window_info(surface)
    assert refused.value.code == "unavailable"
    adapter.close()


def test_window_info_retries_by_process_when_the_extracted_title_went_stale():
    world = World("System Settings", raw_page("Siri", [el(0, "button", "OK", "AXButton", [0.1, 0.1, 0.1, 0.05])]))

    def run(*, action: dict[str, Any], node_id=None, **kwargs: Any):
        if action.get("op") == "window_info" and kwargs.get("window_title") == "Siri":
            world.actions.append((dict(action, _window_title="Siri"), node_id))
            raise AdapterError("unavailable", "pid 1 has no accessible window titled 'Siri'")
        return World.run(world, action=action, node_id=node_id, **kwargs)

    adapter = AXAdapter(opener=lambda app: None, dumper=world.dump, action_runner=run,
                        window_lister=world.list_windows, open_timeout=0.1)
    surface = adapter.open_target("app", "System Settings")
    adapter.snapshot(surface)
    assert adapter._window_info(surface)["window_id"] == 7
    assert [a["_window_title"] for a, _n in world.actions] == ["Siri", ""]
    adapter.close()


# ---- 6. disabled sheet buttons -----------------------------------------------------------------------


def test_click_waits_for_a_disabled_sheet_button_to_enable(monkeypatch):
    monkeypatch.setattr(core_module, "AX_DISABLED_POLL_SECONDS", 0.01)
    page = raw_page("Disk Utility", [
        el(0, "text", "Creating image… Running", "AXStaticText", [0.3, 0.3, 0.3, 0.05], active_region=True),
        el(1, "button", "Done", "AXButton", [0.5, 0.5, 0.1, 0.05], active_region=True, enabled=False),
    ])
    world = World("Disk Utility", page)
    original = world.dump
    calls = {"n": 0}

    def dump(**kwargs: Any):
        calls["n"] += 1
        if calls["n"] >= 4:
            world.state = copy.deepcopy(world.state)
            world.state["elements"][1]["enabled"] = True
        return original(**kwargs)

    world.dump = dump  # type: ignore[method-assign]
    core, _adapter, surface = make(world)
    core.snapshot(surface)
    out = core.act({"op": "click", "ref": ref(core, surface, "ax1")}, detail="compact")
    assert "error" not in out, out
    assert ("click", "ax1") in [(a.get("op"), n) for a, n in world.actions]
    core.close()


def test_disabled_wait_is_bounded_and_skips_controls_outside_a_sheet(monkeypatch):
    monkeypatch.setattr(core_module, "AX_DISABLED_POLL_SECONDS", 0.01)
    monkeypatch.setattr(core_module, "AX_DISABLED_WAIT_SECONDS", 0.05)
    page = raw_page("Disk Utility", [
        el(0, "button", "Done", "AXButton", [0.5, 0.5, 0.1, 0.05], active_region=True, enabled=False),
        el(1, "button", "Erase", "AXButton", [0.5, 0.6, 0.1, 0.05], enabled=False),
    ])
    world = World("Disk Utility", page)
    core, _adapter, surface = make(world)
    core.snapshot(surface)
    for node in ("ax0", "ax1"):
        before = world.dumps
        out = core.act({"op": "click", "ref": ref(core, surface, node)}, detail="compact")
        assert out["error"]["code"] == "disabled"
        polled = world.dumps - before
        assert polled >= 2 if node == "ax0" else polled <= 1
    assert dispatched_ops(world) == []
    core.close()


# ---- 7. cross-app effects ----------------------------------------------------------------------------


def test_receipt_reports_a_window_another_app_opened():
    world = World("Finder", raw_page("Work", [el(0, "image", "notes.txt", "AXImage", [0.3, 0.2, 0.1, 0.1])]))
    apps = [{"app": "Finder", "windows": ["Work"]}]

    def on_action(w: World, action: dict[str, Any], node: str | None):
        if action.get("chord") == "cmd+o":
            apps.append({"app": "TextEdit", "windows": ["notes.txt"]})
        return None

    world.on_action = on_action
    core, _adapter, surface = make(world, app_lister=lambda: [dict(a) for a in apps])
    core.snapshot(surface)
    out = core.act({"op": "key", "chord": "cmd+o"}, detail="compact")
    assert "error" not in out, out
    data = out["data"]
    assert data["opened"] == [{"app": "TextEdit", "window": "notes.txt", "target": "TextEdit::notes.txt", "launched": True}]
    assert data["next_call"]["tool"] == "open"
    assert data["next_call"]["arguments"]["destination"] == {"window": "TextEdit::notes.txt"}
    core.close()


def test_receipt_says_when_a_paste_changed_nothing():
    world = World("Finder", raw_page("Work", [el(0, "image", "notes.txt", "AXImage", [0.3, 0.2, 0.1, 0.1])]))
    core, _adapter, surface = make(world, app_lister=lambda: [{"app": "Finder", "windows": ["Work"]}])
    core.snapshot(surface)
    out = core.act({"op": "key", "chord": "CMD+V"}, detail="compact")
    assert "error" not in out, out
    assert "nothing was pasted" in out["data"]["paste_effect"]
    assert "move_files" in out["data"]["paste_effect"]
    core.close()


# ---- 8. ref-to-ref drag ------------------------------------------------------------------------------


def test_ref_to_ref_drag_dispatches_a_bound_coordinate_drag_without_a_screenshot():
    page = raw_page("Work", [
        el(0, "image", "a.txt", "AXImage", [0.1, 0.1, 0.1, 0.1]),
        el(1, "image", "Docs", "AXImage", [0.5, 0.1, 0.1, 0.1]),
    ])
    world = World("Finder", page)
    policy = dataclasses.replace(SafetyPolicy.default(), allow_desktop_click_at=True)
    core, _adapter, surface = make(world, policy=policy)
    core.snapshot(surface)
    out = core.act({"op": "drag", "ref": ref(core, surface, "ax0"), "to_ref": ref(core, surface, "ax1")}, detail="compact")
    assert "error" not in out, out
    drag, node = next((a, n) for a, n in world.actions if a.get("op") == "drag")
    assert node == "ax0"
    assert (drag["x"], drag["y"], drag["to_x"], drag["to_y"]) == pytest.approx((120.0, 90.0, 440.0, 90.0))
    assert drag["_coordinate_frame"]["window_id"] == 7 and drag["_coordinate_frame"]["pid"] == 42
    core.close()


def test_label_less_offscreen_rows_keep_read_rows_and_never_scroll():
    from grounder.records import Cell, Collection, Row
    from grounder_tool.server.find_text import _row_match
    from grounder_tool.server.refs import SurfaceState

    collection = Collection(id="rows", kind="list", label="Sidebar", rows=[
        Row(key="row-1", cells=[Cell(column="sidebar", text="")]),
        Row(key="Sound@2", cells=[Cell(column="sidebar", text="Sound")]),
    ])
    state = SurfaceState("ax-1", "ax", "desktop.window")
    separator = _row_match(state, {"rows": "Sidebar"}, {"rows": "C1"}, {}, (1.0, collection, collection.rows[0]), "x")
    labelled = _row_match(state, {"rows": "Sidebar"}, {"rows": "C1"}, {}, (1.0, collection, collection.rows[1]), "Sound")
    assert separator["call"]["tool"] == "read_rows"
    assert labelled["call"]["arguments"]["action"] == {"op": "select", "ref": "Sound@2", "collection": "C1"}


def test_ensure_row_visible_does_not_scroll_for_a_gap_inside_the_realized_slice():
    rows = [{"actions": [0], "cells": [{"column": "s", "text": "A", "ref": 0, "state": {}}], "key": "A@1"},
            {"actions": [], "cells": [{"column": "s", "text": "", "state": {}}], "key": "row-2"},
            {"actions": [1], "cells": [{"column": "s", "text": "C", "ref": 1, "state": {}}], "key": "C@3"}]
    world = World("System Settings", raw_page("General", [
        el(0, "other", "A", "AXRow", [0.01, 0.1, 0.25, 0.05], collection_row=True),
        el(1, "other", "C", "AXRow", [0.01, 0.2, 0.25, 0.05], collection_row=True),
    ], [{"id": "mac-1", "kind": "list", "label": "Sidebar", "columns": [{"id": "s", "label": "s"}],
         "coverage": {"complete": True, "seen": 3, "total": 3}, "rows": rows}]))
    adapter = AXAdapter(opener=lambda app: None, dumper=world.dump, action_runner=world.run, open_timeout=0.1)
    surface = adapter.open_target("app", "System Settings")
    adapter.snapshot(surface)
    assert adapter.ensure_row_visible(surface, "Sidebar", 2) is False
    assert dispatched_ops(world) == []
    adapter.close()
