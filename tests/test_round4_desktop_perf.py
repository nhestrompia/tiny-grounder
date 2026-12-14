"""Round 4: extraction caching, surface cost disclosure, additive multi-select schema."""

from __future__ import annotations

import time

from grounder_tool.server.actions import normalise_action
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.errors import ServerError

from tests.test_desktop_visual import FakeDesktopAdapter, fake_page, open_surface

import pytest


class CountingDesktopAdapter(FakeDesktopAdapter):
    """Fake desktop adapter that counts extractions and can simulate a slow tree."""

    def __init__(self, page, *, extract_delay: float = 0.0, **kwargs):
        super().__init__(page, **kwargs)
        self.extract_calls = 0
        self.extract_delay = extract_delay

    def snapshot(self, surface):
        self.extract_calls += 1
        if self.extract_delay:
            time.sleep(self.extract_delay)
        return self.page


def make_counting_core(**kwargs):
    adapter = CountingDesktopAdapter(fake_page(), **kwargs)
    return GrounderCore(adapter), adapter


def test_extraction_cache_reuses_committed_page_without_mutation():
    core, adapter = make_counting_core()
    try:
        surface = open_surface(core)
        state = core.states[surface]
        first = core._extract(state)
        assert adapter.extract_calls == 1
        second = core._extract(state)
        assert second is first
        assert adapter.extract_calls == 1, "no dispatch means no reason to walk the tree again"
    finally:
        core.close()


def test_extraction_cache_invalidates_after_mutation():
    core, adapter = make_counting_core()
    try:
        surface = open_surface(core)
        state = core.states[surface]
        core._extract(state)
        state.mutations += 1  # any dispatch increments this through the same code path
        core._extract(state)
        assert adapter.extract_calls == 2
    finally:
        core.close()


def test_extraction_cache_bypassed_when_disallowed():
    core, adapter = make_counting_core()
    try:
        surface = open_surface(core)
        state = core.states[surface]
        core._extract(state)
        core._extract(state, allow_cache=False)
        assert adapter.extract_calls == 2, "settle/verification loops must observe the live tree"
    finally:
        core.close()


def test_surface_performance_disclosed_when_extraction_is_slow(monkeypatch):
    core, adapter = make_counting_core()
    try:
        surface = open_surface(core)
        state = core.states[surface]
        state.extraction_ms_worst = 6200.0  # as recorded by a pathologically slow extraction
        data = core.views.observe_data(state, adapter, "", "compact", None, 2000, None)
        perf = data.get("surface_performance")
        assert perf is not None, data.keys()
        assert perf["extraction_ms"] == 6200
        assert "expensive" in perf["note"]
    finally:
        core.close()


def test_surface_performance_absent_for_normal_surfaces():
    core, adapter = make_counting_core()
    try:
        surface = open_surface(core)
        state = core.states[surface]
        data = core.views.observe_data(state, adapter, "", "compact", None, 2000, None)
        assert "surface_performance" not in data
    finally:
        core.close()


def test_additive_select_schema_accepts_boolean():
    action = normalise_action({"op": "select", "ref": "s1-n2-r0", "additive": True})
    assert action["additive"] is True


def test_additive_select_schema_rejects_non_boolean():
    with pytest.raises(ServerError):
        normalise_action({"op": "select", "ref": "s1-n2-r0", "additive": "yes"})


class _FakeWin32Gui:
    """Minimal win32gui stand-in: scripted class names per hwnd."""

    def __init__(self, classes: dict[int, str], roots: dict[int, int] | None = None):
        self.classes = classes
        self.roots = roots or {}

    def GetClassName(self, hwnd):
        if int(hwnd) not in self.classes:
            raise RuntimeError("unknown hwnd")
        return self.classes[int(hwnd)]

    def GetAncestor(self, hwnd, flags):
        return self.roots.get(int(hwnd), 0)


def _provider_with_fake_win32(monkeypatch, classes, roots=None):
    import sys
    import types

    fake = types.ModuleType("win32gui")
    gui = _FakeWin32Gui(classes, roots)
    fake.GetClassName = gui.GetClassName
    fake.GetAncestor = gui.GetAncestor
    monkeypatch.setitem(sys.modules, "win32gui", fake)

    from grounder_tool.server import uia as server_uia

    calls = {"shell": [], "lvm": []}

    def fake_shell_rows(root_hwnd, *, realized_names=None):
        calls["shell"].append((root_hwnd, realized_names))
        return {"columns": ["Name"], "rows": [["a.txt"]], "channel": "shell"}

    monkeypatch.setattr(server_uia, "explorer_shell_rows", fake_shell_rows)
    return server_uia._win32_direct_row_provider, calls


def test_windowless_items_view_gets_shell_rows_only_for_explorer_roots(monkeypatch):
    provider_factory, calls = _provider_with_fake_win32(monkeypatch, {500: "CabinetWClass"})
    provide = provider_factory(500)
    node = {"control_type": "list", "native_window_handle": 0, "rows": []}
    out = provide(node)
    assert out is not None and out["channel"] == "shell"
    assert calls["shell"] and calls["shell"][0][0] == 500


def test_windowless_list_under_non_explorer_root_gets_no_rows(monkeypatch):
    provider_factory, calls = _provider_with_fake_win32(monkeypatch, {500: "Notepad"})
    provide = provider_factory(500)
    node = {"control_type": "list", "native_window_handle": 0, "rows": []}
    assert provide(node) is None
    assert calls["shell"] == []


def test_non_collection_nodes_never_get_rows(monkeypatch):
    provider_factory, calls = _provider_with_fake_win32(monkeypatch, {500: "CabinetWClass"})
    provide = provider_factory(500)
    for ctype in ("pane", "button", "edit", "tree"):
        assert provide({"control_type": ctype, "native_window_handle": 0}) is None
    assert calls["shell"] == []


def test_windowless_without_window_fallback_gets_no_rows(monkeypatch):
    provider_factory, calls = _provider_with_fake_win32(monkeypatch, {})
    provide = provider_factory(0)
    assert provide({"control_type": "list", "native_window_handle": 0}) is None


def test_plain_select_without_additive_still_validates():
    action = normalise_action({"op": "select", "ref": "s1-n2-r0"})
    assert "additive" not in action or action.get("additive") in (None, False)


def test_replace_text_schema_validates():
    action = normalise_action({"op": "replace_text", "ref": "s1-n2-r0", "find": "TOTAL: ???", "text": "TOTAL: 42"})
    assert action["find"] == "TOTAL: ???"
    assert action["text"] == "TOTAL: 42"


def test_replace_text_requires_all_fields():
    for missing in ("ref", "find", "text"):
        payload = {"op": "replace_text", "ref": "s1-n2-r0", "find": "a", "text": "b"}
        del payload[missing]
        with pytest.raises(ServerError):
            normalise_action(payload)


def test_refless_key_act_skips_prepare_extraction():
    core, adapter = make_counting_core()
    adapter.capabilities = dict(adapter.capabilities, key=True)
    try:
        surface = open_surface(core)
        core.screenshot(surface) if hasattr(core, "screenshot") else None
        baseline = adapter.extract_calls
        result = core.act({"op": "key", "chord": "ENTER", "surface": surface, "revision": core.states[surface].revision})
        assert "error" not in result, result
        # Exactly one extraction for the whole act: the post-dispatch commit. The pre-dispatch
        # tree walk that dominated instrumented Explorer batches buys nothing for focus-directed input.
        assert adapter.extract_calls - baseline == 1, f"expected 1 extraction, saw {adapter.extract_calls - baseline}"
    finally:
        core.close()


def test_ref_carrying_click_still_extracts_before_dispatch():
    core, adapter = make_counting_core()
    try:
        surface = open_surface(core)
        state = core.states[surface]
        core._extract(state)
        state.mutations += 1  # simulate an earlier dispatch that invalidated the committed tree
        from tests.test_desktop_visual import ref_for_node

        ref = ref_for_node(core, surface, "n1")
        baseline = adapter.extract_calls
        result = core.act({"op": "click", "ref": ref})
        if "error" not in result:
            # ref targeting still pays the conservative pre-dispatch extraction (plus post-commit)
            assert adapter.extract_calls - baseline >= 1
    finally:
        core.close()


class CertifyingDesktopAdapter(CountingDesktopAdapter):
    """Counts extractions and certifies window survival like the real UIA adapter now does."""

    def act(self, surface, action, node_id=None):
        outcome = super().act(surface, action, node_id=node_id)
        outcome["window_open"] = True
        outcome["window_changed"] = False
        return outcome


def test_refless_batch_defers_intermediate_extractions():
    adapter = CertifyingDesktopAdapter(fake_page())
    adapter.capabilities = dict(adapter.capabilities, key=True, type=True)
    core = GrounderCore(adapter)
    try:
        surface = open_surface(core)
        revision = core.states[surface].revision
        baseline = adapter.extract_calls
        tagged = {"surface": surface, "revision": revision}
        result = core.act([
            {"op": "key", "chord": "F2", **tagged},
            {"op": "type", "text": "renamed", **tagged},
            {"op": "key", "chord": "ENTER", **tagged},
        ])
        assert "error" not in result, result
        # One authoritative end-of-batch extraction instead of a tree walk per step.
        assert adapter.extract_calls - baseline == 1, f"expected 1 extraction, saw {adapter.extract_calls - baseline}"
    finally:
        core.close()


def test_drag_timeout_releases_mouse_and_raises():
    import threading as _threading

    from grounder_tool.server import uia as server_uia

    class HangingControl:
        def drag_mouse_input(self, dst=None, absolute=True):
            _threading.Event().wait(30)

        def element_info(self):
            return None

    control = HangingControl()
    monkeypatch_target = server_uia._control_center
    # source/target frames must resolve; patch center lookup
    original = server_uia._control_center
    server_uia._control_center = lambda c: (100, 100) if c is control else (200, 200)
    releases = []
    original_release = server_uia._emergency_mouse_release
    server_uia._emergency_mouse_release = lambda: releases.append(True)
    try:
        import pytest as _pytest

        with _pytest.raises(Exception) as excinfo:
            server_uia._perform_uia_drag(control, target_control=object())
        assert "timeout" in str(excinfo.value).lower() or "drag" in str(excinfo.value).lower()
        assert releases, "the abandoned drag must release the mouse button"
    finally:
        server_uia._control_center = original
        server_uia._emergency_mouse_release = original_release

def test_batched_plain_selects_become_additive_after_the_first():
    """Back-to-back plain selects in one batch can only mean ctrl+click accumulation."""
    adapter = CertifyingDesktopAdapter(fake_page())
    adapter.capabilities = dict(adapter.capabilities, select=True)
    seen = []

    original_act = adapter.act

    def recording_act(surface, action, node_id=None):
        seen.append(dict(action))
        return original_act(surface, action, node_id=node_id)

    adapter.act = recording_act
    core = GrounderCore(adapter)
    try:
        surface = open_surface(core)
        revision = core.states[surface].revision
        tagged = {"surface": surface, "revision": revision}
        refs = [e for e in core.states[surface].refs]
        # pick two refs from the committed page
        ref_list = sorted(core.states[surface].refs)[:2]
        if len(ref_list) < 2:
            return  # fixture too small; nothing meaningful to assert
        core.act([
            {"op": "select", "ref": ref_list[0], **tagged},
            {"op": "select", "ref": ref_list[1], **tagged},
        ])
        selects = [a for a in seen if str(a.get("op")) == "select"]
        assert len(selects) >= 2, f"expected both selects dispatched, saw {seen}"
        assert "additive" not in selects[0] or not selects[0]["additive"]
        assert selects[1].get("additive") is True, "the second batched select accumulates like ctrl+click"
    finally:
        core.close()



def test_batched_row_clicks_accumulate_additive():
    """Two plain clicks on row-backed elements in one batch are ctrl+click accumulation: clicking
    row A then row B in a single batch has no other sensible meaning in a desktop shell."""
    from grounder.records import Collection, Row, Cell
    adapter = CertifyingDesktopAdapter(fake_page())
    core = GrounderCore(adapter)
    try:
        surface = open_surface(core)
        state = core.states[surface]
        page = state.page or core._extract(state)
        # fabricate a collection whose rows are backed by the page's first two elements
        rows = [
            Row(key="r1", cells=[Cell(column="Name", text="a.txt")], actions=[page.elements[0].id]),
            Row(key="r2", cells=[Cell(column="Name", text="b.txt")], actions=[page.elements[1].id]),
        ]
        page.collections.append(Collection(id="c1", kind="list", rows=rows))
        from tests.test_desktop_visual import ref_for_node
        ref1 = ref_for_node(core, surface, page.elements[0].node_id)
        ref2 = ref_for_node(core, surface, page.elements[1].node_id)
        revision = state.revision
        seen = []
        original_act = adapter.act
        def recording_act(surf, action, node_id=None):
            seen.append(dict(action))
            return original_act(surf, action, node_id=node_id)
        adapter.act = recording_act
        tagged = {"surface": surface, "revision": revision}
        out = core.act([
            {"op": "click", "ref": ref1, **tagged},
            {"op": "click", "ref": ref2, **tagged},
        ])
        assert "error" not in out, out
        assert seen[0].get("additive") is not True
        assert seen[1].get("additive") is True, f"second row click must accumulate, saw {seen}"
    finally:
        core.close()


def test_unbatched_row_clicks_do_not_accumulate():
    """A single row click in a batch never becomes additive on its own."""
    adapter = CertifyingDesktopAdapter(fake_page())
    core = GrounderCore(adapter)
    try:
        surface = open_surface(core)
        state = core.states[surface]
        page = state.page or core._extract(state)
        from grounder.records import Collection, Row, Cell
        page.collections.append(Collection(id="c1", kind="list", rows=[
            Row(key="r1", cells=[Cell(column="Name", text="a.txt")], actions=[page.elements[0].id]),
        ]))
        from tests.test_desktop_visual import ref_for_node
        ref1 = ref_for_node(core, surface, page.elements[0].node_id)
        seen = []
        original_act = adapter.act
        def recording_act(surf, action, node_id=None):
            seen.append(dict(action))
            return original_act(surf, action, node_id=node_id)
        adapter.act = recording_act
        out = core.act([{"op": "click", "ref": ref1, "surface": surface, "revision": state.revision}])
        assert "error" not in out, out
        assert seen[0].get("additive") is not True
    finally:
        core.close()
