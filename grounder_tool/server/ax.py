"""macOS Accessibility adapter backed by the project's Swift `axdump` binary.

Extraction and native input use the same deterministic AX traversal. Every referenced action carries the
recorded tag, label and screen-space bounds back into the Swift helper, so a changed native tree fails as a
stale reference instead of acting on whatever happens to occupy the old ordinal position.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from functools import partial
from typing import Any, ClassVar

from grounder.extract.ax import AXDUMP, AxdumpError, dump_page, run_ax_action
from grounder_tool.server.desktop_file_panel import is_native_file_panel
from grounder.extract.ax_process import AXHelper
from grounder.records import Element, Page
from grounder_tool.server.adapter import AdapterError, DesktopAdapter
from grounder_tool.server.desktop import coordinate_target, enforce_coordinate_safety, enforce_desktop_safety, resolve_declared_app
from grounder_tool.server.safety import CreatedDocumentRegistry, SafetyPolicy
from grounder_tool.server.visual import load_window_png, ocr_lines_in_frame_units
from grounder_tool.server.waits import wait_until

AX_CAPABILITIES: dict[str, bool] = {
    "surfaces": True,
    "open_app": True,
    "open_document": False,
    "open_window": True,
    "open_menu": True,
    "open_surface": True,
    "extract": True,
    "screenshot": True,
    "ocr": True,
    "click": True,
    "context_menu": True,
    "adjust": True,
    "type": True,
    "select_option": True,
    "set_checked": True,
    "select": True,
    "expand": True,
    "menu": True,
    "focus": True,
    "key": True,
    "back": False,
    "scroll": True,
    "click_at": False,
    "drag": True,
    "wait": True,
    "modal_ownership": False,
    "window_switch": True,
    "crop_bounds": True,
    "new_folder": True,
    "select_files": True,
    "move_files": True,
    "copy_files": True,
}

AX_FILE_OPS = frozenset({"new_folder", "select_files", "move_files", "copy_files"})

AX_OPEN_POLL_INTERVAL_SECONDS = 0.15
# Dispatches that can open another window or app (Cmd+O, Return on a file, a menu command).
AX_WINDOW_OPENING_OPS = frozenset({"key", "click", "menu"})

AX_CAPABILITY_NOTES: dict[str, str] = {
    "open_document": "macOS can open documents, but document targets are not yet attributed to one safe window",
    "select_option": "native popup and combo buttons support exact-value selection",
    "modal_ownership": "axdump does not yet expose modal ownership",
    "click_at": "coordinate input is gated behind the allow_desktop_click_at safety policy",
    "drag": "coordinate input is gated behind the allow_desktop_click_at safety policy",
    "new_folder": "Finder windows only",
    "select_files": "Finder windows only",
    "move_files": "Finder windows only",
    "copy_files": "Finder windows only",
}


def applescript_quoted(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def mac_activate_command(app: str) -> list[str]:
    return ["/usr/bin/osascript", "-e", f"tell application {applescript_quoted(app)} to activate"]


_RUNNING_APPS_SCRIPT = '''
tell application "System Events"
	set outText to ""
	repeat with p in (every process whose background only is false)
		set appName to name of p
		set titleText to ""
		try
			set winTitles to name of every window of p
			repeat with t in winTitles
				if t is not "" then set titleText to titleText & (character id 31) & t
			end repeat
		end try
		set outText to outText & appName & (character id 30) & titleText & (character id 29)
	end repeat
	return outText
end tell'''


def list_running_gui_apps(timeout: float = 6.0) -> list[dict[str, Any]]:
    """Visible GUI applications and their window titles through System Events.

    Output records are ``{app, windows}`` with the exact application name usable as an open target.
    Errors produce an empty list: app enumeration is advisory receipt context, never a hard failure."""
    try:
        proc = subprocess.run(
            ["/usr/bin/osascript", "-e", _RUNNING_APPS_SCRIPT],
            check=False, capture_output=True, text=True, timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    out: list[dict[str, Any]] = []
    for record in proc.stdout.split(chr(29)):
        record = record.strip().strip("\n")
        if not record:
            continue
        app, _, titles = record.partition(chr(30))
        app = app.strip()
        if not app:
            continue
        windows = [title.strip() for title in titles.split(chr(31)) if title.strip()]
        out.append({"app": app, "windows": windows[:3]})
    return out[:12]


def _slug(text: str) -> str:
    out = "".join(ch.lower() if ch.isalnum() else "-" for ch in text).strip("-")
    while "--" in out:
        out = out.replace("--", "-")
    return out or "app"


def _error_from_axdump(exc: AxdumpError) -> AdapterError:
    detail = str(exc).strip() or "AX action failed"
    prefix, sep, rest = detail.partition(":")
    known = {
        "stale_ref", "invalid_bounds", "disabled", "not_actionable", "not_found", "invalid_argument",
        "unsupported", "unavailable", "action_failed", "password_refused", "timeout", "transport_error",
        "permission_denied", "image_too_large",
    }
    if sep and prefix in known:
        return AdapterError(prefix, rest.strip() or detail, pre_dispatch=getattr(exc, "pre_dispatch", False))
    if exc.returncode == 2:
        remedy = (
            "grant Accessibility permission to the terminal or MCP client in System Settings > Privacy & Security > Accessibility, "
            "then restart it; grant Screen Recording too for screenshots/OCR"
        )
        return AdapterError("permission_denied", f"{detail}; {remedy}" if detail else remedy)
    if exc.returncode == 3:
        return AdapterError("unavailable", detail)
    return AdapterError("action_failed", detail)


def _occlusion_recovery(detail: str, surface: str) -> dict[str, Any] | None:
    """Translate axdump's fixed refusal prefixes without interpreting window titles as calls."""
    if detail.startswith("the referenced element is blocked by a modal sheet;"):
        return {
            "action": "inspect the modal sheet before interacting with the blocked control",
            "next_call": {"tool": "snapshot", "arguments": {"surface": surface}},
        }
    prefix = "the referenced element is covered by "
    if not detail.startswith(prefix):
        return None
    blocker = detail[len(prefix):]
    if blocker.startswith("a modal or overlay in the same window;"):
        action = "inspect the overlay before interacting with the covered control"
    elif blocker.startswith("application modal window '"):
        action = "inspect the application's modal dialog before returning to the target"
    elif blocker.startswith(("application window '", "another window of the same application;")):
        action = "check the application's windows and bring the intended one forward"
    else:
        action = "check which window covers the target before bringing the target forward"
    # The default MCP profile exposes the window inventory through snapshot.
    return {"action": action, "next_call": {"tool": "snapshot", "arguments": {"surface": surface}}}


def capture_bounds(window_info: dict[str, Any]) -> list[float]:
    """Bounds of the composited window capture: the owner plus any attached sheet area."""
    surface = window_info.get("surface_bounds")
    source = surface if isinstance(surface, list) and len(surface) == 4 else window_info.get("bounds")
    return [float(v) for v in (source or [])]


def public_window_descriptors(app: str, raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Compact, agent-actionable descriptions of the app's titled AX windows.

    Minimized windows are omitted because activating their exact target would change window state merely to
    discover it. Duplicate titles are still shown, but marked ambiguous rather than pretending an exact
    `App::title` target can distinguish them.
    """
    rows = raw.get("windows") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        return []
    entries: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict) or row.get("minimized") is True:
            continue
        title = str(row.get("title") or "").strip()
        if not title:
            continue
        subrole = str(row.get("subrole") or "")
        entry: dict[str, Any] = {"title": title, "target": f"{app}::{title}"}
        if row.get("focused") is True:
            entry["focused"] = True
        if row.get("main") is True:
            entry["main"] = True
        if row.get("modal") is True:
            entry["modal"] = True
        if subrole and subrole != "AXStandardWindow":
            entry["kind"] = subrole.removeprefix("AX").lower()
        entries.append(entry)
    counts: dict[str, int] = {}
    for entry in entries:
        counts[entry["title"]] = counts.get(entry["title"], 0) + 1
    for entry in entries:
        if counts.get(entry["title"], 0) > 1:
            entry["ambiguous"] = True
    return entries[:8]


class AXAdapter(DesktopAdapter):
    """Live macOS adapter for application windows extracted through axdump.

    `opener`, `dumper` and `action_runner` are injectable so tests never depend on host state. `declared_apps`
    is the host task's explicit application scope; every app opened through the adapter is added to it. An
    action may name another application only through `target_app` plus `allow_cross_app=true`.
    """

    name = "ax"
    capabilities: ClassVar[dict[str, bool]] = dict(AX_CAPABILITIES)
    capability_notes: ClassVar[dict[str, str]] = dict(AX_CAPABILITY_NOTES)

    def __init__(
        self,
        *,
        opener: Callable[[str], None] | None = None,
        dumper: Callable[..., Page] | None = None,
        action_runner: Callable[..., dict[str, Any]] | None = None,
        window_lister: Callable[..., dict[str, Any]] | None = None,
        app_lister: Callable[[], list[dict[str, Any]]] | None = None,
        axdump_binary: Path = AXDUMP,
        manual_accessibility: bool = True,
        declared_apps: Iterable[str] = (),
        open_timeout: float = 5.0,
        safety_policy: SafetyPolicy | None = None,
    ) -> None:
        self.opener = opener
        self.axdump_binary = axdump_binary
        self.manual_accessibility = manual_accessibility
        self._helper = AXHelper(binary=axdump_binary)
        # Per-call capture of the helper cache side channel: thread-local so concurrent snapshots or
        # actions on different surfaces can never read each other's metadata.
        self._helper_cache_local = threading.local()
        # The walk generation currently held by the persistent helper. A dump for one surface evicts
        # every other surface's generation, so cached_action_available compares against this value.
        self._active_walk = ""
        # A local sequence orders observations even with a coarse clock or a
        # walkless helper reply. Native target validation still uses _active_walk.
        self.walk_generation = 0
        self.dumper = dumper if dumper is not None else partial(
            dump_page, binary=axdump_binary, runner=self._helper_run_capture,
            manual_accessibility=manual_accessibility,
        )
        self.action_runner = action_runner
        self.window_lister = window_lister
        self.app_lister = app_lister
        self._app_listing_enabled = app_lister is not None or dumper is None
        self._desktop_apps_cache: tuple[float, list[dict[str, Any]]] = (0.0, [])
        # A custom dumper belongs to an offline fixture/test double. Never use the real helper behind its
        # back to inspect host windows; production uses the default dumper and may list windows explicitly.
        self._window_listing_enabled = window_lister is not None or dumper is None
        self.declared_apps = {str(app) for app in declared_apps if str(app).strip()}
        self.open_timeout = open_timeout
        self._surfaces: dict[str, dict[str, Any]] = {}
        self._counter = 1
        self._last_pages: dict[str, Page] = {}
        self._reopened_apps: set[str] = set()
        self._replaced_surfaces: set[str] = set()
        # Window inventory captured right before a dispatch that can open windows (see opened_since_dispatch).
        self._dispatch_windows: dict[str, set[tuple[str, str]]] = {}
        self.safety_policy = safety_policy or SafetyPolicy.default()
        self.created_documents = CreatedDocumentRegistry()
        self.capabilities = dict(self.capabilities, click_at=self.safety_policy.allow_desktop_click_at, drag=self.safety_policy.allow_desktop_click_at)

    def _helper_run_capture(self, target: list[str], binary=AXDUMP, timeout: float = 30.0) -> dict[str, Any]:
        """Run one helper request and retain the cache side channel whose operation unwraps it."""
        result, metadata = self._helper.run_detailed(target, binary=binary, timeout=timeout)
        self._helper_cache_local.metadata = metadata
        # Every successful non-act dump rotates the helper generation, including the readiness probes
        # inside open_target; keep the active walk in sync here so it never goes stale between snapshots.
        if "--act" not in target:
            walk = metadata.get("walk")
            if isinstance(walk, str) and walk:
                self._active_walk = walk
            else:
                # A walkless dump (error tolerance, partial result) leaves nothing verifiable behind.
                self._active_walk = ""
        return result

    def _take_helper_cache(self) -> dict[str, Any]:
        """Read and clear the cache metadata of the helper run that just completed on this thread."""
        metadata = getattr(self._helper_cache_local, "metadata", None) or {}
        self._helper_cache_local.metadata = {}
        return metadata

    def _open_mac_app(self, app: str) -> None:
        if self.opener is not None:
            self.opener(app)
            return
        if sys.platform != "darwin":
            raise AdapterError("unsupported", "the AX adapter requires macOS")
        # Activate through the native helper instead of AppleScript: application-targeted osascript
        # activation can hang for Finder even while the process is healthy. `open -a` is used only for
        # missing apps and for running apps with no window, because document apps may answer its reopen
        # event with a blank document; when the app shows no window that new window is what was asked for.
        try:
            activated = self._helper.run(["--app", app, "--activate-only"], binary=self.axdump_binary, timeout=2.0)
        except AxdumpError as exc:
            detail = str(exc).strip()
            if "no running app" not in detail:
                raise AdapterError("open_failed", detail or f"could not activate app {app!r}") from exc
        else:
            pid = int(activated.get("pid") or 0) if isinstance(activated, dict) else 0
            if self._visible_window_count(app, pid or None) == 0:
                # A running app with no open window (Finder after its last window closed, a document app
                # with every document closed) ignores activation. `open -a` sends it the reopen event, the
                # same as clicking its Dock icon, which makes it show a window.
                self._run_open_a(app)
                wait_until(lambda: self._visible_window_count(app, pid or None) != 0, 3.0, interval=AX_OPEN_POLL_INTERVAL_SECONDS)
                self._reopened_apps.add(app)
            return
        self._run_open_a(app)

    @staticmethod
    def _run_open_a(app: str) -> None:
        try:
            proc = subprocess.run(["/usr/bin/open", "-a", app], check=False, capture_output=True, text=True, timeout=5)
        except subprocess.TimeoutExpired as exc:
            raise AdapterError("open_failed", "open -a timed out after 5s") from exc
        if proc.returncode != 0:
            raise AdapterError("open_failed", proc.stderr.strip() or f"could not open app {app!r}")

    def _visible_window_count(self, app: str, pid: int | None) -> int | None:
        """Non-minimised AX windows of the app, or None when they cannot be listed (never guess zero)."""
        target = (["--pid", str(pid)] if pid else ["--app", app]) + ["--list-windows"]
        try:
            raw = self._helper.run(target, binary=self.axdump_binary, timeout=3.0)
        except (AxdumpError, OSError, RuntimeError):
            return None
        rows = raw.get("windows") if isinstance(raw, dict) else None
        if not isinstance(rows, list):
            return None
        return sum(1 for row in rows if isinstance(row, dict) and row.get("minimized") is not True)

    _APPLICATION_DIRS: ClassVar[tuple[str, ...]] = (
        "/Applications", "/Applications/Utilities", "/System/Applications", "/System/Applications/Utilities",
        "/System/Library/CoreServices", "~/Applications",
    )

    def known_app_name(self, name: str) -> str:
        """The exact name of a running or installed app that ``name`` names, ignoring case, else ""."""
        wanted = " ".join(str(name or "").casefold().split())
        if not wanted:
            return ""
        for entry in self.desktop_apps():
            app = str(entry.get("app") or "")
            if " ".join(app.casefold().split()) == wanted:
                return app
        if self.opener is not None or sys.platform != "darwin":
            return ""
        for directory in self._APPLICATION_DIRS:
            try:
                names = os.listdir(os.path.expanduser(directory))
            except OSError:
                continue
            for entry in names:
                if entry.endswith(".app") and " ".join(entry[:-4].casefold().split()) == wanted:
                    return entry[:-4]
        return ""


    def surfaces(self) -> list[dict[str, Any]]:
        return [dict(info, supported_operations=self.supported_operations()) for info in self._surfaces.values()]

    def _register(self, app: str, window_title: str = "", pid: int | None = None) -> str:
        base = f"ax-{_slug(app)}"
        if window_title:
            base = f"{base}-{_slug(window_title)}"
        sid = base
        while sid in self._surfaces and (
            self._surfaces[sid].get("app") != app
            or self._surfaces[sid].get("window_title", "") != window_title
            or self._surfaces[sid].get("pid") != pid
        ):
            sid = f"{base}-{self._counter}"
            self._counter += 1
        if sid not in self._surfaces:
            self._surfaces[sid] = {
                "id": sid,
                "kind": "desktop.window",
                "parent": None,
                "title": window_title or app,
                "app": app,
                "window_title": window_title,
                "pid": pid,
                "active": True,
                "adapter": self.name,
            }
        self.declared_apps.add(app)
        for info in self._surfaces.values():
            info["active"] = info["id"] == sid
        return sid


    def take_window_replaced(self, surface: str) -> bool:
        """Whether the last open showed a new window for this already registered surface (once).

        A running app with no windows is reopened by ``open``; its surface id stays the same, so the caller
        must not serve the page it extracted from the window that has since closed."""
        if surface in self._replaced_surfaces:
            self._replaced_surfaces.discard(surface)
            return True
        return False

    def _restore_surfaces(self, previous: dict[str, dict[str, Any]]) -> None:
        """Undo a tentative registration: drop surfaces added since ``previous`` and restore active flags."""
        for sid in [sid for sid in self._surfaces if sid not in previous]:
            self._surfaces.pop(sid, None)
            self._last_pages.pop(sid, None)
        for sid, info in previous.items():
            if sid in self._surfaces:
                self._surfaces[sid]["active"] = bool(info.get("active"))

    def register_created_document(self, app: str, window_title: str, path: str = "") -> None:
        """Declare an unsaved document created through this adapter as safe for its own discard action."""
        self.created_documents.register(app, window_title, path)

    def register_process(self, pid: int, app: str, window_title: str) -> str:
        """Register an already running, caller-isolated process without activating another copy of the app."""
        if pid <= 0 or not app.strip() or not window_title.strip():
            raise AdapterError("invalid_argument", "register_process requires a positive pid, app and exact window title")
        return self._register(app.strip(), window_title.strip(), pid)

    def open_frontmost(self) -> str:
        try:
            result = self._helper.run(["--frontmost", "--activate-only"], binary=self.axdump_binary, timeout=2.0)
        except AxdumpError as exc:
            raise _error_from_axdump(exc) from exc
        app = str(result.get("name") or "").strip()
        pid = int(result.get("pid") or 0)
        if not app or pid <= 0:
            raise AdapterError("open_failed", "no frontmost application is observable")
        return self._register(app, pid=pid)

    def _list_apps_fast(self) -> list[dict[str, Any]] | None:
        """Running GUI apps through the native helper's single window-server call, or None when unavailable.

        The System Events osascript fallback enumerates every application's windows over per-process Apple
        events and routinely costs seconds on a busy desktop; the helper answers in milliseconds."""
        if self.app_lister is not None:
            return None
        try:
            raw = self._helper.run(["--list-apps"], binary=self.axdump_binary, timeout=2.0)
        except (AxdumpError, OSError, RuntimeError):
            return None
        rows = raw.get("apps") if isinstance(raw, dict) else None
        if not isinstance(rows, list):
            return None
        out: list[dict[str, Any]] = []
        for row in rows:
            if isinstance(row, dict) and str(row.get("app") or "").strip():
                out.append({"app": str(row["app"]).strip(), "windows": [str(t) for t in row.get("windows") or []]})
        return out

    def desktop_apps(self) -> list[dict[str, Any]]:
        """Other visible GUI applications with their window titles, as compact open targets.

        Cached briefly so back-to-back receipts stay cheap; enumeration errors yield an empty list because
        this is advisory context. Each entry carries ``target`` — the exact value ``open`` accepts."""
        if not self._app_listing_enabled:
            return []
        now = time.monotonic()
        cached_at, cached = self._desktop_apps_cache
        if cached and now - cached_at < 4.0:
            return [dict(entry) for entry in cached]
        try:
            raw = self._list_apps_fast()
            if raw is None:
                raw = self.app_lister() if self.app_lister is not None else list_running_gui_apps()
        except (OSError, RuntimeError):
            return [dict(entry) for entry in cached]
        entries: list[dict[str, Any]] = []
        for row in raw if isinstance(raw, list) else []:
            if not isinstance(row, dict):
                continue
            app = str(row.get("app") or "").strip()
            if not app:
                continue
            entry: dict[str, Any] = {"app": app, "target": app}
            titles = [str(title).strip() for title in row.get("windows") or [] if str(title).strip()]
            if titles:
                entry["windows"] = titles[:3]
            entries.append(entry)
        entries = entries[:12]
        if entries:
            self._desktop_apps_cache = (now, entries)
        return [dict(entry) for entry in entries]

    def list_windows(self, app: str, pid: int | None = None) -> list[dict[str, Any]]:
        """Read the app's current titled windows without disturbing focus or invalidating action caches."""
        if not self._window_listing_enabled:
            return []
        target = (["--pid", str(pid)] if pid is not None else ["--app", app]) + ["--list-windows"]
        try:
            if self.window_lister is not None:
                raw = self.window_lister(app=app, pid=pid)
            else:
                raw = self._helper.run(target, binary=self.axdump_binary, timeout=3.0)
        except (AxdumpError, OSError, RuntimeError):
            return []
        return public_window_descriptors(app, raw)

    def _refresh_window_descriptors(self, info: dict[str, Any]) -> None:
        if not self._window_listing_enabled:
            return
        app = str(info.get("app") or "")
        if not app:
            return
        windows = self.list_windows(app, int(info["pid"]) if info.get("pid") else None)
        if windows:
            info["windows"] = windows
        else:
            info.pop("windows", None)

    def open_target(self, kind: str, target: str, disposition: str = "current") -> str:
        if kind == "surface":
            if target not in self._surfaces:
                raise AdapterError("unknown_surface", f"unknown AX surface {target!r}")
            self.act(target, {"op": "focus"}, None)
            # Opening a known surface makes it the one untargeted calls address, as opening an app does.
            for info in self._surfaces.values():
                info["active"] = info["id"] == target
            return target
        if kind == "menu":
            surface = next((sid for sid, info in self._surfaces.items() if info.get("active")), None)
            if surface is None:
                raise AdapterError("unknown_surface", "no AX surface is open for a menu target")
            self.act(surface, {"op": "menu", "path": target}, None)
            return surface
        if kind == "window":
            app, sep, window_title = target.partition("::")
            app, window_title = app.strip(), window_title.strip()
            if not sep or not app or not window_title:
                raise AdapterError("invalid_argument", "window targets use the form 'App::exact window title'")
            self._open_mac_app(app)
            reopened = app in self._reopened_apps
            self._reopened_apps.discard(app)
            previous = {sid: dict(info) for sid, info in self._surfaces.items()}
            surface = self._register(app, window_title)
            last_error: Exception | None = None

            def window_ready() -> bool:
                nonlocal last_error
                try:
                    self.snapshot(surface)
                    return True
                except Exception as exc:  # window creation is asynchronous; keep the concrete error for the final message
                    last_error = exc
                    return False

            if not wait_until(window_ready, self.open_timeout, interval=AX_OPEN_POLL_INTERVAL_SECONDS):
                # Never leave the missing window registered or active: later untargeted calls would all bind
                # to it and fail with the same "no accessible window titled ..." error.
                self._restore_surfaces(previous)
                detail = str(last_error) if last_error else "the exact window did not appear"
                titles = [str(item.get("title")) for item in self.list_windows(app) if item.get("title")]
                listed = f"; its open windows are {titles!r}" if titles else ""
                raise AdapterError("open_failed", f"{app!r} window {window_title!r} did not become observable: {detail}{listed}")
            if reopened and surface in previous:
                self._replaced_surfaces.add(surface)
            self.act(surface, {"op": "focus"}, None)
            return surface
        if kind != "app":
            capability = f"open_{kind}"
            raise AdapterError("unsupported", self.capability_notes.get(capability, f"opening {kind} targets is unsupported"))
        app = target.strip()
        if not app:
            raise AdapterError("invalid_argument", "app target is empty")
        self._open_mac_app(app)
        existing = next((sid for sid, info in self._surfaces.items() if info.get("app") == app and not info.get("window_title")), None)
        if existing is not None:
            for info in self._surfaces.values():
                info["active"] = info["id"] == existing
            if app in self._reopened_apps:
                self._reopened_apps.discard(app)
                self._last_pages.pop(existing, None)
                self._replaced_surfaces.add(existing)
            return existing
        self._reopened_apps.discard(app)
        last_error: Exception | None = None

        def app_ready() -> bool:
            nonlocal last_error
            try:
                self._walk(app=app)
                return True
            except Exception as exc:  # app launch is asynchronous; keep the concrete error for the final message
                last_error = exc
                return False

        if not wait_until(app_ready, self.open_timeout, interval=AX_OPEN_POLL_INTERVAL_SECONDS):
            detail = str(last_error) if last_error else "the application did not expose a window"
            raise AdapterError("open_failed", f"{app!r} did not become observable: {detail}")
        return self._register(app)

    def _walk(self, **kwargs: Any) -> Page:
        # Even a failed or uncommitted walk may displace the helper's last tree.
        self.walk_generation += 1
        return self.dumper(**kwargs)

    def snapshot(self, surface: str) -> Page:
        info = self._surfaces.get(surface)
        if info is None:
            raise AdapterError("unknown_surface", f"unknown AX surface {surface!r}")
        kwargs: dict[str, Any] = {"pid": int(info["pid"])} if info.get("pid") else {"app": str(info["app"])}
        if info.get("window_title"):
            kwargs["window_title"] = str(info["window_title"])
        self._take_helper_cache()
        try:
            page = self._walk(**kwargs)
        except AxdumpError as exc:
            # A failed dump exports no generation; any previously recorded walk is unverifiable now.
            self._active_walk = ""
            raise _error_from_axdump(exc) from exc
        walk = self._take_helper_cache().get("walk")
        if isinstance(walk, str) and walk:
            info["cache_walk"] = walk
            self._active_walk = walk
        else:
            info.pop("cache_walk", None)
            self._active_walk = ""
        info["title"] = page.title or str(info.get("window_title") or info["app"])
        self._refresh_window_descriptors(info)
        # The Swift schema predates live references. Extraction order is deterministic, so expose stable
        # per-snapshot node ids rather than silently dropping refs in the platform-neutral core.
        for element in page.elements:
            if not element.node_id:
                element.node_id = f"ax{element.id}"
        self._last_pages[surface] = page
        return page

    def _element_for_action(self, surface: str, node_id: str | None) -> Element | None:
        if node_id is None:
            return None
        page = self._last_pages.get(surface) or self.snapshot(surface)
        element = next((item for item in page.elements if item.node_id == node_id), None)
        if element is None:
            raise AdapterError("stale_ref", f"node {node_id!r} is absent from the current AX snapshot")
        return element

    def _run_action(
        self,
        app: str,
        action: dict[str, Any],
        node_id: str | None,
        element: Element | None,
        window_title: str = "",
        pid: int | None = None,
        cache_walk: str = "",
    ) -> dict[str, Any]:
        expected = None
        if element is not None:
            expected = {"tag": element.tag, "label": element.text, "bounds": list(element.abs_box)}
        if self.action_runner is not None:
            kwargs = dict(
                app=app, action=dict(action), node_id=node_id, expected=expected, window_title=window_title, pid=pid,
            )
            if cache_walk:
                kwargs["cache_walk"] = cache_walk
            if not self.manual_accessibility:
                kwargs["manual_accessibility"] = False
            return self.action_runner(**kwargs)
        if sys.platform != "darwin":
            raise AdapterError("unsupported", "the AX adapter requires macOS")
        self._take_helper_cache()
        try:
            result = run_ax_action(
                app, action, node_id=node_id, expected=expected, window_title=window_title, pid=pid,
                cache_walk=cache_walk, manual_accessibility=self.manual_accessibility,
                binary=self.axdump_binary, runner=self._helper_run_capture,
            )
            action_metadata = self._take_helper_cache()
            if "hit" in action_metadata:
                result = dict(result)
                result["cache_hit"] = action_metadata["hit"] is True
            return result
        except AxdumpError as exc:
            raise _error_from_axdump(exc) from exc

    def act(self, surface: str, action: dict[str, Any], node_id: str | None = None) -> dict[str, Any]:
        info = self._surfaces.get(surface)
        if info is None:
            raise AdapterError("unknown_surface", f"unknown AX surface {surface!r}")
        op = str(action.get("op", ""))
        if not self.capabilities.get(op):
            raise AdapterError("unsupported", self.capability_notes.get(op, f"AX action {op!r} is not implemented"))
        if op in AX_FILE_OPS:
            try:
                return self._finder_file_op(surface, info, action)
            except AdapterError as exc:
                # A refusal in one native step cannot establish that the whole composite
                # failed before dispatch. Never instruct the caller to blindly replay it.
                exc.pre_dispatch = False
                if exc.code == "invalid_bounds" and not exc.recovery:
                    exc.recovery = _occlusion_recovery(exc.detail, surface)
                raise
        element = self._element_for_action(surface, node_id)
        enforce_desktop_safety(
            element,
            action,
            self.safety_policy,
            app=str(info["app"]),
            window_title=str(info.get("window_title") or ""),
            created_documents=self.created_documents,
        )
        if op == "drag" and "x" not in action and action.get("_to_node_id"):
            action = self._ref_drag_action(surface, info, action, element)
        if op in {"click_at", "drag"}:
            frame, x, y = coordinate_target(action)
            page = self._last_pages.get(surface) or self.snapshot(surface)
            enforce_coordinate_safety(
                page, frame, x, y, self.safety_policy,
                app=str(info["app"]), window_title=str(info.get("window_title") or ""),
                created_documents=self.created_documents,
                op=op,
            )
            if op == "drag":
                enforce_coordinate_safety(
                    page, frame, float(action.get("to_x")), float(action.get("to_y")), self.safety_policy,
                    app=str(info["app"]), window_title=str(info.get("window_title") or ""),
                    created_documents=self.created_documents,
                    op=op,
                )
        target_app = resolve_declared_app(str(info["app"]), action, self.declared_apps)
        before_page = self._last_pages.get(surface)
        before = {"title": before_page.title if before_page else info.get("title", ""), "url": before_page.url if before_page else ""}
        window_title = str(info.get("window_title") or "") if target_app == str(info["app"]) else ""
        if op in {"click_at", "drag"} and not window_title and before_page is not None and before_page.title:
            # The Swift side verifies pid/id/bounds/focus regardless; the exact extracted title additionally
            # prevents acting on an anonymous sibling that happens to be focused.
            window_title = str(before_page.title)
        pid = int(info["pid"]) if info.get("pid") and target_app == str(info["app"]) else None
        cache_walk = (str(info.get("cache_walk") or "")
                      if node_id and target_app == str(info["app"]) and info.get("cache_walk") == self._active_walk
                      else "")
        if op in {"type", "fill"} and "prefer_physical" not in action:
            panel_page = self._last_pages.get(surface)
            if panel_page is not None and is_native_file_panel(panel_page):
                # Sandboxed save/open panels host their fields in a remote service process where
                # pid-directed Unicode events die unpredictably. HID-tap physical keys follow keyboard
                # focus across that boundary, so the Swift side should type physically first.
                action = dict(action)
                action["prefer_physical"] = True
        self._dispatch_windows.pop(surface, None)
        if op in AX_WINDOW_OPENING_OPS and self._app_listing_enabled:
            inventory = self._window_inventory()
            if inventory is not None:
                self._dispatch_windows[surface] = inventory

        def dispatch_target(spec: dict[str, Any], target_id: str | None, target: Element | None) -> dict[str, Any]:
            try:
                return self._run_action(target_app, spec, target_id, target, window_title, pid, cache_walk)
            except AdapterError as exc:
                if exc.code == "invalid_bounds" and not exc.recovery:
                    exc.recovery = _occlusion_recovery(exc.detail, surface)
                raise

        try:
            result = dispatch_target(action, node_id, element)
        except AdapterError as exc:
            row = self._row_backing_element(surface, element) if op == "click" and exc.code == "not_actionable" else None
            if row is None:
                raise
            # A list/outline row's text or cell rarely supports AXPress (System Settings sidebar labels);
            # choosing the row is what the click means, so select the owning row instead.
            result = dispatch_target({"op": "select"}, row.node_id, row)
            result = dict(result, method=f"{result.get('method', 'AX')} (row select fallback)")
        if action.get("discard_created_document") is True:
            self.created_documents.discard(str(info["app"]), str(info.get("window_title") or ""))
        after = dict(before)
        outcome = {
            "before": before,
            "after": after,
            "dispatched_at": time.time(),
            "method": result.get("method", "AX"),
        }
        for key in ("window_open", "window_changed", "cache_hit"):
            if key in result:
                outcome[key] = result[key]
        return outcome

    def _ref_drag_action(self, surface: str, info: dict[str, Any], action: dict[str, Any], source: Element | None) -> dict[str, Any]:
        """Turn a ref-to-ref drag into the validated coordinate drag between the two element centres.

        The frame comes from a fresh window-info binding (pid, CG window id, interaction bounds), so the
        helper re-proves the same window identity, focus and non-occlusion it requires for screenshot
        coordinates; the source ref is still validated by tag, label and bounds before the mouse moves."""
        target = self._element_for_action(surface, str(action.get("_to_node_id") or ""))
        if source is None or target is None:
            raise AdapterError("invalid_argument", "drag requires a source ref and a to_ref on the same surface")
        enforce_desktop_safety(
            target, action, self.safety_policy, app=str(info["app"]),
            window_title=str(info.get("window_title") or ""), created_documents=self.created_documents,
        )
        window = self._window_info(surface)
        origin = capture_bounds(window)
        if len(origin) != 4 or origin[2] <= 0 or origin[3] <= 0:
            raise AdapterError("invalid_bounds", "the window has no frame to drag within")

        def centre(element: Element) -> tuple[float, float]:
            box = [float(v) for v in element.abs_box]
            return box[0] + box[2] / 2 - origin[0], box[1] + box[3] / 2 - origin[1]

        x, y = centre(source)
        to_x, to_y = centre(target)
        out = {key: value for key, value in action.items() if key not in {"to_ref", "_to_node_id"}}
        out.update({
            "x": x, "y": y, "to_x": to_x, "to_y": to_y,
            "_coordinate_frame": {
                "scope": "window", "viewport": [origin[2], origin[3]], "window_bounds": origin,
                "pid": int(window["pid"]), "window_id": int(window["window_id"]),
            },
        })
        return out

    def _window_inventory(self) -> set[tuple[str, str]] | None:
        """Every visible (app, window title) pair, plus (app, "") for each app, uncached; None if unlistable."""
        try:
            raw = self._list_apps_fast()
            if raw is None:
                raw = self.app_lister() if self.app_lister is not None else list_running_gui_apps()
        except (OSError, RuntimeError):
            return None
        if not isinstance(raw, list):
            return None
        out: set[tuple[str, str]] = set()
        for row in raw:
            if not isinstance(row, dict) or not str(row.get("app") or "").strip():
                continue
            app = str(row["app"]).strip()
            out.add((app, ""))
            out.update((app, str(title).strip()) for title in row.get("windows") or [] if str(title).strip())
        return out

    def opened_since_dispatch(self, surface: str) -> list[dict[str, Any]]:
        """Windows and apps that appeared since the last window-opening dispatch on ``surface`` (once).

        Cmd+O in Finder opens the document in another app; the Finder-scoped receipt alone looked like
        nothing happened. The caller reports these with an open target so the agent switches directly."""
        before = self._dispatch_windows.pop(surface, None)
        if before is None:
            return []
        after = self._window_inventory()
        if after is None:
            return []
        own_app = str((self._surfaces.get(surface) or {}).get("app") or "")
        own_title = str((self._last_pages.get(surface).title if self._last_pages.get(surface) else "") or "")
        new_apps = {app for app, title in after - before if not title}
        opened: list[dict[str, Any]] = []
        for app, title in sorted(after - before):
            if not title and any(a == app and t for a, t in after - before):
                continue  # the app's new window entry names it better
            if app == own_app and title == own_title:
                continue
            entry: dict[str, Any] = {"app": app}
            if title:
                entry["window"] = title
                entry["target"] = f"{app}::{title}"
            else:
                entry["target"] = app
            if app in new_apps:
                entry["launched"] = True
            opened.append(entry)
        if opened:
            self._desktop_apps_cache = (0.0, [])
        return opened[:4]

    # ---- Finder file operations ----------------------------------------------------------

    @staticmethod
    def _norm_name(text: Any) -> str:
        return " ".join(str(text or "").casefold().split())

    def _finder_items(self, page: Page) -> dict[str, Element | None]:
        """Index authoritative row names, retaining collisions as ambiguous."""
        by_id = {element.id: element for element in page.elements}
        items: dict[str, Element | None] = {}
        for collection in page.collections:
            if self._norm_name(collection.label) == "sidebar":
                continue
            for row in collection.rows:
                element = next((by_id[i] for i in row.actions if i in by_id and by_id[i].node_id), None)
                if element is None:
                    # An unaddressable row may be selected or clash with the paste.
                    # Retain the uncertainty even if the row has no usable label.
                    items[self._norm_name(row.key)] = None
                    continue
                for name in (row.key, element.text):
                    key = self._norm_name(name)
                    if key:
                        if key in items and items[key] is not element:
                            items[key] = None
                        else:
                            items[key] = element
        return items

    def _finder_match(self, items: dict[str, Element | None], name: str) -> Element | None:
        wanted = self._norm_name(name)
        if wanted in items:
            return items[wanted]
        # A visible stem cannot establish an explicitly requested extension.
        if "." in wanted:
            return None
        candidates = [item for key, item in items.items() if "." in key and key.rsplit(".", 1)[0] == wanted]
        if any(item is None for item in candidates):
            return None
        unique = {id(item): item for item in candidates}
        return next(iter(unique.values())) if len(unique) == 1 else None

    def _finder_run(self, surface: str, info: dict[str, Any], action: dict[str, Any], element: Element | None = None) -> dict[str, Any]:
        pid = int(info["pid"]) if info.get("pid") else None
        node = element.node_id if element is not None else None
        cache_walk = str(info.get("cache_walk") or "") if node and info.get("cache_walk") == self._active_walk else ""
        return self._run_action(str(info["app"]), action, node, element, str(info.get("window_title") or ""), pid, cache_walk)

    def _finder_view_complete(self, page: Page) -> bool:
        listings = [c for c in page.collections if self._norm_name(c.label) != "sidebar"]
        return bool(listings) and not getattr(page, "_grounder_partial_tree", False) and all(
            c.coverage.get("complete") is True for c in listings
        )

    def _finder_select(
        self, surface: str, info: dict[str, Any], names: list[str], *, destination: str = "",
    ) -> tuple[list[str], list[str]]:
        page = self.snapshot(surface)
        items = self._finder_items(page)
        if destination:
            if not self._finder_view_complete(page):
                raise AdapterError("action_failed", "Finder source listing is incomplete")
            if any(item is None for item in items.values()):
                raise AdapterError("action_failed", "Finder source has unresolved or ambiguous rows")
            if not destination.startswith(("/", "~")) and items.get(self._norm_name(destination)) is None:
                raise AdapterError("action_failed", f"the destination folder {destination!r} is not in the current Finder view")
        targets = [(name, self._finder_match(items, name)) for name in names]
        missing = [name for name, element in targets if element is None]
        found = [(name, element) for name, element in targets if element is not None]

        def extras(current: dict[str, Element | None]) -> list[str]:
            # Include other selected files and folders regardless of their AX role.
            wanted_items = [self._finder_match(current, name) for name, _e in found]
            wanted = {id(item) for item in wanted_items if item is not None}
            out, seen = [], set()
            for label, item in current.items():
                if item is not None and item.selected is True and id(item) not in wanted and id(item) not in seen:
                    seen.add(id(item))
                    out.append(item.text or label)
            return out

        if len({id(element) for _, element in found}) != len(found):
            raise AdapterError("action_failed", "multiple requested names identify the same Finder item")
        if found and extras(items):
            # Finder keeps the folder it just came back from (Cmd+Up) selected, and an AXSelected write on
            # another icon adds to that selection instead of replacing it; a move would carry the stray
            # folder along. Deselect All (Cmd+Option+A) first, then re-resolve the targets.
            self._finder_run(surface, info, {"op": "key", "chord": "cmd+option+a"})
            time.sleep(0.15)
            page = self.snapshot(surface)
            items = self._finder_items(page)
            targets = [(name, self._finder_match(items, name)) for name in names]
            missing = [name for name, element in targets if element is None]
            found = [(name, element) for name, element in targets if element is not None]
        # A previous interrupted selection may already have selected most of the group.
        # Extend only a positively observed subset. Always select at least one target to
        # establish input focus before Cmd+C, and recheck the whole group afterward.
        pending = [element for _, element in found if element.selected is not True]
        extend = (
            0 < len(pending) < len(found) and not missing and not extras(items)
            and all(element.selected is False for element in pending)
            and all(c.coverage.get("complete") is True for c in page.collections)
        )
        for index, element in enumerate(pending if extend else [element for _, element in found]):
            self._finder_run(surface, info, {"op": "select", **({"additive": True} if extend or index else {})}, element)
        if not found:
            return [], missing
        page = self.snapshot(surface)
        items = self._finder_items(page)
        if (destination or extend) and not self._finder_view_complete(page):
            raise AdapterError("action_failed", "Finder selection changed to a partial view before verification")
        if destination and any(item is None or item.selected is None for item in items.values()):
            raise AdapterError("action_failed", "Finder selection contains ambiguous or unknown items")
        stray = extras(items)
        if stray:
            raise AdapterError("action_failed", "other items stayed selected with the requested files: " + ", ".join(stray[:8]))
        selected = []
        for name, _element in found:
            now = self._finder_match(items, name)
            if now is not None and (now.selected is True or (not destination and not extend and now.selected is None)):
                selected.append(name)
        unselected = [name for name, _e in found if name not in selected]
        return selected, missing + unselected

    def _finder_wait(self, surface: str, done: Callable[[Page], bool], timeout: float) -> Page | None:
        deadline = time.monotonic() + timeout
        while True:
            try:
                page = self.snapshot(surface)
            except AdapterError:
                page = None
            if page is not None and done(page):
                return page
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.25)

    def _finder_enter(self, surface: str, info: dict[str, Any], destination: str) -> Page:
        """Make the Finder window show ``destination``: a subfolder of the current view, or a full path."""
        leaf = destination.rstrip("/").rsplit("/", 1)[-1] or destination
        if destination.startswith(("/", "~")):
            self._finder_run(surface, info, {"op": "key", "chord": "cmd+shift+g"})
            time.sleep(0.35)
            self._finder_run(surface, info, {"op": "type", "text": destination, "submit": True})
        else:
            page = self.snapshot(surface)
            folder = self._finder_items(page).get(self._norm_name(destination))
            if folder is None:
                raise AdapterError("action_failed", f"the destination folder {destination!r} is not in the current Finder view")
            self._finder_run(surface, info, {"op": "select"}, folder)
            self._finder_run(surface, info, {"op": "key", "chord": "cmd+down"})
        arrived = self._finder_wait(surface, lambda page: self._norm_name(page.title) == self._norm_name(leaf), 4.0)
        if arrived is None:
            raise AdapterError("action_failed", f"the Finder window did not open {destination!r}")
        return arrived

    def _finder_file_op(self, surface: str, info: dict[str, Any], action: dict[str, Any]) -> dict[str, Any]:
        """Finder composites with the Windows op names: select_files, move_files, copy_files, new_folder.

        Selection is by item name in the current Finder window (first item selected, the rest Command-
        clicked). A move is Cmd+C then Cmd+Option+V in the destination (Finder has no cut for files); a copy
        pastes with Cmd+V. new_folder is Cmd+Shift+N then the name. The receipt reports what arrived."""
        op = str(action.get("op"))
        if str(info.get("app")) != "Finder":
            raise AdapterError("unsupported", f"{op} works in Finder windows; open Finder first")
        before_page = self._last_pages.get(surface)
        before = {"title": before_page.title if before_page else info.get("title", ""), "url": before_page.url if before_page else ""}
        if op == "new_folder":
            name = str(action.get("name") or "").strip()
            if not name or "/" in name or ":" in name:
                raise AdapterError("invalid_argument", "new_folder requires a folder name without / or :")
            self._finder_run(surface, info, {"op": "key", "chord": "cmd+shift+n"})
            # The inline name editor appears a beat after the folder does (longer in a busy icon view).
            # A Cmd+A sent before it exists selects every file in the view instead of the name, so wait
            # for the focused editor by retrying the ref-less replace-type, which fails pre-dispatch
            # while nothing editable has focus.
            deadline = time.monotonic() + 3.0
            while True:
                time.sleep(0.3)
                try:
                    self._finder_run(surface, info, {"op": "type", "text": name, "replace": True, "submit": True})
                    break
                except AdapterError as exc:
                    if not exc.pre_dispatch or "focused" not in str(exc.detail) or time.monotonic() >= deadline:
                        raise
            created = self._finder_wait(surface, lambda page: self._finder_match(self._finder_items(page), name) is not None, 3.0)
            report: dict[str, Any] = {"op": op, "name": name, "created": created is not None}
            method = "cmd+shift+n, type name, return"
        else:
            names = action.get("names")
            if not isinstance(names, list) or not names or not all(isinstance(n, str) and n.strip() for n in names):
                raise AdapterError("invalid_argument", f"{op} requires names: a non-empty list of file names")
            names = [n.strip() for n in names]
            destination = ""
            if op in {"move_files", "copy_files"}:
                destination = str(action.get("destination") or "").strip()
                if not destination or ".." in destination.split("/"):
                    raise AdapterError("invalid_argument", f"{op} requires a visible subfolder name or an absolute folder path")
            selected, missing = self._finder_select(surface, info, names, destination=destination)
            report = {"op": op, "selected": selected, **({"missing": missing} if missing else {})}
            method = "select by name"
            if destination:
                if missing:
                    raise AdapterError("action_failed", "these files are not in the current Finder view: " + ", ".join(missing))
                move = op == "move_files"
                self._finder_run(surface, info, {"op": "key", "chord": "cmd+c"})
                time.sleep(0.15)
                destination_page = self._finder_enter(surface, info, destination)
                if not self._finder_view_complete(destination_page):
                    raise AdapterError("action_failed", "destination view is incomplete; cannot verify absence before paste")
                existing = self._finder_items(destination_page)

                def possibly_present(name: str) -> bool:
                    wanted = self._norm_name(name)
                    stem = wanted.rsplit(".", 1)[0] if "." in wanted else wanted
                    return any(key == wanted or key == stem or ("." not in wanted and key.rsplit(".", 1)[0] == stem) for key in existing)

                if any(item is None for item in existing.values()) or any(possibly_present(name) for name in names):
                    raise AdapterError("action_failed", "destination already contains a requested item or its identity is ambiguous")
                self._finder_run(surface, info, {"op": "key", "chord": "cmd+option+v" if move else "cmd+v"})

                leaf = destination.rstrip("/").rsplit("/", 1)[-1] or destination
                latest: list[Page] = []

                def all_present(page: Page) -> bool:
                    latest[:] = [page]
                    if self._norm_name(page.title) != self._norm_name(leaf) or not self._finder_view_complete(page):
                        return False
                    items = self._finder_items(page)
                    if any(item is None for item in items.values()):
                        return False
                    matched = [self._finder_match(items, name) for name in names]
                    return all(matched) and len({id(item) for item in matched}) == len(names)

                arrived = self._finder_wait(surface, all_present, 6.0)
                final = arrived or (latest[0] if latest else None)
                same_view = final is not None and self._norm_name(final.title) == self._norm_name(leaf)
                present = self._finder_items(final) if same_view else {}
                observed = [name for name in names if self._finder_match(present, name) is not None]
                # Presence does not prove source removal. Only a complete, fresh
                # destination listing can establish a copy of the requested group.
                transferred = observed if not move and arrived is not None else []
                if not observed and final is not None and self._norm_name(final.title) != self._norm_name(leaf):
                    # Finder answered with an alert ("The operation can't be completed ...") instead of
                    # showing the destination. Report it as a failure with the alert text rather than a
                    # settled receipt whose only hint is an "unverified" list.
                    message = next((e.context for e in final.elements if e.role == "button" and e.context), "") or final.title
                    raise AdapterError(
                        "action_failed",
                        f"Finder showed {final.title!r} instead of {leaf!r}; transfer outcome is unknown: {message[:160]}",
                    )
                report.update({
                    "transferred": transferred, "observed_arrivals": observed, "destination": destination,
                    **({"unverified": [n for n in names if n not in transferred]} if len(transferred) < len(names) else {}),
                })
                method = "select, cmd+c, open destination, " + ("cmd+option+v" if move else "cmd+v")
        after_page = self._last_pages.get(surface)
        return {
            "before": before,
            "after": {"title": after_page.title if after_page else before["title"], "url": after_page.url if after_page else before["url"]},
            "dispatched_at": time.time(),
            "method": method,
            "file_op": report,
            "window_open": True,
            "window_changed": False,
        }

    def _row_backing_element(self, surface: str, element: Element | None) -> Element | None:
        """The selectable AXRow owning a collection-row element, when it is a different element."""
        page = self._last_pages.get(surface)
        if element is None or page is None or not element.collection_row:
            return None
        by_id = {item.id: item for item in page.elements}
        for collection in page.collections:
            for row in collection.rows:
                ids = list(row.actions) + [cell.ref for cell in row.cells if cell.ref is not None]
                if element.id not in ids:
                    continue
                backing = next((by_id[i] for i in row.actions if i in by_id and by_id[i].tag in {"AXRow", "AXOutlineRow"}), None)
                if backing is not None and backing.node_id != element.node_id:
                    return backing
                return None
        return None

    def ensure_row_visible(self, surface: str, label: str, index: int) -> bool:
        """Scroll a collection until its 1-based row ``index`` has a realized element (bounded).

        AX only exports rows inside the visible scroll frame, so a sidebar row below the fold (System
        Settings > Sound) has a row key but no ref. Scroll over the nearest realized row toward it and
        re-walk, at most six pages. True when the row is realized; the caller re-extracts and resolves."""
        info = self._surfaces.get(surface)
        if info is None or index < 1:
            return False

        def locate(page: Page):
            matches = [c for c in page.collections if (c.label or "") == label and len(c.rows) >= index]
            if not matches:
                matches = [c for c in page.collections if len(c.rows) >= index]
            return matches[0] if len(matches) == 1 or (matches and label) else None

        page = self._last_pages.get(surface) or self.snapshot(surface)
        by_id = {item.id: item for item in page.elements}
        for _attempt in range(6):
            collection = locate(page)
            if collection is None:
                return False
            if collection.rows[index - 1].actions:
                return True
            realized = [i for i, row in enumerate(collection.rows, 1) if any(a in by_id for a in row.actions)]
            if not realized:
                return False
            if realized[0] < index < realized[-1]:
                return False  # inside the realized slice yet unrealized: a separator, not a hidden row
            direction = "down" if index > realized[-1] else "up"
            anchor_row = collection.rows[(realized[-1] if direction == "down" else realized[0]) - 1]
            anchor = next((by_id[a] for a in anchor_row.actions if a in by_id), None)
            if anchor is None:
                return False
            pid = int(info["pid"]) if info.get("pid") else None
            cache_walk = str(info.get("cache_walk") or "") if info.get("cache_walk") == self._active_walk else ""
            self._run_action(str(info["app"]), {"op": "scroll", "direction": direction, "pages": 1},
                             anchor.node_id, anchor, str(info.get("window_title") or ""), pid, cache_walk)
            time.sleep(0.12)
            page = self.snapshot(surface)
            by_id = {item.id: item for item in page.elements}
        collection = locate(page)
        return collection is not None and bool(collection.rows[index - 1].actions)

    def cached_action_available(self, surface: str, node_id: str) -> bool:
        """Whether the persistent helper still has the walk generation that exported this node."""
        info = self._surfaces.get(surface)
        walk = info.get("cache_walk") if info is not None else None
        return bool(node_id and walk and walk == self._active_walk)

    def crop_bounds(self, surface: str, node_id: str) -> list[float] | None:
        page = self._last_pages.get(surface) or self.snapshot(surface)
        element = next((e for e in page.elements if e.node_id == node_id), None)
        return list(element.abs_box) if element is not None else None

    # ---- window-bound visual reads -----------------------------------------------------

    def _window_info(self, surface: str, node_id: str | None = None) -> dict[str, Any]:
        """Bind the exact capture target through the Swift helper: pid, CG window id, bounds and crop.

        The exact window title is always passed when known — either the registered title or the last
        extracted one — so a sibling window that happens to become focused is never captured instead.
        """
        info = self._surfaces.get(surface)
        if info is None:
            raise AdapterError("unknown_surface", f"unknown AX surface {surface!r}")
        element = self._element_for_action(surface, node_id) if node_id else None
        registered_title = str(info.get("window_title") or "")
        window_title = registered_title
        if not window_title:
            page = self._last_pages.get(surface)
            window_title = str(page.title) if page is not None and page.title else ""
        pid = int(info["pid"]) if info.get("pid") else None
        cache_walk = str(info.get("cache_walk") or "") if node_id and info.get("cache_walk") == self._active_walk else ""
        if not window_title:
            # An empty AX title (System Settings while a pane loads, untitled utility windows) cannot name
            # the window, but a process with exactly one visible window has nothing to confuse it with:
            # bind by process, and the helper returns that window's CG id for the capture.
            if not self._single_window_process(str(info["app"]), pid):
                raise AdapterError(
                    "unavailable",
                    "the exact window title is unknown and the app has several windows; refusing to bind a capture target that could be an anonymous sibling",
                )
        try:
            result = self._run_action(str(info["app"]), {"op": "window_info"}, node_id, element, window_title, pid, cache_walk)
        except AdapterError as exc:
            # The title last extracted can be stale (System Settings retitles the window per pane). When
            # the title was only inferred from the page and the process has one window, bind by process.
            stale_title = exc.code == "unavailable" and "no accessible window titled" in exc.detail
            if not (stale_title and not registered_title and window_title and self._single_window_process(str(info["app"]), pid)):
                raise
            result = self._run_action(str(info["app"]), {"op": "window_info"}, node_id, element, "", pid, cache_walk)
        if not isinstance(result.get("window_id"), int) or not isinstance(result.get("bounds"), list):
            raise AdapterError("action_failed", f"window-info returned an unexpected payload: {result!r}")
        return result

    def _single_window_process(self, app: str, pid: int | None) -> bool:
        """Whether the app shows exactly one non-minimised window, so a title-less binding is unambiguous."""
        if self.window_lister is not None:
            try:
                raw = self.window_lister(app=app, pid=pid)
            except (AxdumpError, OSError, RuntimeError):
                return False
            rows = raw.get("windows") if isinstance(raw, dict) else None
            if not isinstance(rows, list):
                return False
            return sum(1 for row in rows if isinstance(row, dict) and row.get("minimized") is not True) == 1
        if not self._window_listing_enabled:
            return False
        return self._visible_window_count(app, pid) == 1

    @staticmethod
    def _require_same_window(before: dict[str, Any], after: dict[str, Any]) -> None:
        same = (
            before.get("pid") == after.get("pid")
            and before.get("window_id") == after.get("window_id")
            and all(abs(float(a) - float(b)) <= 0.5 for a, b in zip(before.get("bounds") or [], after.get("bounds") or []))
            and len(before.get("bounds") or []) == len(after.get("bounds") or []) == 4
            and before.get("crop") == after.get("crop")
            and (
                before.get("surface_bounds") == after.get("surface_bounds")
                or (
                    len(before.get("surface_bounds") or []) == len(after.get("surface_bounds") or []) == 4
                    and all(
                        abs(float(a) - float(b)) <= 0.5
                        for a, b in zip(before.get("surface_bounds") or [], after.get("surface_bounds") or [])
                    )
                )
            )
        )
        if not same:
            raise AdapterError("stale_ref", "the window changed while it was being captured")

    def screenshot(self, surface: str, node_id: str | None = None) -> tuple[bytes, dict[str, Any]]:
        if sys.platform != "darwin":
            raise AdapterError("unsupported", "the AX adapter requires macOS")
        before = self._window_info(surface, node_id)
        crop = before.get("crop")
        if node_id is not None and not (isinstance(crop, list) and len(crop) == 4):
            raise AdapterError("invalid_bounds", "the crop element did not produce a window frame")
        window_id = int(before["window_id"])
        pid = int(before["pid"])
        bounds = capture_bounds(before)
        fd, raw_path = tempfile.mkstemp(suffix=".png", prefix="grounder-capture-")
        os.close(fd)
        try:
            try:
                proc = subprocess.run(
                    ["/usr/sbin/screencapture", "-x", "-o", "-t", "png", f"-l{window_id}", raw_path],
                    capture_output=True, text=True, timeout=8,
                )
            except subprocess.TimeoutExpired as exc:
                raise AdapterError("timeout", "screencapture did not finish within 8s") from exc
            if proc.returncode != 0:
                detail = proc.stderr.strip() or f"exit code {proc.returncode}"
                raise AdapterError("unavailable", f"screencapture failed for window {window_id}: {detail}")
            after = self._window_info(surface, node_id)
            self._require_same_window(before, after)
            return load_window_png(raw_path, bounds, list(crop) if node_id else None, units="screen_points", pid=pid, window_id=window_id)
        finally:
            try:
                os.unlink(raw_path)
            except OSError:
                pass

    def ocr(self, surface: str, node_id: str | None = None) -> dict[str, Any]:
        if sys.platform != "darwin":
            raise AdapterError("unsupported", "the AX adapter requires macOS")
        binary = AXDUMP.parent / "ocrlines"
        if not binary.exists():
            raise AdapterError("unsupported", f"{binary} not found: run `swift build -c release` in {binary.parents[2]}")
        png, frame = self.screenshot(surface, node_id)
        fd, ocr_path = tempfile.mkstemp(suffix=".png", prefix="grounder-ocr-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(png)
            try:
                # Only this child may fall back to fast recognition on a stalled Vision request.
                # Older helpers ignore the flag and keep the accurate-only path.
                proc = subprocess.run(
                    [str(binary), ocr_path], capture_output=True, text=True, timeout=10,
                    env={**os.environ, "TINY_GROUNDER_INTERACTIVE_OCR": ocr_path},
                )
            except subprocess.TimeoutExpired as exc:
                raise AdapterError("timeout", "ocrlines did not finish within 10s") from exc
            if proc.returncode != 0:
                raise AdapterError("action_failed", f"ocrlines failed: {proc.stderr.strip() or proc.returncode}")
            try:
                raw = json.loads(proc.stdout)
            except json.JSONDecodeError as exc:
                raise AdapterError("action_failed", "ocrlines returned malformed output") from exc
        finally:
            try:
                os.unlink(ocr_path)
            except OSError:
                pass
        raw_lines = raw.get("lines", []) if isinstance(raw, dict) and isinstance(raw.get("lines", []), list) else []
        lines = ocr_lines_in_frame_units(raw_lines, frame)
        frame = dict(frame, box_origin="window_top_left")
        return {
            "coordinate_frame": frame,
            "lines": lines[:200],
            "truncated": len(lines) > 200,
            **({"recognition": "fast", "warning": "Accurate OCR was slow. Fast OCR may miss or misread text."}
               if isinstance(raw, dict) and raw.get("recognition") == "fast" else {}),
        }

    def close(self) -> None:
        self._helper.close()
        super().close()
