"""Interactive first-run setup for web-only versus consented native desktop control.

This module is intentionally separate from the stdio MCP server: setup owns stdin/stdout, while the server protocol owns
them after startup. It never opens an app, window or browser tab; permission checks are read-only.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import shlex
import sys
from collections.abc import Callable
from dataclasses import dataclass

from grounder.extract.ax import AXDUMP


@dataclass(frozen=True)
class DesktopStatus:
    supported: bool
    available: bool
    summary: str
    remedy: str = ""
    needs_windows_extra: bool = False


def macos_accessibility_trusted() -> bool | None:
    """Read-only AX trust probe; None means the platform API could not be queried."""
    if sys.platform != "darwin":
        return None
    try:
        framework = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        trusted = framework.AXIsProcessTrusted
        trusted.restype = ctypes.c_bool
        return bool(trusted())
    except (AttributeError, OSError):
        return None


def windows_uia_available() -> tuple[bool, str]:
    """Initialize the UIA backend without selecting or opening any window."""
    try:
        from pywinauto import Desktop
    except ImportError:
        return False, "the Windows-only pywinauto dependency is not installed"
    try:
        Desktop(backend="uia")
    except Exception as exc:
        return False, f"UI Automation could not initialize: {type(exc).__name__}: {exc}"
    return True, "UI Automation is available"


def detect_desktop(platform: str | None = None) -> DesktopStatus:
    """Detect whether native desktop control can work, without opening or enumerating user windows."""
    platform = sys.platform if platform is None else platform
    if platform == "darwin":
        trusted = macos_accessibility_trusted()
        helper_ready = AXDUMP.exists()
        helper_note = "" if helper_ready else "; the axdump helper is not built"
        remedies = []
        if not helper_ready:
            remedies.append(
                f"Build the preview helper once with: cd {shlex.quote(str(AXDUMP.parents[2]))} && swift build -c release."
            )
        if trusted is True:
            return DesktopStatus(
                True, helper_ready, "macOS Accessibility permission is granted" + helper_note,
                " ".join(remedies),
            )
        if trusted is False:
            remedies.append(
                "Open System Settings > Privacy & Security > Accessibility, enable the terminal app you run your agent from, "
                "then restart that terminal. For desktop screenshots/OCR, also enable it under Screen Recording."
            )
            return DesktopStatus(
                True, False, "macOS Accessibility permission is not granted to this terminal" + helper_note,
                " ".join(remedies),
            )
        remedies.append(
            "Open System Settings > Privacy & Security > Accessibility and enable the terminal app you run your agent from."
        )
        return DesktopStatus(
            True, False, "macOS Accessibility permission could not be checked" + helper_note,
            " ".join(remedies),
        )
    if platform == "win32":
        available, detail = windows_uia_available()
        remedy = ""
        if not available and "pywinauto" in detail:
            remedy = "Install the Windows extra, then use the printed uvx --from command."
        return DesktopStatus(True, available, detail, remedy, needs_windows_extra=not available and "pywinauto" in detail)
    return DesktopStatus(False, False, f"native desktop control is not supported on {platform}")


def server_command(*, desktop: bool, windows_extra: bool = False) -> str:
    if windows_extra:
        base = 'uvx --from "tiny-grounder[windows]" tiny-grounder'
    else:
        base = "uvx tiny-grounder@latest"
    return base + (" --desktop" if desktop else "")


def client_snippets(command: str) -> list[str]:
    parts = shlex.split(command)
    args = json.dumps(parts[1:])
    return [
        f"Claude Code: claude mcp add --scope user grounder -- {command}",
        f"Codex: codex mcp add grounder -- {command}",
        'Other MCP clients: {"command": "' + parts[0] + '", "args": ' + args + "}",
    ]


def ask_desktop_consent(input_func: Callable[[str], str] = input) -> bool:
    try:
        answer = input_func(
            "Enable native desktop control too? It can read, click and type in your real macOS/Windows apps. [y/N] "
        )
    except (EOFError, KeyboardInterrupt):
        return False
    return answer.strip().casefold() in {"y", "yes"}


def setup_main(
    argv: list[str] | None = None,
    *,
    input_func: Callable[[str], str] = input,
    print_func: Callable[[str], None] = print,
) -> int:
    parser = argparse.ArgumentParser(prog="tiny-grounder setup", description="choose a web-only or consented web+desktop MCP configuration")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--desktop", action="store_true", help="non-interactively consent to web plus native desktop control")
    group.add_argument("--no-desktop", action="store_true", help="non-interactively choose the default web-only configuration")
    args = parser.parse_args(argv)

    desktop = args.desktop or (not args.no_desktop and ask_desktop_consent(input_func))
    status = detect_desktop() if desktop else None
    windows_extra = bool(status and status.needs_windows_extra)
    command = server_command(desktop=desktop, windows_extra=windows_extra)

    print_func("tiny-grounder setup")
    print_func("Web control in Chromium is included in this configuration; the first-page Chromium download still runs automatically.")
    if not desktop:
        print_func("Selected: web only (the safe default). No native app control is exposed.")
    else:
        assert status is not None
        print_func("Selected: web plus native desktop control. You explicitly consent to control of real apps.")
        print_func(f"Platform check: {status.summary}.")
        if not status.supported:
            print_func("Desktop control is unavailable here, so use the web-only command instead.")
            command = server_command(desktop=False)
        elif status.remedy:
            print_func(status.remedy)
        if status.supported and not status.available:
            print_func("The command is still printed so you can install it now; desktop calls will report an error until the setup issue is fixed.")
        if status.needs_windows_extra:
            print_func("The printed command uses the Windows extra so pywinauto is installed.")
    print_func("")
    print_func(f"MCP command: {command}")
    for line in client_snippets(command):
        print_func(line)
    print_func("")
    print_func("Advanced: --desktop-only exposes native apps alone and never installs or starts Chromium; do not use it when web control is wanted.")
    return 0


__all__ = [
    "DesktopStatus", "ask_desktop_consent", "client_snippets", "detect_desktop", "macos_accessibility_trusted",
    "server_command", "setup_main", "windows_uia_available",
]
