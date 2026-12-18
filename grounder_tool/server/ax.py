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
}

AX_OPEN_POLL_INTERVAL_SECONDS = 0.15

AX_CAPABILITY_NOTES: dict[str, str] = {
    "open_document": "macOS can open documents, but document targets are not yet attributed to one safe window",
    "select_option": "native popup and combo buttons support exact-value selection",
    "modal_ownership": "axdump does not yet expose modal ownership",
    "click_at": "coordinate input is gated behind the allow_desktop_click_at safety policy",
    "drag": "coordinate input is gated behind the allow_desktop_click_at safety policy",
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
        # activation can hang for Finder even while the process is healthy. `open -a` remains only for
        # genuinely missing apps because document apps may answer its reopen event with a blank document.
        try:
            self._helper.run(["--app", app, "--activate-only"], binary=self.axdump_binary, timeout=2.0)
            return
        except AxdumpError as exc:
            detail = str(exc).strip()
            if "no running app" not in detail:
                raise AdapterError("open_failed", detail or f"could not activate app {app!r}") from exc
        try:
            proc = subprocess.run(["/usr/bin/open", "-a", app], check=False, capture_output=True, text=True, timeout=5)
        except subprocess.TimeoutExpired as exc:
            raise AdapterError("open_failed", "open -a timed out after 5s") from exc
        if proc.returncode != 0:
            raise AdapterError("open_failed", proc.stderr.strip() or f"could not open app {app!r}")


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
                detail = str(last_error) if last_error else "the exact window did not appear"
                raise AdapterError("open_failed", f"{app!r} window {window_title!r} did not become observable: {detail}")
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
            return existing
        last_error: Exception | None = None

        def app_ready() -> bool:
            nonlocal last_error
            try:
                self.dumper(app=app)
                return True
            except Exception as exc:  # app launch is asynchronous; keep the concrete error for the final message
                last_error = exc
                return False

        if not wait_until(app_ready, self.open_timeout, interval=AX_OPEN_POLL_INTERVAL_SECONDS):
            detail = str(last_error) if last_error else "the application did not expose a window"
            raise AdapterError("open_failed", f"{app!r} did not become observable: {detail}")
        return self._register(app)

    def snapshot(self, surface: str) -> Page:
        info = self._surfaces.get(surface)
        if info is None:
            raise AdapterError("unknown_surface", f"unknown AX surface {surface!r}")
        kwargs: dict[str, Any] = {"pid": int(info["pid"])} if info.get("pid") else {"app": str(info["app"])}
        if info.get("window_title"):
            kwargs["window_title"] = str(info["window_title"])
        self._take_helper_cache()
        try:
            page = self.dumper(**kwargs)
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
        element = self._element_for_action(surface, node_id)
        enforce_desktop_safety(
            element,
            action,
            self.safety_policy,
            app=str(info["app"]),
            window_title=str(info.get("window_title") or ""),
            created_documents=self.created_documents,
        )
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
        result = self._run_action(target_app, action, node_id, element, window_title, pid, cache_walk)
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
        window_title = str(info.get("window_title") or "")
        if not window_title:
            page = self._last_pages.get(surface)
            window_title = str(page.title) if page is not None and page.title else ""
        if not window_title:
            raise AdapterError(
                "unavailable",
                "the exact window title is unknown; refusing to bind a capture target that could be an anonymous sibling",
            )
        pid = int(info["pid"]) if info.get("pid") else None
        cache_walk = str(info.get("cache_walk") or "") if node_id and info.get("cache_walk") == self._active_walk else ""
        result = self._run_action(str(info["app"]), {"op": "window_info"}, node_id, element, window_title, pid, cache_walk)
        if not isinstance(result.get("window_id"), int) or not isinstance(result.get("bounds"), list):
            raise AdapterError("action_failed", f"window-info returned an unexpected payload: {result!r}")
        return result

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
                proc = subprocess.run([str(binary), ocr_path], capture_output=True, text=True, timeout=10)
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
        }

    def close(self) -> None:
        self._helper.close()
        super().close()
