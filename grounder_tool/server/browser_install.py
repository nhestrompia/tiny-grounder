"""Download Playwright's Chromium when it is missing, without blocking or corrupting the stdio server.

A new user's first page used to fail because the browser had not been installed, and a later Playwright upgrade could
bring the failure back. The download runs in a background thread from server start, so it is usually done before the
first page is opened. Nothing here writes to stdout: that stream carries the MCP protocol.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

LOG = logging.getLogger(__name__)

# Some clients abandon a tool call after 60 seconds, so a slower download is reported as retryable before that.
FIRST_CALL_WAIT_SECONDS = 45.0
INSTALL_TIMEOUT_SECONDS = 900.0
SKIP_VARIABLES = ("TINY_GROUNDER_SKIP_BROWSER_DOWNLOAD", "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD")
MANUAL_COMMAND = "uvx tiny-grounder@latest install-browser"


def download_disabled() -> bool:
    return any(os.environ.get(name, "").strip().casefold() not in {"", "0", "false"} for name in SKIP_VARIABLES)


def is_missing_browser(message: str) -> bool:
    return "Executable doesn't exist" in message


def is_missing_system_libraries(message: str) -> bool:
    return "missing dependencies to run browsers" in message or "error while loading shared libraries" in message


def install_command(headless: bool) -> list[str]:
    """Only the build this server will launch: Chromium's headless shell or the windowed one, never Google Chrome."""
    return [sys.executable, "-m", "playwright", "install", "chromium", "--only-shell" if headless else "--no-shell"]


def run_install(headless: bool) -> tuple[bool, str]:
    env = {**os.environ, "PLAYWRIGHT_SKIP_BROWSER_GC": "1"}  # never remove browsers another program installed
    try:
        done = subprocess.run(
            install_command(headless), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env=env, timeout=INSTALL_TIMEOUT_SECONDS, check=False, text=True, errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"{type(exc).__name__}: {exc}"[:300]
    lines = [line.strip() for line in done.stdout.splitlines() if line.strip()]
    reason = next((line for line in lines if "error" in line.casefold()), lines[-1] if lines else "")
    return done.returncode == 0, reason[:300]


def browsers_root() -> Path:
    configured = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")
    if configured == "0":
        return _driver_package() / ".local-browsers"
    if configured:
        return Path(configured)
    if sys.platform == "darwin":
        return Path.home() / "Library/Caches/ms-playwright"
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "ms-playwright"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ms-playwright"


def _driver_package() -> Path:
    import playwright

    return Path(playwright.__file__).parent / "driver" / "package"


def browser_installed(headless: bool) -> bool | None:
    """Whether the exact build Playwright will launch is present; None when its layout cannot be read."""
    name = "chromium-headless-shell" if headless else "chromium"
    try:
        listed = json.loads((_driver_package() / "browsers.json").read_text())["browsers"]
        revision = next(item["revision"] for item in listed if item["name"] == name)
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return None
    return (browsers_root() / f"{name.replace('-', '_')}-{revision}" / "INSTALLATION_COMPLETE").exists()


class BrowserInstaller:
    """One background download shared by every caller in this process."""

    def __init__(self, headless: bool = True, install=run_install) -> None:
        self.headless = headless
        self.error = ""
        self._install = install
        self._lock = threading.Lock()
        self._done: threading.Event | None = None

    def start(self) -> threading.Event:
        with self._lock:
            # A finished failure may be retried; a running download is joined.
            if self._done is None or (self._done.is_set() and self.error):
                self._done = threading.Event()
                self.error = ""
                threading.Thread(target=self._run, args=(self._done,), name="browser-download", daemon=True).start()
            return self._done

    def _run(self, done: threading.Event) -> None:
        LOG.info("downloading Chromium for tiny-grounder (first run only)")
        try:
            ok, reason = self._install(self.headless)
            self.error = "" if ok else (reason or "the download failed")
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            done.set()

    def start_if_missing(self) -> None:
        if not download_disabled() and browser_installed(self.headless) is False:
            self.start()

    def wait(self, timeout: float = FIRST_CALL_WAIT_SECONDS) -> bool:
        """Start or join the download. True when finished, False when still running; `error` holds a failure."""
        return self.start().wait(timeout)


__all__ = [
    "BrowserInstaller", "MANUAL_COMMAND", "browser_installed", "download_disabled", "install_command",
    "is_missing_browser", "is_missing_system_libraries", "run_install",
]
