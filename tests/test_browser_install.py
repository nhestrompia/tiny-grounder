"""First-run browser download: no manual step, no stdout noise, and a clear retryable message when it is slow."""

from __future__ import annotations

import threading

import pytest

from grounder_tool.server import browser_install, web
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.browser_install import BrowserInstaller, browser_installed, install_command

MISSING = "BrowserType.launch: Executable doesn't exist at /x/chrome-headless-shell"


@pytest.fixture(autouse=True)
def downloads_allowed(monkeypatch):
    for name in browser_install.SKIP_VARIABLES:
        monkeypatch.delenv(name, raising=False)


class FakeChromium:
    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        self.launches = 0

    def launch(self, headless):
        self.launches += 1
        if self.errors:
            raise web.PlaywrightError(self.errors.pop(0))
        return "browser"


def adapter(monkeypatch, errors, install):
    monkeypatch.setattr(web, "PlaywrightError", RuntimeError)
    out = web.WebAdapter(headless=True)
    chromium = FakeChromium(errors)
    out._playwright = type("P", (), {"chromium": chromium})()
    out.browser_installer = BrowserInstaller(True, install=install)
    return out, chromium


def test_missing_browser_is_downloaded_once_and_launched(monkeypatch):
    calls = []
    out, chromium = adapter(monkeypatch, [MISSING], lambda headless: (calls.append(headless) or True, ""))
    assert out._launch_browser() == "browser"
    assert calls == [True] and chromium.launches == 2


def test_present_browser_never_downloads(monkeypatch):
    out, chromium = adapter(monkeypatch, [], lambda headless: pytest.fail("must not download"))
    assert out._launch_browser() == "browser" and chromium.launches == 1


def test_other_launch_errors_are_not_mistaken_for_a_missing_browser(monkeypatch):
    out, _ = adapter(monkeypatch, ["Target closed"], lambda headless: pytest.fail("must not download"))
    with pytest.raises(RuntimeError, match="Target closed"):
        out._launch_browser()


def test_failed_download_explains_itself_and_can_be_retried(monkeypatch):
    results = [(False, "getaddrinfo ENOTFOUND"), (True, "")]
    out, _ = adapter(monkeypatch, [MISSING, MISSING], lambda headless: results.pop(0))
    with pytest.raises(AdapterError) as failed:
        out._launch_browser()
    assert failed.value.code == "browser_unavailable"
    assert "ENOTFOUND" in failed.value.detail and "install-browser" in failed.value.detail
    assert out._launch_browser() == "browser"


def test_slow_download_returns_a_retryable_error_and_is_joined_not_restarted(monkeypatch):
    release, calls = threading.Event(), []

    def install(headless):
        calls.append(1)
        release.wait(5)
        return True, ""

    out, _ = adapter(monkeypatch, [MISSING, MISSING], install)
    original = out.browser_installer.wait
    monkeypatch.setattr(out.browser_installer, "wait", lambda: original(0.01))
    with pytest.raises(AdapterError) as slow:
        out._launch_browser()
    assert slow.value.code == "browser_downloading"
    release.set()
    monkeypatch.setattr(out.browser_installer, "wait", lambda: original(5))
    assert out._launch_browser() == "browser"
    assert calls == [1]


def test_opt_out_and_missing_system_libraries_tell_the_user_what_to_run(monkeypatch):
    out, _ = adapter(monkeypatch, [MISSING], lambda headless: pytest.fail("must not download"))
    monkeypatch.setenv("TINY_GROUNDER_SKIP_BROWSER_DOWNLOAD", "1")
    with pytest.raises(AdapterError, match="install-browser"):
        out._launch_browser()
    out, _ = adapter(monkeypatch, ["Host system is missing dependencies to run browsers."], lambda headless: pytest.fail("no"))
    with pytest.raises(AdapterError, match="install-deps"):
        out._launch_browser()


def test_startup_check_matches_the_exact_revision(monkeypatch, tmp_path):
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    assert browser_installed(True) is False
    started = threading.Event()
    installer = BrowserInstaller(True, install=lambda headless: (started.set() or True, ""))
    installer.start_if_missing()
    assert started.wait(5)

    (tmp_path / "chromium_headless_shell-1").mkdir()
    (tmp_path / "chromium_headless_shell-1" / "INSTALLATION_COMPLETE").touch()
    assert browser_installed(True) is False, "an older build does not count"


def test_install_command_is_chromium_only_and_output_never_reaches_stdout(monkeypatch, capfd):
    assert install_command(True)[-2:] == ["chromium", "--only-shell"]
    monkeypatch.setattr(browser_install, "install_command", lambda headless: [
        browser_install.sys.executable, "-c", "print('noise'); raise SystemExit(1)",
    ])
    assert browser_install.run_install(True) == (False, "noise")
    assert capfd.readouterr().out == ""
