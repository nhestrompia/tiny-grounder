"""Tests for the MCP tool-call timeout guard."""

from __future__ import annotations

import json
import time

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.mcp_app import build_mcp
from grounder_tool.server.web import WEB_CAPABILITIES


class SlowAdapter:
    name = "web"
    capabilities = dict(WEB_CAPABILITIES)
    capability_notes = {}

    def list_surfaces(self):
        return []

    def close(self):
        return None

    def extract(self):
        raise NotImplementedError


def test_abandoned_tool_call_times_out_and_later_calls_still_answer(monkeypatch) -> None:
    import grounder_tool.server.mcp_app as mcp_app

    monkeypatch.setattr(mcp_app, "TOOL_CALL_TIMEOUT_SECONDS", 0.2)
    core = GrounderCore([SlowAdapter()])
    sleeps = {"n": 0}

    original_snapshot = core.snapshot

    def slow_snapshot(*args, **kwargs):
        if sleeps["n"] == 0:
            sleeps["n"] += 1
            time.sleep(1)
        return original_snapshot(*args, **kwargs)

    monkeypatch.setattr(core, "snapshot", slow_snapshot)
    mcp, pool = build_mcp(core, profile="full")
    try:
        # Reach the registered snapshot tool through the MCP interface the same way a client would.
        tool = mcp._tool_manager.get_tool("snapshot")
        first = json.loads(tool.fn())
        assert first["error"]["code"] == "timeout"
        assert "snapshot fresh state" in first["error"]["detail"]
        # The replacement worker answers later calls instead of queueing behind the abandoned one.
        monkeypatch.setattr(core, "snapshot", original_snapshot)
        second = json.loads(tool.fn())
        assert "error" not in second or second["error"].get("code") != "timeout"
    finally:
        pool.shutdown()


def test_timeout_guard_invokes_adapter_reset_hooks(monkeypatch) -> None:
    import grounder_tool.server.mcp_app as mcp_app

    monkeypatch.setattr(mcp_app, "TOOL_CALL_TIMEOUT_SECONDS", 0.2)

    class ResettableAdapter(SlowAdapter):
        def __init__(self):
            self.resets = 0

        def reset_thread_state(self):
            self.resets += 1

    adapter = ResettableAdapter()
    core = GrounderCore([adapter])
    sleeps = {"n": 0}
    original_snapshot = core.snapshot

    def slow_snapshot(*args, **kwargs):
        if sleeps["n"] == 0:
            sleeps["n"] += 1
            time.sleep(1)
        return original_snapshot(*args, **kwargs)

    monkeypatch.setattr(core, "snapshot", slow_snapshot)
    mcp, pool = build_mcp(core, profile="full")
    try:
        tool = mcp._tool_manager.get_tool("snapshot")
        first = json.loads(tool.fn())
        assert first["error"]["code"] == "timeout"
        assert adapter.resets == 1
    finally:
        pool.shutdown()
