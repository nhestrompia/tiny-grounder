"""First-run setup: installation guidance, read-only desktop checks, and one client command."""

from __future__ import annotations

import sys

import pytest

from grounder_tool.server import onboarding
from grounder_tool.server.mcp_app import main


def run_setup(argv=()):
    lines = []
    code = onboarding.setup_main(
        list(argv),
        input_func=lambda prompt: pytest.fail("setup must not prompt"),
        print_func=lines.append,
    )
    return code, lines


def test_setup_prints_the_single_default_command_without_prompting():
    code, lines = run_setup()
    assert code == 0
    assert any(line == "MCP command: uvx tiny-grounder@latest" for line in lines)
    assert not any(" --desktop" in line for line in lines if line.startswith("MCP command:"))
    assert any("Chromium downloads once on first use" in line for line in lines)
    assert any("web plus this machine's native desktop" in line for line in lines)
    assert any("--no-desktop" in line for line in lines)


def test_setup_reports_granted_macos_permission(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(onboarding, "macos_accessibility_trusted", lambda: True)
    monkeypatch.setattr(onboarding, "AXDUMP", onboarding.AXDUMP.parent)
    code, lines = run_setup()
    assert code == 0
    assert any("macOS Accessibility permission is granted" in line for line in lines)
    assert any(line == "MCP command: uvx tiny-grounder@latest" for line in lines)


def test_setup_explains_macos_permission_without_opening_anything(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(onboarding, "macos_accessibility_trusted", lambda: False)
    code, lines = run_setup()
    assert code == 0
    assert any("System Settings > Privacy & Security > Accessibility" in line for line in lines)
    assert any("Screen Recording" in line for line in lines)
    assert any(line == "MCP command: uvx tiny-grounder@latest" for line in lines)


def test_setup_on_windows_uses_the_windows_extra_when_pywinauto_is_missing(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(onboarding, "windows_uia_available", lambda: (False, "the Windows-only pywinauto dependency is not installed"))
    code, lines = run_setup()
    assert code == 0
    command = 'uvx --from "tiny-grounder[windows]" tiny-grounder'
    assert any(line == f"MCP command: {command}" for line in lines)
    assert not any('"--desktop"' in line for line in lines)
    assert any("Windows extra" in line for line in lines)


def test_setup_on_unsupported_platform_keeps_the_single_web_command(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    code, lines = run_setup()
    assert code == 0
    assert any("not supported on linux" in line for line in lines)
    assert any("web control only" in line for line in lines)
    assert any(line == "MCP command: uvx tiny-grounder@latest" for line in lines)


def test_setup_rejects_obsolete_mode_flags():
    with pytest.raises(SystemExit):
        onboarding.setup_main(["--desktop"], input_func=lambda prompt: "", print_func=lambda line: None)
    with pytest.raises(SystemExit):
        onboarding.setup_main(["--no-desktop"], input_func=lambda prompt: "", print_func=lambda line: None)


def test_server_dispatches_setup_before_mcp_stdio(monkeypatch):
    seen = []
    monkeypatch.setattr(onboarding, "setup_main", lambda argv: seen.append(argv) or 0)
    import grounder_tool.server.mcp_app as mcp_app

    monkeypatch.setattr(mcp_app, "parse_args", lambda argv: pytest.fail("setup must not enter MCP server parsing"))
    assert main(["setup"]) == 0
    assert seen == [[]]


def _fake_main_runtime(monkeypatch):
    import grounder_tool.server.mcp_app as mcp_app

    installers = []
    cores = []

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
            self.kwargs = kwargs
            cores.append(self)

        def close(self):
            return None

    class FakeMCP:
        def run(self, transport):
            assert transport == "stdio"

    monkeypatch.setattr(mcp_app, "WebAdapter", FakeWebAdapter)
    monkeypatch.setattr(mcp_app, "GrounderCore", FakeCore)
    monkeypatch.setattr(mcp_app, "build_mcp", lambda core, **kwargs: (FakeMCP(), kwargs["pool"]))
    return mcp_app, installers, cores


def test_default_server_starts_web_and_desktop_expected_on_macos(monkeypatch, tmp_path):
    mcp_app, installers, cores = _fake_main_runtime(monkeypatch)
    helper = tmp_path / "macos" / ".build" / "release" / "axdump"
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr("grounder.extract.ax.AXDUMP", helper)
    assert mcp_app.main([]) == 0
    assert installers == ["started"]
    assert cores[0].kwargs["desktop_expected"] is True
    assert cores[0].kwargs["desktop_platform"] == "macos"
    assert "not built" in cores[0].kwargs["desktop_unavailable"]["detail"]
    assert cores[0].kwargs["default_platform"] == "web"


def test_untrusted_macos_desktop_is_unavailable_with_the_permission_remedy(monkeypatch, tmp_path):
    mcp_app, _installers, cores = _fake_main_runtime(monkeypatch)
    helper = tmp_path / "macos" / ".build" / "release" / "axdump"
    helper.parent.mkdir(parents=True)
    helper.write_text("")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr("grounder.extract.ax.AXDUMP", helper)
    monkeypatch.setattr(onboarding, "macos_accessibility_trusted", lambda: False)
    assert mcp_app.main([]) == 0
    assert cores[0].kwargs["desktop_expected"] is True
    assert "Accessibility permission is not granted" in cores[0].kwargs["desktop_unavailable"]["detail"]
    assert "Privacy & Security > Accessibility" in cores[0].kwargs["desktop_unavailable"]["action"]


def test_no_desktop_is_the_web_only_kill_switch(monkeypatch):
    mcp_app, installers, cores = _fake_main_runtime(monkeypatch)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert mcp_app.main(["--no-desktop"]) == 0
    assert installers == ["started"]
    assert cores[0].kwargs["desktop_expected"] is False
    assert cores[0].kwargs["desktop_unavailable"] is None


def test_desktop_flag_is_a_no_op_compatibility_alias(monkeypatch):
    mcp_app, _installers, cores = _fake_main_runtime(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    assert mcp_app.main(["--desktop"]) == 0
    assert cores[0].kwargs["desktop_expected"] is False


def test_default_platform_flag_reaches_the_core(monkeypatch):
    mcp_app, _installers, cores = _fake_main_runtime(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    assert mcp_app.main(["--default-platform", "desktop"]) == 0
    assert cores[0].kwargs["default_platform"] == "desktop"


def test_macos_setup_prints_the_exact_helper_build_path_when_missing(monkeypatch, tmp_path):
    helper = tmp_path / "macos" / ".build" / "release" / "axdump"
    monkeypatch.setattr(onboarding, "AXDUMP", helper)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(onboarding, "macos_accessibility_trusted", lambda: True)
    code, lines = run_setup()
    assert code == 0
    assert any(f"cd {tmp_path}/macos && swift build -c release" in line for line in lines)
    assert any("axdump helper is not built" in line for line in lines)
