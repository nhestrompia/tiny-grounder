import json
import asyncio
from pathlib import Path

from tools.winapps.probe_combo_guest_helpers import (
    parse_mcp_result,
    privacy_continue_ref,
    run_mcp_probe,
    _snapshot_surface,
    _window_rows,
    surface_rows,
)


FIXTURE = Path(__file__).parent / "fixtures/windows/r65_vlc_privacy_snapshot.json"


def _result(envelope, block=""):
    content = [{"type": "text", "text": json.dumps(envelope)}]
    if block:
        content.append({"type": "text", "text": block})
    return type("MCPResult", (), {"content": content})()


def test_recorded_r65_snapshot_envelope_and_control_block_parse_without_assuming_surface_mapping():
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    envelope = recorded["envelope"]
    assert envelope["data"]["surface"]["title"] == "Privacy and Network Access Policy"
    assert _snapshot_surface(envelope)["title"] == "Privacy and Network Access Policy"
    assert [(row.get("surface"), row.get("title")) for row in _window_rows(envelope)] == [
        ("uia-125502612", "Privacy and Network Access Policy"),
        ("uia-123601928", "VLC media player"),
    ]
    assert privacy_continue_ref(envelope, recorded["text_block"]) == "u00:005"
    assert [row["title"] for row in surface_rows({"data": {"surfaces": ["VLC media player"]}})] == ["VLC media player"]
    assert [row["title"] for row in envelope["data"]["windows"]] == [
        "Privacy and Network Access Policy", "VLC media player"
    ]


def test_parse_mcp_result_for_envelope_plus_plain_control_block():
    envelope, block = parse_mcp_result(_result({"kind": "snapshot", "data": {"other_controls": "text_block"}}, "other_controls:\nu00:001 button \"Continue\""))
    assert envelope["kind"] == "snapshot"
    assert block == 'other_controls:\nu00:001 button "Continue"'


class FakeSession:
    def __init__(self):
        self.calls = []
        self.opened_prefs = False
        self.privacy_dismissed = False

    async def list_tools(self):
        return type("Tools", (), {"tools": [type("Tool", (), {"name": name})() for name in ("snapshot", "find", "act")]})()

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "act":
            action = arguments.get("action", {})
            if action.get("ref") == "u00:005":
                self.privacy_dismissed = True
            if action.get("chord") == "CTRL+P":
                self.opened_prefs = True
            return _result({"kind": "act", "data": {"status": "completed"}})
        if name == "snapshot":
            sid = arguments.get("surface")
            if not sid and not self.privacy_dismissed:
                sid, title = "uia-privacy", "Privacy and Network Access Policy"
                data = {"surface": {"id": sid, "title": title}, "windows": [{"surface": sid, "title": title}, {"surface": "uia-main", "title": "VLC media player"}], "navigation": "text_block", "other_controls": "text_block"}
                return _result({"kind": "snapshot", "data": data}, 'other_controls:\nu00:005 button "Continue Enter"')
            if not sid:
                sid = "uia-prefs" if self.opened_prefs else "uia-main"
            title = "Simple Preferences" if sid == "uia-prefs" else "VLC media player"
            data = {"surface": {"id": sid, "title": title}, "navigation": "text_block", "other_controls": "text_block"}
            block = "navigation:\n\nother_controls:\nu00:001 combobox \"Continue playback\" {\"value\":\"Ask\",\"operations\":[\"select_option\"]}"
            return _result({"kind": "snapshot", "surface": sid, "data": data}, block)
        if name == "find":
            return _result({"kind": "find", "data": {"matches": [{"ref": "u00:001", "role": "combobox", "label": "Continue playback", "value": "Ask"}]}})
        raise AssertionError(f"unexpected MCP tool {name}")


def test_probe_uses_public_mcp_tools_logs_before_each_step_and_never_enters_unowned_popup():
    session = FakeSession()
    diagnostics = []

    def diagnose(tag, ref):
        facts = {"tag": tag, "ref": ref, "foreground": {}, "uia_focus": {}, "combo_expand_state": "0", "combo_value": "Ask", "same_pid_windows": [], "owned_popup_contains_wanted": False}
        diagnostics.append(facts)
        return facts

    output = []
    result = asyncio.run(run_mcp_probe(session, diagnose, output.append))
    assert result["initial_value"] == "Ask"
    tool_names = {tool for tool, _ in session.calls}
    assert tool_names <= {tool.name for tool in (asyncio.run(session.list_tools())).tools}
    assert "surfaces" not in tool_names
    assert [tool for tool, _ in session.calls].count("snapshot") >= 5
    assert len(diagnostics) == len(session.calls) + 1  # ownership check immediately before Enter decision
    actions = [args.get("action", {}) for tool, args in session.calls if tool == "act"]
    assert any(a.get("chord") == "CTRL+P" for a in actions)
    assert any(a.get("ref") == "u00:005" for a in actions)  # dismiss the first-run privacy dialog
    assert any(a.get("op") == "focus" for a in actions)
    assert any(a.get("chord") == "ALT+DOWN" for a in actions)
    assert any(a.get("chord") == "DOWN" for a in actions)
    assert not any(a.get("chord") == "ENTER" for a in actions)
    assert any(a.get("chord") == "ESCAPE" for a in actions)
    assert all("Save" not in json.dumps(args) for tool, args in session.calls if tool == "act")
    logged_before = [line for line in output if '"uia_before"' in line]
    assert len(logged_before) == len(session.calls) + 1


def test_probe_only_sends_enter_after_fake_owned_popup_evidence():
    session = FakeSession()

    def diagnose(tag, ref):
        return {"tag": tag, "ref": ref, "foreground": {}, "uia_focus": {}, "combo_expand_state": "0", "combo_value": "Ask", "same_pid_windows": [], "owned_popup_contains_wanted": tag == "before-enter-ownership-check"}

    result = asyncio.run(run_mcp_probe(session, diagnose, lambda _: None))
    actions = [args.get("action", {}) for tool, args in session.calls if tool == "act"]
    assert any(a.get("chord") == "ENTER" for a in actions)
    assert result["attempts"][-1]["enter_sent"] is True


def test_guest_script_compiles_and_uses_benchmark_launch_argv():
    from tools.winapps.probe_combo_keyboard import GUEST_SOURCE

    compile(GUEST_SOURCE, "<probe_combo_keyboard_guest>", "exec")
    assert "StdioServerParameters" in GUEST_SOURCE
    assert "ClientSession" in GUEST_SOURCE
    assert "GrounderCore" not in GUEST_SOURCE
    assert "subprocess.Popen" not in GUEST_SOURCE
    assert "get_focus()" not in GUEST_SOURCE
    assert "GetFocusedElement()" in GUEST_SOURCE
    assert "grounder_tool.server.uia_focus" not in GUEST_SOURCE
