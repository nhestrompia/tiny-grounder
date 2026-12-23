"""Windows 11 menus and popups: classic-menu fallthrough, popup ref stability, wait steps, COM-error modals, find k."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any

import pytest

from grounder.records import Element
from grounder_tool.server import uia
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.core import GrounderCore, expand_wait_step
from grounder_tool.server.mcp_app import forgive_act_shape
from grounder_tool.server.refs import SurfaceState, commit_page
from tests.test_server_action_batch import BatchDesktopAdapter, make_page, observe_ref


# ---- 1. compact menu -> "Show more options" -> classic menu ------------------------------------------


class _MenuItem:
    def __init__(self, label: str, top: int, *, submenu: bool = False) -> None:
        self.label = label
        self.element_info = SimpleNamespace(name=label, has_submenu=submenu, enabled=True)
        self._top = top

    def window_text(self) -> str:
        return self.label

    def rectangle(self):
        return SimpleNamespace(left=10, top=self._top, right=200, bottom=self._top + 20)

    def parent(self):
        raise RuntimeError("top-level item")


class _ShellMenus:
    """Explorer-like menu state: a compact menu whose "Show more options" swaps in the classic menu."""

    def __init__(self) -> None:
        self.level = "compact"
        self.opened: list[str] = []
        self.activated: list[str] = []
        self.compact = [_MenuItem("Open", 10), _MenuItem("Cut", 30), _MenuItem("Show more options", 50)]
        self.classic = [_MenuItem("Open", 10), _MenuItem("Send to", 30, submenu=True), _MenuItem("Properties", 50)]
        self.send_to = [_MenuItem("Desktop (create shortcut)", 70), _MenuItem("Mail recipient", 90)]

    def owners(self, _window: Any) -> list[str]:
        if self.level == "compact":
            return ["compact"]
        if self.level == "classic":
            return ["classic"]
        return ["classic", "send_to"]

    def items(self, owner: Any) -> list[_MenuItem]:
        return {"compact": self.compact, "classic": self.classic, "send_to": self.send_to}.get(owner, [])

    def open_item(self, item: _MenuItem) -> None:
        self.opened.append(item.label)
        if item.label == "Show more options":
            self.level = "classic"
        elif item.label == "Send to":
            self.level = "send_to"

    def activate(self, _window: Any, item: _MenuItem) -> dict[str, Any]:
        self.activated.append(item.label)
        return {"method": "SendInput menuitem click"}


@pytest.fixture
def shell_menus(monkeypatch):
    menus = _ShellMenus()
    monkeypatch.setattr(uia, "_control_center", lambda _control: (10, 10))
    monkeypatch.setattr(uia, "_dismiss_open_context_menu", lambda _window: True)
    monkeypatch.setattr(uia, "_menu_owner_windows", menus.owners)
    monkeypatch.setattr(uia, "_menu_items", menus.items)
    monkeypatch.setattr(uia, "_open_menu_item", menus.open_item)
    monkeypatch.setattr(uia, "_activate_leaf_menu_item", menus.activate)
    monkeypatch.setattr(uia, "_send_key_sequence", lambda *_args, **_kwargs: None)
    monkeypatch.setitem(sys.modules, "pywinauto", SimpleNamespace(mouse=SimpleNamespace(right_click=lambda **_kwargs: None)))
    return menus


def test_explicit_show_more_options_path_continues_in_the_classic_menu(shell_menus):
    out = uia._perform_uia_context_menu(object(), object(), ["Show more options", "Send to", "Desktop (create shortcut)"])
    assert shell_menus.opened == ["Show more options", "Send to"]
    assert shell_menus.activated == ["Desktop (create shortcut)"]
    assert out["method"].startswith("right-click context menu")


def test_classic_only_verb_opens_show_more_options_implicitly(shell_menus):
    out = uia._perform_uia_context_menu(object(), object(), ["Send to", "Desktop (create shortcut)"])
    assert shell_menus.opened == ["Show more options", "Send to"]
    assert shell_menus.activated == ["Desktop (create shortcut)"]
    assert out["classic_menu"] is True


def test_compact_menu_verb_does_not_open_the_classic_menu(shell_menus):
    uia._perform_uia_context_menu(object(), object(), ["Cut"])
    assert shell_menus.opened == []
    assert shell_menus.activated == ["Cut"]


def test_missing_segment_lists_the_open_menu_items(shell_menus):
    with pytest.raises(AdapterError) as caught:
        uia._perform_uia_context_menu(object(), object(), ["Send to", "Fax recipient"])
    exc = caught.value
    assert exc.code == "not_found"
    assert "'Fax recipient' was not found after 'Send to'" in exc.detail
    assert "'Desktop (create shortcut)'" in exc.detail
    names = [entry["name"] for entry in exc.recovery["menu_items"]]
    assert names[:3] == ["Open", "Send to", "Properties"]
    assert "Desktop (create shortcut)" in names


def test_missing_segment_without_more_options_lists_the_compact_menu(shell_menus):
    shell_menus.compact = shell_menus.compact[:2]
    with pytest.raises(AdapterError) as caught:
        uia._perform_uia_context_menu(object(), object(), ["Rename"])
    assert [entry["name"] for entry in caught.value.recovery["menu_items"]] == ["Open", "Cut"]
    assert shell_menus.opened == []


def test_core_error_carries_adapter_menu_items_instead_of_a_snapshot_hint():
    page = make_page([Element(0, "listitem", "Projects", node_id="n1", source="uia")])
    adapter = BatchDesktopAdapter({"s-1": page})
    adapter.name = "uia"
    adapter.capabilities = dict(adapter.capabilities, context_menu=True)
    adapter.dispatch_error = AdapterError(
        "not_found", "context-menu item 'Send to' was not found after ''",
        recovery={"menu_items": [{"name": "Open"}, {"name": "Show more options"}]},
    )
    core = GrounderCore(adapter)
    try:
        ref = observe_ref(core, "s-1", "n1")
        out = core.act({"op": "context_menu", "ref": ref, "path": ["Send to"]})
        recovery = out["error"]["recovery"]
        assert recovery["menu_items"] == [{"name": "Open"}, {"name": "Show more options"}]
        assert "next_call" not in recovery
    finally:
        core.close()


# ---- 2. popup ref stability -------------------------------------------------------------------------


def _window_state() -> SurfaceState:
    state = SurfaceState("uia-1", "uia", "desktop.window")
    commit_page(state, make_page([
        Element(0, "button", "More options", node_id="uia-hmore", source="uia"),
        Element(1, "listitem", "example.txt", node_id="uia-hrow", source="uia"),
    ]))
    return state


def test_popup_opening_and_closing_keeps_the_window_revision():
    state = _window_state()
    revision = state.revision
    with_menu = make_page([
        Element(0, "button", "More options", node_id="uia-hmore", source="uia"),
        Element(1, "menu", "Popup", node_id="uia-hpopup", source="uia"),
        Element(2, "menuitem", "Restore", context="Popup", node_id="uia-hrestore", source="uia", focused=True),
        Element(3, "listitem", "example.txt", node_id="uia-hrow", source="uia"),
    ])
    commit_page(state, with_menu)
    assert state.revision == revision
    assert state.page is with_menu  # the popup items are still committed and addressable
    commit_page(state, make_page([
        Element(0, "button", "More options", node_id="uia-hmore", source="uia"),
        Element(1, "listitem", "example.txt", node_id="uia-hrow", source="uia"),
    ]))
    assert state.revision == revision


def test_window_content_change_still_bumps_the_revision():
    state = _window_state()
    revision = state.revision
    commit_page(state, make_page([Element(0, "button", "More options", node_id="uia-hmore", source="uia")]))
    assert state.revision == revision + 1


def test_popup_rule_is_uia_only():
    state = SurfaceState("ax-1", "ax", "desktop.window")
    commit_page(state, make_page([Element(0, "button", "OK", node_id="n1", source="ax")]))
    revision = state.revision
    commit_page(state, make_page([
        Element(0, "button", "OK", node_id="n1", source="ax"),
        Element(1, "menuitem", "Copy", context="Popup", node_id="n2", source="ax"),
    ]))
    assert state.revision == revision + 1


def test_popup_window_classification():
    assert uia.uia_is_popup_window("#32768")
    assert uia.uia_is_popup_window("Microsoft.UI.Content.PopupWindowSiteBridge")
    assert uia.uia_is_popup_window("Xaml_WindowedPopupClass")
    assert uia.uia_is_popup_window("SomeHost", "PopupHost")
    assert not uia.uia_is_popup_window("CabinetWClass", "Recycle Bin - File Explorer")


class _PopupAdapter(BatchDesktopAdapter):
    """uia-1 is an Explorer window; uia-2 its PopupHost flyout, which closes when a button in it is clicked."""

    def __init__(self) -> None:
        super().__init__({
            "uia-1": make_page([Element(0, "listitem", "example.txt", node_id="row", source="uia")], title="Recycle Bin"),
            "uia-2": make_page([Element(0, "button", "Restore the selected items", node_id="restore", source="uia")], title="PopupHost"),
        })
        self.name = "uia"
        self.closed: set[str] = set()

        def close_popup(surface, action, _node_id):
            if surface == "uia-2" and action.get("op") == "click":
                self.pages.pop("uia-2", None)
                self.closed.add("uia-2")

        self.effect = close_popup

    def extract(self, surface):
        if surface in self.closed:
            raise AdapterError("unavailable", f"UIA surface {surface!r} closed during or after the action")
        return super().extract(surface)

    def list_surfaces(self):
        return [item for item in super().list_surfaces() if item["id"] not in self.closed]

    def surface_alive(self, surface):
        return surface not in self.closed

    def popup_owner_for(self, surface):
        return "uia-1" if surface == "uia-2" else None


def test_batch_continues_on_the_owner_after_its_popup_closes():
    adapter = _PopupAdapter()
    core = GrounderCore(adapter)
    try:
        core.observe("uia-1")
        ref = observe_ref(core, "uia-2", "restore")
        out = core.act([{"op": "click", "ref": ref}, {"op": "key", "chord": "F5"}])
        assert "error" not in out, out
        assert out["data"].get("stopped_at") is None, out
        assert [item["surface"] for item in adapter.dispatched] == ["uia-2", "uia-1"]
        assert "final_extraction_error" not in out["data"]
    finally:
        core.close()


def test_closed_popup_id_resolves_to_its_owner_window():
    adapter = _PopupAdapter()
    core = GrounderCore(adapter)
    try:
        owner_revision = core.observe("uia-1")["revision"]
        ref = observe_ref(core, "uia-2", "restore")
        assert "error" not in core.act({"op": "click", "ref": ref})
        out = core.snapshot("uia-2")
        assert "error" not in out, out
        assert out["surface"] == "uia-1"
        assert out["revision"] == owner_revision
    finally:
        core.close()


def test_adapter_records_popup_owner_by_owner_handle_or_last_active_window():
    adapter = object.__new__(uia.UIAutomationAdapter)
    adapter._surfaces = {}
    window = {"id": "uia-10", "handle": 10, "pid": 7, "class_name": "CabinetWClass", "title": "Docs", "active": True, "owner_handle": 0}
    desktop = {"id": "uia-20", "handle": 20, "pid": 7, "class_name": "Progman", "title": "Program Manager", "active": False, "owner_handle": 0}
    adapter._note_popup_owners([window, desktop])
    owned = {"id": "uia-30", "handle": 30, "pid": 7, "class_name": "Xaml_WindowedPopupClass", "title": "PopupHost", "active": True, "owner_handle": 20}
    unowned = {"id": "uia-40", "handle": 40, "pid": 7, "class_name": "Microsoft.UI.Content.PopupWindowSiteBridge", "title": "PopupHost", "active": False, "owner_handle": 0}
    adapter._note_popup_owners([dict(window, active=False), desktop, owned, unowned])
    assert adapter._popup_owners == {"uia-30": "uia-20", "uia-40": "uia-10"}
    adapter._surface_handle_alive = lambda _surface: True
    assert adapter.popup_owner_for("uia-40") == "uia-10"
    assert adapter.popup_owner_for("uia-10") is None


def test_key_input_goes_to_an_open_popup_without_activating_the_owner(monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(uia, "_foreground_owned_popup", lambda _window: (99, (0, 0, 100, 100)))
    monkeypatch.setattr(uia, "activate_uia_window", lambda _window: pytest.fail("owner activation dismisses the popup"))
    monkeypatch.setattr(uia, "_send_key_sequence", lambda _target, keys, **_kwargs: sent.append(keys))
    window = SimpleNamespace(class_name=lambda: "CabinetWClass")
    out = uia.perform_uia_action(window, None, {"op": "key", "chord": "DOWN"}, None)
    assert out == {"method": "SendInput", "popup_input": True}
    assert sent == [uia.uia_key_sequence("DOWN")]


def test_click_on_popup_item_skips_owner_activation(monkeypatch):
    monkeypatch.setattr(uia, "_control_lives_in_popup", lambda _control: False)
    monkeypatch.setattr(uia, "_foreground_owned_popup", lambda _window: (99, (500, 100, 800, 400)))
    monkeypatch.setattr(uia, "activate_uia_window", lambda _window: pytest.fail("owner activation dismisses the popup"))
    clicked: list[bool] = []
    control = SimpleNamespace(
        rectangle=lambda: SimpleNamespace(left=560, top=140, right=780, bottom=170),
        click_input=lambda: clicked.append(True),
    )
    assert uia._input_click_control(control, object()) == {"method": "SendInput element click"}
    assert clicked == [True]


def test_click_outside_the_popup_still_activates_the_owner(monkeypatch):
    activated: list[Any] = []
    monkeypatch.setattr(uia, "_control_lives_in_popup", lambda _control: False)
    monkeypatch.setattr(uia, "_foreground_owned_popup", lambda _window: (99, (500, 100, 800, 400)))
    monkeypatch.setattr(uia, "activate_uia_window", lambda window: activated.append(window))
    control = SimpleNamespace(
        rectangle=lambda: SimpleNamespace(left=10, top=10, right=50, bottom=30),
        click_input=lambda: None,
    )
    window = object()
    uia._input_click_control(control, window)
    assert activated == [window]


# ---- 3. wait as an act step ---------------------------------------------------------------------------


def test_wait_shorthand_expands_and_is_capped():
    assert expand_wait_step({"wait": 1.5}) == {"op": "wait", "ms": 1500}
    assert expand_wait_step({"wait": 30}) == {"op": "wait", "ms": 5000}
    assert expand_wait_step({"wait": "2s"}) == {"op": "wait", "ms": 2000}
    assert expand_wait_step({"wait": "Saved", "gone": True}) == {"op": "wait", "text": "Saved", "gone": True, "timeout_ms": 5000}
    assert expand_wait_step({"op": "click", "ref": "u00:001"}) == {"op": "click", "ref": "u00:001"}
    assert expand_wait_step({"wait": True}) == {"wait": True}


def test_bare_wait_tool_arguments_are_repacked_as_an_action():
    assert forgive_act_shape({"wait": 1}) == {"action": {"wait": 1}, "actions": None}


def test_wait_step_runs_inside_a_batch(monkeypatch):
    import time as time_module

    slept: list[float] = []
    monkeypatch.setattr(time_module, "sleep", lambda seconds: slept.append(seconds))
    page = make_page([Element(0, "button", "Options", node_id="n1", source="uia")])
    adapter = BatchDesktopAdapter({"s-1": page})
    adapter.name = "uia"
    core = GrounderCore(adapter)
    try:
        ref = observe_ref(core, "s-1", "n1")
        out = core.act([{"op": "click", "ref": ref}, {"wait": 9}])
        assert "error" not in out, out
        assert out["data"]["steps"][-1]["op"] == "wait"
        assert 5.0 in slept and 9.0 not in slept
        single = core.act({"wait": 0.25})
        assert "error" not in single, single
        assert 0.25 in slept
    finally:
        core.close()


def test_windows_act_description_teaches_wait_as_a_step():
    from grounder_tool.server.mcp_app import WINDOWS_DESKTOP_ACTION_DESCRIPTION

    assert '{"wait":1}' in WINDOWS_DESKTOP_ACTION_DESCRIPTION
    assert "Wait:" not in WINDOWS_DESKTOP_ACTION_DESCRIPTION


# ---- 4. COM error while a modal opens ----------------------------------------------------------------


def test_com_error_with_a_new_dialog_counts_as_dispatched(monkeypatch):
    handles = iter([{1}, {1, 2}])
    monkeypatch.setattr(uia, "_process_window_handles", lambda _window: next(handles))
    monkeypatch.setitem(sys.modules, "win32gui", SimpleNamespace(GetWindowText=lambda _hwnd: "Warning"))
    before = uia._process_window_handles(object())
    error = AdapterError("action_failed", "(-2147220992, None, (None, None, None, 0, None))")
    out = uia._modal_opened_during_com_error(object(), before, error, "set_checked")
    assert out == {"method": "set_checked (provider error while a dialog opened)", "dispatched": True, "dialog_opened": "Warning"}


def test_com_error_without_a_dialog_stays_a_failure(monkeypatch):
    monkeypatch.setattr(uia, "_process_window_handles", lambda _window: {1})
    error = AdapterError("action_failed", "(-2147220992, None, (None, None, None, 0, None))")
    assert uia._modal_opened_during_com_error(object(), {1}, error, "set_checked") is None


def test_non_com_failure_is_never_tolerated(monkeypatch):
    monkeypatch.setattr(uia, "_process_window_handles", lambda _window: {1, 2})
    assert uia._modal_opened_during_com_error(object(), {1}, AdapterError("action_failed", "the target is disabled"), "click") is None


# ---- 5. find k is clamped -----------------------------------------------------------------------------


def test_find_text_clamps_k_to_twenty():
    page = make_page([Element(index, "listitem", f"example {index}.txt", node_id=f"n{index}", source="uia") for index in range(30)])
    adapter = BatchDesktopAdapter({"s-1": page})
    adapter.name = "uia"
    core = GrounderCore(adapter)
    try:
        out = core.find_text("example", surface="s-1", k=30)
        assert "error" not in out, out
        assert core.find_text("example", surface="s-1", k=0)["error"]["code"] == "invalid_argument"
    finally:
        core.close()
