"""The plain planner arm's platform conventions stay a verbatim copy of tiny-grounder's server instructions."""
from __future__ import annotations

import importlib.util
from pathlib import Path

from grounder_tool.server import mcp_app


def load():
    path = Path(__file__).resolve().parents[1] / "planner/src/grounder_planner/conventions.py"
    spec = importlib.util.spec_from_file_location("planner_conventions", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_conventions_match_server_instructions():
    c = load()
    assert c.WEB == mcp_app.INSTRUCTIONS
    assert c.MACOS == mcp_app.MACOS_DESKTOP_INSTRUCTIONS == mcp_app.desktop_instructions_for("macos")
    assert c.WINDOWS == mcp_app.WINDOWS_DESKTOP_INSTRUCTIONS == mcp_app.desktop_instructions_for("windows")
    assert "readback.value is authoritative" in c.conventions_for("desktop", "macos")
