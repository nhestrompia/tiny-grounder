"""Platform-gated MCP advertising tests."""

from __future__ import annotations

import asyncio
import json

from grounder_tool.server.adapter import DesktopAdapter
from grounder_tool.server.ax import AX_CAPABILITIES
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.mcp_app import INSTRUCTIONS, build_mcp
from grounder_tool.server.uia import UIA_CAPABILITIES
from grounder_tool.server.web import WEB_CAPABILITIES


class WebDummy:
    name = "web"
    capabilities = dict(WEB_CAPABILITIES)
    capability_notes = {}

    def list_surfaces(self):
        return []

    def close(self):
        return None

    def extract(self):
        raise NotImplementedError


class DesktopDummy(DesktopAdapter):
    def __init__(self, name, capabilities):
        self.name = name
        self.capabilities = dict(capabilities)
        self.capability_notes = {}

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


def advertised(adapters, *, context_enabled=False):
    core = GrounderCore(adapters)
    mcp, pool = build_mcp(core, profile="full", context_enabled=context_enabled)
    try:
        tools = asyncio.run(mcp.list_tools())
    finally:
        pool.shutdown()
    return (mcp._mcp_server.instructions or ""), {tool.name: tool for tool in tools}


def action_ops(tools):
    return tools["act"].inputSchema["properties"]["action"]["properties"]["op"]["enum"]


def test_web_instructions_are_byte_identical_to_main() -> None:
    from pathlib import Path

    assert INSTRUCTIONS == Path("tests/fixtures/mcp_instructions_main.txt").read_text(encoding="utf-8")


def test_macos_desktop_only_hides_web_surface_and_uses_ax_text() -> None:
    instructions, tools = advertised([DesktopDummy("ax", AX_CAPABILITIES)])
    assert "Native desktop apps" in instructions
    assert "macOS AX refs" in instructions
    assert "Windows UIA" not in instructions
    assert "Prefer visible links" not in instructions
    assert "sort='-price'" not in instructions
    assert "run" not in tools
    assert "ocr" in tools
    ops = action_ops(tools)
    assert "context_menu" in ops and "adjust" in ops
    assert "back" not in ops and "fill" not in ops and "hover" not in ops
    action = tools["act"].inputSchema["properties"]["action"]
    assert action["properties"]["amount"]["description"] == "desktop adjust delta (-50..50 except 0) or key repeat count (1-100)"
    assert "view" not in tools["open"].inputSchema["properties"]
    assert "linked" not in tools["read_rows"].inputSchema["properties"]
    assert "platform" not in tools["snapshot"].inputSchema["properties"]
    assert "never a URL" in tools["open"].description


def test_windows_desktop_only_hides_web_and_macos_only_surface() -> None:
    instructions, tools = advertised([DesktopDummy("uia", UIA_CAPABILITIES)])
    assert instructions.startswith("Native desktop windows, not web pages.")
    assert "macOS AX" not in instructions
    assert "CMD" not in instructions
    assert "run" not in tools
    ops = action_ops(tools)
    # The Windows UIA adapter implements context menus, combobox selection and OCR natively.
    assert "context_menu" in ops and "select_option" in ops and "ocr" in tools
    assert "adjust" not in ops
    assert "menu" in ops and "key" in ops
    action = tools["act"].inputSchema["properties"]["action"]
    assert "amount" not in action["properties"]
    assert "view" not in tools["open"].inputSchema["properties"]
    assert "linked" not in tools["read_rows"].inputSchema["properties"]
    assert "Use key amount" not in instructions


def test_mixed_session_has_compact_routing_and_platform_arguments() -> None:
    instructions, tools = advertised([WebDummy(), DesktopDummy("ax", AX_CAPABILITIES)], context_enabled=True)
    assert instructions.startswith("Platform routing:")
    assert "Web: Start with snapshot" in instructions
    assert "macOS desktop:" in instructions
    assert "platform='web' or platform='desktop'" in instructions
    assert "web-1:r2:n5" in instructions and "ax-<app>:r<revision>:<node>" in instructions
    assert INSTRUCTIONS not in instructions, "mixed mode uses a compact web section rather than duplicating the pinned web instructions"
    assert tools["run"].description.startswith("Web only. ")
    assert "open({'app':'exact name'})" in instructions
    assert "{'app':'exact name'}" in tools["open"].description
    assert tools["open"].inputSchema["properties"]["view"]["description"] == "web-only sort/filter state; do not use for desktop targets"
    assert tools["read_rows"].inputSchema["properties"]["linked"]["description"].startswith("web-only:")
    for name in {"open", "snapshot", "find", "act", "read_rows", "screenshot"}:
        assert tools[name].inputSchema["properties"]["platform"]["enum"] == ["web", "desktop"]
    assert tools["context"].inputSchema["properties"]["default_platform"]["enum"] == ["web", "desktop"]
    ops = action_ops(tools)
    assert "back" in ops and "fill" in ops and "context_menu" in ops
    assert "fill/back/hover are web-only" in tools["act"].description
    assert "context_menu/adjust/expand/menu/click_at/drag are desktop-only when advertised" in tools["act"].description


def test_windows_mixed_session_marks_web_only_ops() -> None:
    instructions, tools = advertised([WebDummy(), DesktopDummy("uia", UIA_CAPABILITIES)])
    assert "Windows desktop:" in instructions
    assert "fill/back/hover are web-only" in tools["act"].description
    assert "select_option are unavailable" not in instructions
    assert "uia-* target" in tools["open"].description
    assert "App::window" not in tools["open"].description
    ops = action_ops(tools)
    assert "select_option" in ops and "context_menu" in ops
    assert "adjust" not in ops


def test_desktop_only_advertised_surface_is_smaller_than_baseline() -> None:
    # Regression budget for the mode split: desktop no longer pays for the web-only run tool,
    # linked-web argument, or view argument.
    instructions, tools = advertised([DesktopDummy("ax", AX_CAPABILITIES)])
    payload = instructions + json.dumps(
        [{"name": tool.name, "description": tool.description, "inputSchema": tool.inputSchema} for tool in tools.values()],
        ensure_ascii=False, separators=(",", ":"),
    )
    assert len(payload.encode()) < 7_000


def test_mixed_advertised_surface_stays_under_the_combined_mode_budget() -> None:
    # Combined mode pays for per-call platform routing, but it must stay below the pre-routing
    # concatenated-instruction surface measured before the single-server redesign.
    for desktop in (DesktopDummy("ax", AX_CAPABILITIES), DesktopDummy("uia", UIA_CAPABILITIES)):
        instructions, tools = advertised([WebDummy(), desktop], context_enabled=True)
        payload = instructions + json.dumps(
            [{"name": tool.name, "description": tool.description, "inputSchema": tool.inputSchema} for tool in tools.values()],
            ensure_ascii=False, separators=(",", ":"),
        )
        assert len(payload.encode()) < 8_400


def test_desktop_batch_read_ops_are_valid_in_the_advertised_schema():
    from jsonschema import validate

    reads = {"snapshot", "find", "screenshot", "ocr"}
    for adapters in ([DesktopDummy("ax", AX_CAPABILITIES)], [DesktopDummy("uia", UIA_CAPABILITIES)],
                     [WebDummy(), DesktopDummy("ax", AX_CAPABILITIES)]):
        _, tools = advertised(adapters)
        schema = tools["act"].inputSchema
        assert reads.isdisjoint(action_ops(tools))
        batch = schema["properties"]["actions"]["items"]["properties"]
        assert {"surface", "query", "budget", "max_side"} <= batch.keys()
        for op in reads:
            validate({"actions": [{"op": op, **({"text": "OK"} if op == "find" else {})}]}, schema)
    _, web = advertised([WebDummy()])
    assert reads.isdisjoint(web["act"].inputSchema["properties"]["actions"]["items"]["properties"]["op"]["enum"])


def test_open_rows_guidance_requires_the_web_run_tool():
    for adapters, profile, expected in (([WebDummy()], "full", True), ([WebDummy()], "small", False),
                                        ([DesktopDummy("ax", AX_CAPABILITIES)], "full", False)):
        core = GrounderCore(adapters)
        server, pool = build_mcp(core, profile=profile)
        try:
            assert ("openRows(" in server._mcp_server.instructions) is expected
            assert ("run" in {tool.name for tool in asyncio.run(server.list_tools())}) is expected
        finally:
            pool.shutdown()
            core.close()


def test_desktop_wait_conditions_are_advertised_on_batch_steps():
    from jsonschema import validate

    for desktop in (DesktopDummy("ax", AX_CAPABILITIES), DesktopDummy("uia", UIA_CAPABILITIES)):
        for adapters in ([desktop], [WebDummy(), desktop]):
            _, tools = advertised(adapters)
            schema = tools["act"].inputSchema
            batch = schema["properties"]["actions"]["items"]["properties"]
            assert {"text", "gone", "ms", "timeout_ms"} <= batch.keys()
            validate({"actions": [{"op": "wait", "text": "Loading", "gone": True, "timeout_ms": 500},
                                  {"op": "wait", "ms": 100}]}, schema)
