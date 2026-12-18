"""First-run onboarding: explicit consent, read-only platform checks, and correct client commands."""

from __future__ import annotations

import sys

import pytest

from grounder_tool.server import onboarding
from grounder_tool.server.mcp_app import main


def run_setup(argv=(), answer=""):
    lines = []

    def input_func(prompt):
        lines.append(prompt)
        if not answer:
            raise EOFError
        return answer

    code = onboarding.setup_main(list(argv), input_func=input_func, print_func=lines.append)
    return code, lines


def test_setup_defaults_to_web_only_when_stdin_is_not_interactive():
    code, lines = run_setup()
    assert code == 0
    assert any("Selected: web only" in line for line in lines)
    assert any(line == "MCP command: uvx tiny-grounder@latest" for line in lines)
    assert not any(" --desktop" in line for line in lines if line.startswith("MCP command:"))
    assert any("Chromium download still runs automatically" in line for line in lines)


def test_setup_requires_explicit_desktop_consent_and_reports_granted_macos_permission(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(onboarding, "macos_accessibility_trusted", lambda: True)
    code, lines = run_setup(answer="yes")
    assert code == 0
    assert any("read, click and type" in line for line in lines)
    assert any("Selected: web plus native desktop control" in line for line in lines)
    assert any("macOS Accessibility permission is granted" in line for line in lines)
    assert any(line == "MCP command: uvx tiny-grounder@latest --desktop" for line in lines)


def test_setup_explains_macos_permission_without_opening_anything(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(onboarding, "macos_accessibility_trusted", lambda: False)
    code, lines = run_setup(answer="y")
    assert code == 0
    assert any("System Settings > Privacy & Security > Accessibility" in line for line in lines)
    assert any("Screen Recording" in line for line in lines)
    assert any(line == "MCP command: uvx tiny-grounder@latest --desktop" for line in lines)


def test_setup_on_windows_uses_the_windows_extra_when_pywinauto_is_missing(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(onboarding, "windows_uia_available", lambda: (False, "the Windows-only pywinauto dependency is not installed"))
    code, lines = run_setup(argv=("--desktop",))
    assert code == 0
    command = 'uvx --from "tiny-grounder[windows]" tiny-grounder --desktop'
    assert any(line == f"MCP command: {command}" for line in lines)
    assert any('"--desktop"' in line and 'tiny-grounder[windows]' in line for line in lines)
    assert any("Windows extra" in line for line in lines)


def test_setup_on_unsupported_platform_falls_back_to_web_only(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    code, lines = run_setup(argv=("--desktop",))
    assert code == 0
    assert any("not supported on linux" in line for line in lines)
    assert any(line == "MCP command: uvx tiny-grounder@latest" for line in lines)


def test_setup_rejects_conflicting_mode_flags():
    with pytest.raises(SystemExit):
        onboarding.setup_main(["--desktop", "--no-desktop"], input_func=lambda prompt: "n", print_func=lambda line: None)


def test_server_dispatches_setup_before_mcp_stdio(monkeypatch):
    seen = []
    monkeypatch.setattr(onboarding, "setup_main", lambda argv: seen.append(argv) or 0)
    import grounder_tool.server.mcp_app as mcp_app

    monkeypatch.setattr(mcp_app, "parse_args", lambda argv: pytest.fail("setup must not enter MCP server parsing"))
    # main imports setup_main inside the dispatch, so patch the module function it will import.
    assert main(["setup", "--no-desktop"]) == 0
    assert seen == [["--no-desktop"]]


def test_desktop_opt_in_still_starts_the_web_browser_installer(monkeypatch):
    import grounder_tool.server.mcp_app as mcp_app

    installers = []

    class Installer:
        def start_if_missing(self):
            installers.append("started")

    class FakeWebAdapter:
        name = "web"
        capabilities = {"open_url": True}
        capability_notes = {}

        def __init__(self, **kwargs):
            self.browser_installer = Installer()

        def close(self):
            return None

    class FakeCore:
        def __init__(self, adapters, **kwargs):
            self.adapters = {adapter.name: adapter for adapter in adapters}

        def close(self):
            return None

    class FakeMCP:
        def run(self, transport):
            assert transport == "stdio"

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(mcp_app, "WebAdapter", FakeWebAdapter)
    monkeypatch.setattr(mcp_app, "GrounderCore", FakeCore)
    monkeypatch.setattr(mcp_app, "build_mcp", lambda core, **kwargs: (FakeMCP(), kwargs["pool"]))
    assert mcp_app.main(["--desktop"]) == 0
    assert installers == ["started"]


def test_macos_setup_prints_the_exact_helper_build_path_when_missing(monkeypatch, tmp_path):
    helper = tmp_path / "macos" / ".build" / "release" / "axdump"
    monkeypatch.setattr(onboarding, "AXDUMP", helper)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(onboarding, "macos_accessibility_trusted", lambda: True)
    code, lines = run_setup(argv=("--desktop",))
    assert code == 0
    assert any(f"cd {tmp_path}/macos && swift build -c release" in line for line in lines)
    assert any("axdump helper is not built" in line for line in lines)
