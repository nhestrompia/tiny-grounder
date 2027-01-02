"""Offline per-call platform routing tests with fake web and desktop adapters."""

from __future__ import annotations

import asyncio

from grounder.records import Element, Page
from grounder_tool.server.adapter import DesktopAdapter
from grounder_tool.server.ax import AXAdapter, AX_CAPABILITIES, AX_CAPABILITY_NOTES
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.mcp_app import UnavailableDesktopAdapter, build_mcp
from grounder_tool.server.web import WEB_CAPABILITIES
from tests.test_server_desktop import fixture_page


class FakeWebAdapter:
    name = "web"
    capabilities = dict(WEB_CAPABILITIES)
    capability_notes = {}

    def __init__(self, active=True):
        self.active = active
        self.page = Page(
            "web-1", "https://web.test/", "web", "Web", [800, 600], [800, 600],
            [Element(1, "textbox", "Web field", node_id="n1", enabled=True)],
        )
        self.actions = []
        self.opened = []

    def list_surfaces(self):
        return [{"id": "web-1", "kind": "browser.page", "title": "Web", "active": self.active, "url": "https://web.test/"}]

    def supported_operations(self):
        return sorted(key for key, enabled in self.capabilities.items() if enabled)

    def open(self, target, disposition="current"):
        self.opened.append((target, disposition))
        return "web-1"

    def open_target(self, kind, target, disposition="current"):
        self.opened.append((kind, target, disposition))
        return "web-1"

    def extract(self, surface):
        return self.page

    def body_text(self, surface):
        return "Web field"

    def screenshot(self, surface):
        raise NotImplementedError

    def resolve(self, surface, node_id):
        return {"exists": True, "enabled": True, "modal_owner": True, "visible": True}

    def dispatch(self, surface, action, node_id=None):
        self.actions.append((action, node_id))
        return {"before": {}, "after": {}}

    def evaluate_readonly(self, surface, script, arg=None):
        return "Web"

    def close(self):
        pass


def desktop_fixture(actions=None):
    def action_runner(**kwargs):
        if actions is not None:
            actions.append(kwargs)
        return {"ok": True, "method": "fake"}

    opened = []

    def opener(app):
        opened.append(app)

    adapter = AXAdapter(
        opener=opener,
        dumper=lambda **kwargs: fixture_page(),
        action_runner=action_runner,
        open_timeout=0.01,
    )
    return adapter, opened


def mixed_core(default_platform="web", desktop_actions=None):
    web = FakeWebAdapter()
    desktop, opened_apps = desktop_fixture(desktop_actions)
    core = GrounderCore([web, desktop], default_platform=default_platform)
    return core, web, desktop, opened_apps


def open_both(core):
    web_open = core.open({"url": "https://web.test/"})
    desktop_open = core.open({"app": "Finder"}, platform="desktop")
    assert "error" not in web_open, web_open
    assert "error" not in desktop_open, desktop_open


def test_explicit_platform_and_default_platform_resolve_ambiguous_surfaceless_calls():
    core, _web, _desktop, _opened = mixed_core()
    try:
        open_both(core)
        assert core.snapshot(platform="web")["surface"] == "web-1"
        assert core.snapshot(platform="desktop")["surface"] == "ax-finder"
        core._recent_surface = None
        assert core.snapshot()["surface"] == "web-1"
    finally:
        core.close()

    desktop_default, web, desktop, _opened = mixed_core(default_platform="desktop")
    try:
        open_both(desktop_default)
        desktop_default._recent_surface = None
        web.active = False
        for info in desktop._surfaces.values():
            info["active"] = False
        assert desktop_default.snapshot()["surface"] == "ax-finder"
    finally:
        desktop_default.close()


def test_open_app_then_bare_snapshot_targets_the_recent_desktop_surface():
    core, _web, _desktop, _opened = mixed_core()
    try:
        opened = core.open({"app": "TextEdit"})
        assert "error" not in opened, opened
        assert core.snapshot()["surface"] == "ax-textedit"
    finally:
        core.close()


def test_open_url_then_bare_snapshot_targets_the_recent_web_surface():
    core, _web, _desktop, _opened = mixed_core()
    try:
        desktop_open = core.open({"app": "TextEdit"})
        web_open = core.open({"url": "https://web.test/"})
        assert "error" not in desktop_open, desktop_open
        assert "error" not in web_open, web_open
        assert core.snapshot()["surface"] == "web-1"
    finally:
        core.close()


def test_both_active_with_no_recent_interaction_uses_default_platform():
    core, _web, _desktop, _opened = mixed_core(default_platform="desktop")
    try:
        open_both(core)
        core._recent_surface = None
        assert core.snapshot()["surface"] == "ax-finder"
    finally:
        core.close()


def test_default_desktop_falls_back_to_one_web_surface_instead_of_erroring():
    web = FakeWebAdapter(active=False)
    desktop, _opened = desktop_fixture()
    core = GrounderCore([web, desktop], default_platform="desktop")
    try:
        out = core.snapshot()
        assert "error" not in out, out
        assert out["surface"] == "web-1"
    finally:
        core.close()


def test_snapshot_and_act_update_the_recent_surface_for_bare_calls():
    desktop_actions = []
    core, web, _desktop, _opened = mixed_core(desktop_actions=desktop_actions)
    try:
        open_both(core)
        assert core.snapshot(platform="web")["surface"] == "web-1"
        web_before = len(web.actions)
        web_key = core.act({"op": "key", "chord": "ENTER"})
        assert "error" not in web_key, web_key
        assert web_key["surface"] == "web-1"
        assert len(web.actions) == web_before + 1

        assert core.snapshot(platform="desktop")["surface"] == "ax-finder"
        desktop_key = core.act({"op": "key", "chord": "ENTER"})
        assert "error" not in desktop_key, desktop_key
        assert desktop_key["surface"] == "ax-finder"
        assert desktop_actions
    finally:
        core.close()


def test_refs_infer_their_platform_even_when_the_default_is_the_other_platform():
    core, web, _desktop, _opened = mixed_core(default_platform="desktop")
    try:
        open_both(core)
        web_ref = next(iter(core.states["web-1"].refs))
        out = core.act({"op": "click", "ref": web_ref})
        assert "error" not in out, out
        assert out["surface"] == "web-1"
        assert web.actions and web.actions[-1][0]["ref"] == web_ref
        fill = core.act({"op": "fill", "fields": [{"ref": web_ref, "text": "x"}]})
        assert "error" not in fill, fill
        assert fill["surface"] == "web-1"
        batch_fill = core.act([{"op": "fill", "fields": [{"ref": web_ref, "text": "x"}]}])
        assert "error" not in batch_fill, batch_fill
        assert batch_fill["surface"] == "web-1"
    finally:
        core.close()


def test_snapshot_root_refs_infer_platform_and_contradictions_fail():
    core, _web, _desktop, _opened = mixed_core(default_platform="desktop")
    try:
        open_both(core)
        web_ref = next(iter(core.states["web-1"].refs))
        out = core.snapshot(root=web_ref)
        assert "error" not in out, out
        assert out["surface"] == "web-1"
        contradiction = core.snapshot(root=web_ref, platform="desktop")
        assert contradiction["error"]["code"] == "platform_mismatch"
    finally:
        core.close()


def test_explicit_platform_contradicting_a_ref_fails_before_dispatch():
    core, web, _desktop, _opened = mixed_core()
    try:
        open_both(core)
        web_ref = next(iter(core.states["web-1"].refs))
        out = core.act({"op": "click", "ref": web_ref}, platform="desktop")
        assert out["error"]["code"] == "platform_mismatch"
        assert "contradicts ref" in out["error"]["detail"]
        assert web.actions == []

        batch = core.act([{"op": "click", "ref": web_ref}], platform="desktop")
        assert batch["error"]["code"] == "platform_mismatch"
        assert web.actions == []
    finally:
        core.close()


def test_refless_actions_use_explicit_platform():
    desktop_actions = []
    core, web, _desktop, _opened = mixed_core(desktop_actions=desktop_actions)
    try:
        open_both(core)
        before_web = len(web.actions)
        desktop_out = core.act({"op": "key", "chord": "ENTER"}, platform="desktop")
        web_out = core.act({"op": "key", "chord": "ENTER"}, platform="web")
        batch_out = core.act([{"op": "key", "chord": "ENTER"}], platform="desktop")
        assert "error" not in desktop_out, desktop_out
        assert "error" not in web_out, web_out
        assert "error" not in batch_out, batch_out
        assert desktop_out["surface"] == "ax-finder"
        assert web_out["surface"] == "web-1"
        assert batch_out["surface"] == "ax-finder"
        assert len(desktop_actions) == 2
        assert len(web.actions) == before_web + 1
    finally:
        core.close()


def test_context_can_change_the_session_default_platform():
    core, _web, _desktop, _opened = mixed_core()
    try:
        open_both(core)
        changed = core.context(default_platform="desktop")
        assert "error" not in changed, changed
        assert changed["data"]["default_platform"] == "desktop"
        core._recent_surface = None
        assert core.snapshot()["surface"] == "ax-finder"
        cleared = core.context(clear=True)
        assert "error" not in cleared, cleared
        assert cleared["data"]["default_platform"] == "web"
        core._recent_surface = None
        assert core.snapshot()["surface"] == "web-1"
    finally:
        core.close()


def test_open_uses_explicit_platform_and_rejects_a_contradicting_target():
    core, _web, _desktop, opened_apps = mixed_core()
    try:
        desktop_open = core.open("Finder", platform="desktop")
        assert "error" not in desktop_open, desktop_open
        assert desktop_open["surface"] == "ax-finder"
        assert opened_apps == ["Finder"]
        second_open = core.open("TextEdit", platform="desktop")
        assert "error" not in second_open, second_open
        assert opened_apps == ["Finder", "TextEdit"]

        contradiction = core.open("https://web.test/", platform="desktop")
        assert contradiction["error"]["code"] == "platform_mismatch"
        window_contradiction = core.open("Finder::Downloads", platform="web")
        assert window_contradiction["error"]["code"] == "platform_mismatch"
        surface_target = core.open({"surface": "ax-missing"}, platform="desktop")
        assert surface_target["error"]["code"] == "unknown_surface"
        surface_contradiction = core.open({"surface": "ax-missing"}, platform="web")
        assert surface_contradiction["error"]["code"] == "platform_mismatch"
        desktop_view = core.open({"app": "Finder"}, view={"sort": {"field": "Name", "direction": "asc"}})
        assert desktop_view["error"]["code"] == "invalid_argument"
        assert "web-only" in desktop_view["error"]["detail"]
    finally:
        core.close()


def test_read_rows_uses_explicit_platform():
    core, _web, _desktop, _opened = mixed_core()
    try:
        open_both(core)
        out = core.read_rows("Files", platform="desktop")
        assert "error" not in out, out
        assert out["surface"] == "ax-finder"
        assert out["data"]["rows"]
    finally:
        core.close()


def test_desktop_unavailable_returns_the_configured_remedy():
    remedy = {
        "detail": "Windows UI Automation is unavailable: pywinauto is not installed",
        "action": 'use `uvx --from "tiny-grounder[windows]" tiny-grounder`',
    }
    core = GrounderCore(
        [FakeWebAdapter()],
        desktop_expected=True,
        desktop_platform="windows",
        desktop_unavailable=remedy,
    )
    try:
        snap = core.snapshot(platform="desktop")
        assert snap["error"]["code"] == "desktop_unavailable"
        assert snap["error"]["detail"] == remedy["detail"]
        assert snap["error"]["recovery"]["action"] == remedy["action"]

        opened = core.open({"app": "Notepad"})
        assert opened["error"]["code"] == "desktop_unavailable"
        assert opened["error"]["recovery"]["action"] == remedy["action"]
    finally:
        core.close()


def test_run_helpers_stay_on_web_in_a_desktop_default_mixed_session():
    core, _web, _desktop, _opened = mixed_core(default_platform="desktop")
    try:
        open_both(core)
        out = core.run("return await page.evaluate('document.title')")
        assert "error" not in out, out
        assert out["data"]["returned"] == "Web"
        assert out["receipt"]["coverage"]["surfaces"] == ["web-1"]
    finally:
        core.close()


def test_unavailable_desktop_only_backend_still_returns_the_remedy():
    detail = "macOS Accessibility helper is unavailable: axdump is not built"
    adapter = UnavailableDesktopAdapter("ax", AX_CAPABILITIES, AX_CAPABILITY_NOTES, detail)
    core = GrounderCore(
        [adapter],
        desktop_expected=True,
        desktop_platform="macos",
        desktop_unavailable={"detail": detail, "action": "build axdump"},
    )
    try:
        for out in (core.snapshot(), core.open("Finder"), core.open({"app": "Finder"})):
            assert out["error"]["code"] == "desktop_unavailable"
            assert out["error"]["detail"] == detail
            assert out["error"]["recovery"]["action"] == "build axdump"
    finally:
        core.close()


class TwoPageWebAdapter(FakeWebAdapter):
    def __init__(self):
        super().__init__()
        self.pages = {
            "web-1": Page(
                "web-1", "https://one.test/", "web", "One", [800, 600], [800, 600],
                [Element(1, "textbox", "One field", node_id="n1", enabled=True)],
            ),
            "web-2": Page(
                "web-2", "https://two.test/", "web", "Two", [800, 600], [800, 600],
                [Element(1, "textbox", "Two field", node_id="n1", enabled=True)],
            ),
        }
        self.active = {"web-1": True, "web-2": False}

    def list_surfaces(self):
        return [
            {"id": surface, "kind": "browser.page", "title": self.pages[surface].title, "active": self.active[surface], "url": self.pages[surface].url}
            for surface in ("web-1", "web-2")
        ]

    def extract(self, surface):
        return self.pages[surface]


def test_web_only_snapshot_root_keeps_active_surface_resolution():
    core = GrounderCore([TwoPageWebAdapter()])
    try:
        assert "error" not in core.snapshot(surface="web-1")
        web_two = core.snapshot(surface="web-2")
        assert "error" not in web_two, web_two
        root = next(iter(core.states["web-2"].refs))
        out = core.snapshot(root=root)
        assert out["error"]["code"] == "unknown_root"
        valid_refs = [item["ref"] for item in out["error"]["recovery"]["valid_options"]]
        assert valid_refs and all(ref.startswith("web-1:") for ref in valid_refs)
    finally:
        core.close()


def test_web_only_snapshot_root_infers_surface_only_when_legacy_resolution_raises():
    adapter = TwoPageWebAdapter()
    core = GrounderCore([adapter])
    try:
        assert "error" not in core.snapshot(surface="web-1")
        web_two = core.snapshot(surface="web-2")
        assert "error" not in web_two, web_two
        root = next(iter(core.states["web-2"].refs))
        adapter.active["web-1"] = False
        out = core.snapshot(root=root)
        assert "error" not in out, out
        assert out["surface"] == "web-2"
    finally:
        core.close()


def test_mixed_schema_exposes_platform_only_on_ambiguous_tools():
    class DesktopDummy(DesktopAdapter):
        name = "ax"
        capabilities = dict(AX_CAPABILITIES)
        capability_notes = {}

        def surfaces(self):
            return []

        def snapshot(self, surface):
            raise NotImplementedError

        def act(self, surface, action, node_id=None):
            raise NotImplementedError

        def open_target(self, kind, target, disposition="current"):
            raise NotImplementedError

        def crop_bounds(self, surface, node_id):
            return None

    core = GrounderCore([FakeWebAdapter(), DesktopDummy()])
    mcp, pool = build_mcp(core, profile="full", context_enabled=True)
    try:
        tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}
    finally:
        pool.shutdown()
    for name in {"open", "snapshot", "find", "act", "read_rows", "screenshot", "ocr"}:
        schema = tools[name].inputSchema["properties"]["platform"]
        assert schema["enum"] == ["web", "desktop"]
    assert "platform" not in tools["run"].inputSchema["properties"]
    assert "platform" not in tools["done"].inputSchema["properties"]
    assert tools["context"].inputSchema["properties"]["default_platform"]["enum"] == ["web", "desktop"]


def test_read_resolution_uses_one_inventory_per_adapter_and_refreshes_next_call(monkeypatch):
    core, web, desktop, _ = mixed_core()
    try:
        open_both(core)
        counts = {"web": 0, "ax": 0}
        for adapter in (web, desktop):
            def counted(original=adapter.list_surfaces, name=adapter.name):
                counts[name] += 1
                return original()

            monkeypatch.setattr(adapter, "list_surfaces", counted)

        assert core.find_text("Web field", platform="web")["surface"] == "web-1"
        assert counts == {"web": 1, "ax": 1}
        web.active = False
        assert core.find_text("File")["surface"] == "ax-finder"
        assert counts == {"web": 2, "ax": 2}
    finally:
        core.close()
