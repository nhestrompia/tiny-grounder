"""Windows round-3 fixes, host-only with fakes: stale frame->core pins, no-progress wording and image
hash, two-stroke chords, non-native menubar walking, multi-click pixel frames, modal dialog disclosure
and the unsaved-document warning on done."""
from __future__ import annotations

import pytest

from grounder_tool.server import uia
from grounder_tool.server.adapter import AdapterError


def _record(handle, title, class_name, rect=(0, 0, 800, 600), **extra):
    return {"handle": handle, "title": title, "class_name": class_name, "rect": list(rect), "cloaked": 0, "ex_style": 0, "alpha": None, **extra}


# ---- 1. stale frame->core pin ---------------------------------------------------------------------


def test_cloaked_core_pinned_to_a_visible_frame_stays_listable_after_its_title_drifts():
    records = [
        _record(30, "Calculator", "ApplicationFrameWindow", (0, 0, 400, 600)),
        _record(31, "", "Windows.UI.Core.CoreWindow", (8, 30, 392, 592), cloaked=1),
    ]
    records[1]["title"] = "Calculator (suspended)"
    assert [r["handle"] for r in uia.uia_listable_windows(records)] == [30]
    assert [r["handle"] for r in uia.uia_listable_windows(records, {31: 30})] == [30, 31]
    # The pin vouches only through its own frame, and only while that frame is visible.
    assert [r["handle"] for r in uia.uia_listable_windows(records, {31: 99})] == [30]
    records[0]["cloaked"] = 2
    assert uia.uia_listable_windows(records, {31: 30}) == []


class _Wrapper:
    def __init__(self, handle):
        self.handle = handle


def _pinned_adapter(listed):
    adapter = object.__new__(uia.UIAutomationAdapter)
    adapter._surfaces = {"uia-100": {"id": "uia-100"}}
    adapter._surface_metadata = {100: {"handle": 100, "title": "Calculator", "class_name": "ApplicationFrameWindow"}}
    adapter._surface_replacements = {"uia-100": "uia-200"}
    adapter._window_wrappers = {}
    adapter._window_handles = lambda: list(listed)
    adapter._wrap_window_handle = _Wrapper
    adapter._wait_for_replacement_surface = lambda handle: None
    return adapter


def test_pin_to_a_core_that_is_alive_but_no_longer_listable_is_dropped_for_the_frame():
    adapter = _pinned_adapter([100])  # IsWindow(200) is unverifiable on the host -> "alive"
    assert adapter.canonical_surface("uia-100") == "uia-100"
    assert "uia-100" not in adapter._surface_replacements
    assert adapter._window_for("uia-100").handle == 100


def test_window_for_drops_a_stale_pin_even_when_canonicalisation_still_returned_it():
    adapter = _pinned_adapter([100])
    adapter.canonical_surface = lambda surface: "uia-200" if surface == "uia-100" else surface
    assert adapter._window_for("uia-100").handle == 100
    assert "uia-100" not in adapter._surface_replacements


def test_listed_core_keeps_its_pin_and_a_gone_frame_still_fails_closed():
    adapter = _pinned_adapter([100, 200])
    assert adapter.canonical_surface("uia-100") == "uia-200"
    assert adapter._window_for("uia-100").handle == 200
    gone = _pinned_adapter([])
    with pytest.raises(AdapterError):
        gone._window_for("uia-100")


def test_pinned_core_handles_feed_the_listing():
    adapter = _pinned_adapter([])
    assert adapter._pinned_core_handles() == {200: 100}


# ---- 3. multi-stroke chords -----------------------------------------------------------------------


def test_two_stroke_chord_is_one_key_sequence():
    assert uia.uia_key_strokes("ctrl+k ctrl+s") == ["ctrl+k", "ctrl+s"]
    assert uia.uia_key_strokes("CTRL + K") == ["CTRL+K"]
    assert uia.uia_key_strokes(" ") == [" "]
    assert uia.uia_key_sequence("ctrl+k ctrl+s") == uia.uia_key_sequence("CTRL+K") + uia.uia_key_sequence("CTRL+S")
    assert uia.uia_key_sequence("CTRL+K  CTRL+T") == "^k^t"
    assert uia.uia_key_sequence("CTRL + S") == "^s"


@pytest.mark.parametrize("chord", ["ctrl+k win+e", "ctrl+k alt+tab", "ctrl+k ctrl+", "a b c d e"])
def test_each_stroke_is_validated(chord):
    with pytest.raises(AdapterError):
        uia.uia_key_sequence(chord)


# ---- 4. keyboard menu walk for self-drawn menubars -----------------------------------------------


class _FakeMenus:
    """A keyboard-driven menubar: Alt focuses the bar, Right/Down move, Down/Right open, Enter fires."""

    def __init__(self, bar, *, alt_works=True):
        self.bar = bar  # [(name, [items or (name, [subitems])])]
        self.alt_works = alt_works
        self.stack: list[tuple[list, int]] = []
        self.sent: list[str] = []
        self.activated: str | None = None

    def _names(self, level):
        return [entry[0] if isinstance(entry, tuple) else entry for entry in level]

    def focused(self):
        if not self.stack:
            return "Editor"
        level, index = self.stack[-1]
        return self._names(level)[index]

    def send(self, keys):
        self.sent.append(keys)
        if keys in {"{VK_MENU}", "{F10}"}:
            if keys == "{F10}" or self.alt_works:
                self.stack = [(self.bar, 0)]
            return
        if keys.startswith("{ESC}"):
            self.stack = self.stack[: max(0, len(self.stack) - keys.count("{ESC}"))]
            return
        if not self.stack:
            return
        level, index = self.stack[-1]
        entry = level[index]
        if keys == "{RIGHT}":
            if len(self.stack) == 1:
                self.stack[-1] = (level, (index + 1) % len(level))
            elif isinstance(entry, tuple):
                self.stack.append((entry[1], 0))
        elif keys == "{DOWN}":
            if len(self.stack) == 1:
                self.stack.append((entry[1], 0))
            else:
                self.stack[-1] = (level, (index + 1) % len(level))
        elif keys == "{ENTER}":
            self.activated = self._names(level)[index]
            self.stack = []


def _walk(menus, path):
    return uia._keyboard_menu_walk(path, menus.send, menus.focused)


@pytest.fixture(autouse=False)
def no_sleep(monkeypatch):
    monkeypatch.setattr(uia.time, "sleep", lambda _s: None)


def test_keyboard_walk_reaches_a_nested_leaf_by_accessible_names(no_sleep):
    menus = _FakeMenus([
        ("File", ["New File", ("Preferences", ["Settings", "Keyboard Shortcuts", "Theme"]), "Exit"]),
        ("Edit", ["Undo"]),
    ])
    out = _walk(menus, ["File", "Preferences", "Keyboard Shortcuts..."])
    assert out == {"method": "keyboard menubar", "walked": ["File", "Preferences", "Keyboard Shortcuts..."]}
    assert menus.activated == "Keyboard Shortcuts"


def test_keyboard_walk_moves_along_the_bar_and_falls_back_to_f10(no_sleep):
    menus = _FakeMenus([("Media", ["Open"]), ("Tools", ["Effects", "Preferences"])], alt_works=False)
    assert _walk(menus, ["Tools", "Preferences"])["walked"] == ["Tools", "Preferences"]
    assert menus.activated == "Preferences"
    assert "{F10}" in menus.sent


def test_keyboard_walk_reports_the_items_of_the_level_that_lacks_a_segment(no_sleep):
    menus = _FakeMenus([("File", ["New", "Save"]), ("Edit", ["Undo"])])
    out = _walk(menus, ["File", "Export"])
    assert out["missing"] == "Export" and out["seen"] == ["New", "Save"] and out["walked"] == ["File"]
    assert menus.stack == [] and menus.activated is None


def test_keyboard_walk_stops_when_focus_is_unreadable(no_sleep):
    sent = []
    out = uia._keyboard_menu_walk(["File", "Save"], sent.append, lambda: "")
    assert out["missing"] == "File"
    assert len(sent) < 20


def test_menu_op_falls_back_to_the_keyboard_walk_and_names_missing_items(monkeypatch, no_sleep):
    menus = _FakeMenus([("File", ["New", "Save"])])
    monkeypatch.setattr(uia, "_find_menu_item", lambda *a, **k: None)
    monkeypatch.setattr(uia, "_window_handle", lambda _w: 7)
    monkeypatch.setattr(uia, "foreground_window_handle", lambda: 7)
    monkeypatch.setattr(uia, "_send_key_sequence", lambda _t, keys, **_k: menus.send(keys))
    monkeypatch.setattr(uia, "_focused_uia_control", lambda: object())
    monkeypatch.setattr(uia, "_control_label", lambda _c: menus.focused())
    monkeypatch.setattr(uia, "_focused_editor_receipt", lambda: {})
    assert uia._perform_uia_menu(object(), ["File", "Save"]) == {"method": "keyboard menubar", "menu_walk": "keyboard", "path": ["File", "Save"]}
    with pytest.raises(AdapterError, match="items there: New, Save"):
        uia._perform_uia_menu(object(), ["File", "Export"])


# ---- 5. several click_at per screenshot -----------------------------------------------------------


def _click_core(unchanged):
    from grounder.records import Element, Page
    from grounder_tool.server.core import GrounderCore
    from grounder_tool.server.safety import SafetyPolicy

    page = Page("p", "uia://Fixture", "", "Fixture", [800, 600], [800, 600], [Element(0, "button", "Go", node_id="n1", source="uia")], "en", [])

    class Adapter:
        name = "uia"
        capabilities = {"click": True, "extract": True}
        capability_notes = {}

        def list_surfaces(self):
            return [{"id": "uia-fixture", "kind": "desktop.window", "title": "Fixture", "active": True}]

        def extract(self, _surface):
            return page

        def dispatch(self, surface, spec, node_id=None):
            return {"before": {}, "after": {}}

        def screenshot_frame_unchanged(self, _surface, _frame):
            return unchanged[0]

        def close(self):
            pass

    adapter = Adapter()
    core = GrounderCore(adapter)
    core.safety_policy = SafetyPolicy(allow_desktop_click_at=True)
    state = core._state("uia-fixture")
    core._extract(state)
    state.image_revision = state.revision
    state.image_frame = {
        "scope": "window", "_action_image_coordinates": True, "_action_image_size": [500, 350],
        "_action_image_scale": [0.5, 0.5], "viewport": [1000, 700], "window_bounds": [0, 0, 1000, 700],
        "capture_offset": [0, 0], "window_id": 9, "pid": 5,
    }
    return core, adapter, state


def test_several_click_at_steps_reuse_one_screenshot_while_the_window_is_unchanged():
    unchanged = [True]
    core, adapter, state = _click_core(unchanged)
    try:
        for x in (10, 120, 240):
            core._validate_desktop_click_at(state, state.revision, {"op": "click_at", "x": x, "y": 20})
            core._dispatch_with_failure_accounting(state, adapter, {"op": "click_at"}, None, None)
        unchanged[0] = False  # the window moved or resized: the pixels no longer map
        from grounder_tool.server.errors import ServerError

        with pytest.raises(ServerError, match="current screenshot"):
            core._validate_desktop_click_at(state, state.revision, {"op": "click_at", "x": 10, "y": 20})
    finally:
        core.close()


def test_click_at_outside_the_screenshot_names_the_screenshot_size():
    from grounder_tool.server.errors import ServerError

    core, _adapter, state = _click_core([True])
    try:
        with pytest.raises(ServerError) as excinfo:
            core._validate_desktop_click_at(state, state.revision, {"op": "click_at", "x": 900, "y": 20})
        assert excinfo.value.code == "invalid_bounds"
        assert "500x350 pixels" in excinfo.value.detail and "not screen coordinates" in excinfo.value.detail
    finally:
        core.close()


# ---- 6. modal dialogs -----------------------------------------------------------------------------


class _Facts:
    def __init__(self, windows):
        self.windows = windows

    def pid(self, h):
        return self.windows[h]["pid"]

    def owner_of(self, h):
        return self.windows[h].get("owner", 0)

    def enabled(self, h):
        return self.windows[h].get("enabled", True)

    def visible(self, h):
        return self.windows[h].get("visible", True)

    def class_name(self, h):
        return self.windows[h].get("class", "QWidget")

    def title(self, h):
        return self.windows[h].get("title", "")


def test_owned_or_blocking_same_process_dialog_is_the_modal():
    facts = _Facts({
        1: {"pid": 5, "enabled": False},
        2: {"pid": 5, "title": "Select Directory"},
        3: {"pid": 9, "owner": 1, "title": "Open"},
        4: {"pid": 5, "class": "#32768"},
        6: {"pid": 6, "title": "Other app"},
    })
    assert uia.uia_owned_modal_handle(1, 2, facts) == 2  # same process, owner disabled
    assert uia.uia_owned_modal_handle(1, 3, facts) == 3  # explicitly owned
    assert uia.uia_owned_modal_handle(1, 4, facts) is None  # a popup menu is not a dialog
    assert uia.uia_owned_modal_handle(1, 6, facts) is None
    assert uia.uia_owned_modal_handle(1, 1, facts) is None
    facts.windows[1]["enabled"] = True
    assert uia.uia_owned_modal_handle(1, 2, facts) is None  # an independent same-process window
    assert uia.uia_owned_modal_handle(1, 3, facts) is None  # a modeless owned window


def test_key_without_ref_goes_to_the_blocking_dialog(monkeypatch):
    sent = []

    class Window:
        def class_name(self):
            return "Qt5QWindowIcon"

    monkeypatch.setattr(uia, "_foreground_owned_popup", lambda _w: None)
    monkeypatch.setattr(uia, "_foreground_owned_modal", lambda _w: (77, "Select Directory"))
    monkeypatch.setattr(uia, "_send_key_sequence", lambda _t, keys, **_k: sent.append(keys))
    out = uia.perform_uia_action(Window(), None, {"op": "key", "chord": "ENTER"})
    assert out["modal_input"] == {"surface": "uia-77", "title": "Select Directory"}
    assert sent == ["{ENTER}"]


def test_windows_opened_discloses_a_modal_the_listing_missed():
    from grounder.records import Element, Page
    from grounder_tool.server.core import GrounderCore

    page = Page("p", "uia://VLC", "", "Preferences", [800, 600], [800, 600], [Element(0, "button", "Browse...", node_id="n1", source="uia")], "en", [])

    class Adapter:
        name = "uia"
        capabilities = {"click": True, "extract": True}
        capability_notes = {}
        _surfaces = {"uia-1": {"pid": 5, "handle": 1}}

        def list_surfaces(self):
            return [{"id": "uia-1", "kind": "desktop.window", "title": "Preferences", "active": True}]

        def extract(self, _surface):
            return page

        def modal_dialog_for(self, surface):
            return {"surface": "uia-77", "title": "Select Directory", "modal": True, "buttons": ["Select Folder", "Cancel"]}

        def close(self):
            pass

    core = GrounderCore(Adapter())
    try:
        core._extract(core._state("uia-1"))
        opened = core.windows_opened_since({"uia-1"}, parent_surface="uia-1")
        assert opened == [{"surface": "uia-77", "title": "Select Directory", "modal": True, "buttons": ["Select Folder", "Cancel"]}]
        assert core.windows_opened_since({"uia-1", "uia-77"}, parent_surface="uia-1") == []
    finally:
        core.close()


# ---- 7. unsaved document on done ------------------------------------------------------------------


@pytest.mark.parametrize("title, unsaved", [
    ("*notes.txt - Notepad", True),
    ("notes.txt* - Editor", False),
    ("Report.docx*", True),
    ("● settings.json - Visual Studio Code", True),
    ("report.odt (Modified) - Writer", True),
    ("[Modified] sheet.ods", True),
    ("notes - Modified", True),
    ("Modified files - File Explorer", False),
    ("Calculator", False),
    ("", False),
])
def test_unsaved_title_markers(title, unsaved):
    from grounder_tool.server.core import uia_title_marks_unsaved

    assert uia_title_marks_unsaved(title) is unsaved


def _done_core(title, elements=()):
    from grounder.records import Element, Page
    from grounder_tool.server.core import GrounderCore

    page = Page("p", "uia://Doc", "", title, [800, 600], [800, 600], [Element(0, "button", "OK", node_id="n1", source="uia"), *elements], "en", [])

    class Adapter(uia.DesktopAdapter):
        name = "uia"
        capabilities = {"click": True, "extract": True}
        capability_notes = {}

        def list_surfaces(self):
            return [{"id": "uia-1", "kind": "desktop.window", "title": title, "active": True}]

        def surfaces(self):
            return self.list_surfaces()

        def extract(self, _surface):
            return page

        def snapshot(self, _surface):
            return page

        def act(self, *_a, **_k):
            return {}

        def open_target(self, *_a, **_k):
            return "uia-1"

        def crop_bounds(self, *_a):
            return None

        def close(self):
            pass

    core = GrounderCore(Adapter())
    core._extract(core._state("uia-1"))
    return core


def test_done_warns_once_about_an_unsaved_document():
    core = _done_core("● heading.docx - Writer")
    try:
        first = core.done({"completed": True})
        assert first["data"]["acknowledged"] is False
        assert first["data"]["check"]["issues"][0]["kind"] == "dirty_document"
        second = core.done({"completed": True})
        assert second["data"]["acknowledged"] is True
    finally:
        core.close()


def test_done_reads_a_document_modified_status_indicator():
    from grounder.records import Element

    core = _done_core("heading.docx - Writer", [Element(1, "button", "The document has been modified. Click to save the document.", node_id="n2", source="uia")])
    try:
        first = core.done({"completed": True})
        assert first["data"]["check"]["issues"][0]["kind"] == "dirty_document"
    finally:
        core.close()
    clean = _done_core("heading.docx - Writer")
    try:
        assert clean.done({"completed": True})["data"]["acknowledged"] is True
    finally:
        clean.close()


def test_checked_done_keeps_desktop_blockers_over_mcp():
    import asyncio
    import json

    from grounder.records import Element
    from grounder_tool.server.mcp_app import build_mcp

    core = _done_core("● heading.docx - Writer", [
        Element(1, "button", "Save", node_id="save", source="uia"),
        Element(2, "button", "Discard", node_id="discard", source="uia"),
    ])
    core._last_unapplied_mutations = ["edit did not reach the document"]
    mcp, pool = build_mcp(core)

    def finish():
        response = asyncio.run(mcp.call_tool("done", {"result": {"completed": True}, "check": True}))
        blocks = response[0] if isinstance(response, tuple) else response
        return json.loads(blocks[0].text)["data"]

    try:
        first = finish()
        assert first["acknowledged"] is False
        assert core.done_result is None
        assert first["check"]["desktop"] is True
        assert [issue["kind"] for issue in first["check"]["issues"]] == [
            "dirty_document", "modal_open", "mutation_not_applied",
        ]
        second = finish()
        assert second["acknowledged"] is True
        assert second["check"]["enforced"] is False
        assert second["check"]["issues"] == first["check"]["issues"]
    finally:
        pool.shutdown()
        core.close()


@pytest.mark.parametrize("check", [False, True])
def test_done_preserves_duplicate_and_desktop_issues_together(check):
    core = _done_core("*Draft")
    try:
        core._evidence_index.add_envelope("read_rows", {
            "coverage": {"seen": 2, "total": 2, "complete": True},
            "rows": [["Alpha"], ["Alpha"]],
            "duplicate_rows": [[0, 1]],
        })
        result = core.done({"answered": ["Alpha", "Alpha"]}, check=check)["data"]
        assert result["acknowledged"] is False
        assert {issue["kind"] for issue in result["check"]["issues"]} == {
            "dirty_document", "duplicate_answer_items",
        }
    finally:
        core.close()
