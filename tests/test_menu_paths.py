from __future__ import annotations

from typing import Any

from grounder.records import Element
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.uia_text_blocks import compact_uia_text_blocks
from tests.test_server_action_batch import BatchDesktopAdapter, make_page, observe_ref


def test_context_menu_receipt_lists_items_and_reuses_passed_ref():
    data: dict[str, Any] = {}
    ref = "u00:004"
    GrounderCore._add_outcome_receipts(
        data,
        {"menu_items": [
            {"name": "Properties", "enabled": False},
            {"name": "New", "has_submenu": True},
            {"name": "Open"},
        ]},
        {"op": "context_menu", "ref": ref},
        None,
    )
    assert data["next_call"] == {
        "tool": "act", "arguments": {"action": {"op": "context_menu", "ref": ref, "path": ["New"]}},
    }
    envelope, block = compact_uia_text_blocks({"surface": "uia-test", "revision": 1, "kind": "act", "data": data})
    assert block.splitlines()[0] == "result: done"
    assert 'menu_items:\n"Properties" {"enabled":false}\n"New" {"submenu":true}\n"Open"' in block
    assert envelope["data"]["menu_items"] == "text_block"


def test_context_menu_adapter_collects_visible_top_level_items_in_screen_order(monkeypatch):
    import sys
    from types import SimpleNamespace

    from grounder_tool.server import uia

    class Item:
        def __init__(self, label, top, *, submenu=False, enabled=True):
            self.element_info = SimpleNamespace(name=label, has_submenu=submenu, enabled=enabled)
            self._label = label
            self._top = top

        def window_text(self):
            return self._label

        def rectangle(self):
            return SimpleNamespace(left=10, top=self._top, right=80, bottom=self._top + 18)

        def parent(self):
            raise RuntimeError("root menu item")

    items = [Item("Open", 30), Item("New", 10, submenu=True), Item("Disabled", 20, enabled=False), Item("", 40)]
    monkeypatch.setattr(uia, "_control_center", lambda _control: (10, 10))
    monkeypatch.setattr(uia, "_menu_owner_windows", lambda _window: [object()])
    monkeypatch.setattr(uia, "_menu_items", lambda _window: items)
    fake_pywinauto = SimpleNamespace(mouse=SimpleNamespace(right_click=lambda **_kwargs: None))
    monkeypatch.setitem(sys.modules, "pywinauto", fake_pywinauto)
    out = uia._perform_uia_context_menu(object(), object(), [])
    assert out["menu_items"] == [
        {"name": "New", "has_submenu": True},
        {"name": "Disabled", "enabled": False},
        {"name": "Open"},
    ]


def _uia_find_core(context: str, label: str = "Key") -> tuple[GrounderCore, BatchDesktopAdapter]:
    page = make_page([Element(0, "menuitem", label, context=context, node_id="n1", source="uia")])
    adapter = BatchDesktopAdapter({"s-1": page})
    adapter.name = "uia"
    return GrounderCore(adapter), adapter


def test_find_in_open_context_menu_offers_context_menu_path():
    core, _adapter = _uia_find_core("Context · New")
    core._last_context_menu_ref["s-1"] = "u00:004"
    try:
        found = core.find("s-1", "Key")
        assert found["data"]["next_call"] == {
            "tool": "act", "arguments": {"action": {"op": "context_menu", "ref": "u00:004", "path": ["New", "Key"]}},
        }
        assert "Context" not in str(found["data"].get("open", ""))
    finally:
        core.close()


def test_context_menu_act_tracks_its_original_ref_for_later_find():
    core, adapter = _uia_find_core("Context · New")
    adapter.capabilities["context_menu"] = True
    try:
        ref = core.find("s-1", "Key")["data"]["results"][0]["ref"]
        out = core.act({"op": "context_menu", "ref": ref})
        assert "error" not in out, out
        assert core._last_context_menu_ref["s-1"] == ref
        found = core.find("s-1", "Key")
        call = found["data"]["next_call"]
        assert call["arguments"]["action"]["ref"] == ref
    finally:
        core.close()


def test_find_in_menubar_offers_menu_path():
    core, _adapter = _uia_find_core("MenuBar · Edit · New", "String Value")
    try:
        found = core.find("s-1", "String Value")
        assert found["data"]["next_call"] == {
            "tool": "act", "arguments": {"action": {"op": "menu", "path": ["Edit", "New", "String Value"]}},
        }
        assert "Context" not in str(found["data"].get("open", ""))
    finally:
        core.close()


def test_other_action_clears_last_context_menu_ref():
    core, adapter = _uia_find_core("Context · New")
    try:
        core._last_context_menu_ref["s-1"] = "u00:004"
        ref = core.find("s-1", "Key")["data"]["results"][0]["ref"]
        out = core.act({"op": "click", "ref": ref})
        assert "error" not in out, out
        assert "s-1" not in core._last_context_menu_ref
    finally:
        core.close()


def test_context_menu_path_dismisses_existing_menu_before_reopen(monkeypatch):
    from grounder_tool.server import uia

    owner = object()
    open_state = {"open": True}
    sent: list[str] = []
    monkeypatch.setattr(uia, "_menu_owner_windows", lambda _window: [owner])
    monkeypatch.setattr(uia, "_menu_items", lambda _window: [object()] if open_state["open"] else [])

    def send(_window, sequence, **_kwargs):
        sent.append(sequence)
        open_state["open"] = False

    monkeypatch.setattr(uia, "_send_key_sequence", send)
    uia._dismiss_open_context_menu(object())
    assert sent == ["{ESC}"]


def test_leaf_menu_activation_reports_focused_inline_editor(monkeypatch):
    from grounder_tool.server import uia
    from grounder_tool.server import uia_focus

    class Item:
        def rectangle(self):
            return type("Rect", (), {"left": 0, "top": 0, "right": 0, "bottom": 0})()

    monkeypatch.setattr(uia, "_invoke_control", lambda *_args: {"method": "Invoke"})
    monkeypatch.setattr(uia_focus, "focused_uia_readback", lambda: {"role": "edit", "value": "New Key #1"})
    out = uia._activate_leaf_menu_item(object(), Item())
    assert out["focused_editor"] == {"role": "edit", "value": "New Key #1"}


def test_context_menu_path_then_ref_less_type_batch_dispatches_type_without_ref():
    page = make_page([Element(0, "treeitem", "Software", node_id="n1", source="uia")])
    adapter = BatchDesktopAdapter({"s-1": page})
    adapter.name = "uia"
    adapter.capabilities["context_menu"] = True
    core = GrounderCore(adapter)
    try:
        ref = core.find("s-1", "Software")["data"]["results"][0]["ref"]
        out = core.act([
            {"op": "context_menu", "ref": ref, "path": ["New", "Key"]},
            {"op": "type", "text": "TgProbeKey", "submit": True},
        ])
        assert "error" not in out, out
        dispatched = [item["action"] for item in adapter.dispatched]
        assert dispatched[0]["op"] == "context_menu"
        assert dispatched[1]["op"] == "type"
        assert dispatched[1]["text"] == "TgProbeKey"
        assert dispatched[1]["submit"] is True
        assert "ref" not in dispatched[1]
    finally:
        core.close()


def test_description_contains_batch_menu_path_guidance_within_growth_guard():
    from grounder_tool.server.mcp_app import WINDOWS_DESKTOP_ACTION_DESCRIPTION
    assert '"op":"context_menu","ref":"R","path":["New","Key"]' in WINDOWS_DESKTOP_ACTION_DESCRIPTION
    assert '"op":"menu","path":["Edit","New","Key"]' in WINDOWS_DESKTOP_ACTION_DESCRIPTION
    assert len(WINDOWS_DESKTOP_ACTION_DESCRIPTION) - 1324 <= 150


def test_menu_probe_embedded_guest_script_compiles_without_vm_access():
    from tools.winapps.probe_menu_path import GUEST_SOURCE

    compile(GUEST_SOURCE, "<probe_menu_path_guest>", "exec")


def test_uia_open_recovery_never_offers_context_menu_destination():
    from grounder_tool.server.snapshot_first import _corrected_open_call

    candidate = {"path": ["Registry Editor", "Context", "New", "Key"]}
    assert _corrected_open_call([candidate], uia=True) is None
    assert _corrected_open_call([candidate]) == {
        "tool": "open", "arguments": {"destination": "Registry Editor > Context > New > Key"},
    }



def test_find_submenu_item_drops_window_title_from_context_path():
    page = make_page([Element(0, "menuitem", "Key", context="Registry Editor · New", node_id="n1", source="uia")], title="Registry Editor")
    adapter = BatchDesktopAdapter({"s-1": page})
    adapter.name = "uia"
    core = GrounderCore(adapter)
    core._last_context_menu_ref["s-1"] = "u00:004"
    try:
        found = core.find("s-1", "Key")
        assert found["data"]["next_call"]["arguments"]["action"]["path"] == ["New", "Key"]
    finally:
        core.close()


def test_menu_bar_items_do_not_count_as_an_open_context_menu(monkeypatch):
    from grounder_tool.server import uia

    class Info:
        def __init__(self, control_type):
            self.control_type = control_type

    class Node:
        def __init__(self, control_type, parent=None):
            self.element_info = Info(control_type)
            self._parent = parent

        def parent(self):
            return self._parent

    bar = Node("MenuBar")
    window = object()
    monkeypatch.setattr(uia, "_menu_owner_windows", lambda _window: [window])
    monkeypatch.setattr(uia, "_menu_items", lambda _owner: [Node("MenuItem", bar), Node("MenuItem", bar)])
    sent = []
    monkeypatch.setattr(uia, "_send_key_sequence", lambda *args, **kwargs: sent.append(args))
    assert uia._dismiss_open_context_menu(window) is True
    assert sent == []
