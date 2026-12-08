"""Windows UI Automation desktop adapter.

The pywinauto dependency is confined to the live Windows adapter. The action dispatcher itself is
duck-typed and unit-tested on every platform with fakes, so non-Windows tests exercise validation and
pattern-selection logic without importing pywinauto.
"""

from __future__ import annotations

import math
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from typing import Any, ClassVar

from grounder.extract.uia import (
    dump_focused_window,
    is_included_uia_node,
    page_from_tree,
    serialize_uia_element,
    shallow_uia_element,
    uia_element_node_id,
)
from grounder.records import Element, Page
from grounder_tool.server.adapter import AdapterError, DesktopAdapter
from grounder_tool.server.desktop import (
    coordinate_target,
    enforce_coordinate_safety,
    enforce_desktop_safety,
    frame_screen_point,
    resolve_declared_app,
)
from grounder_tool.server.safety import CreatedDocumentRegistry, SafetyPolicy
from grounder_tool.server.visual import load_window_png
from grounder_tool.server.waits import wait_until

UIA_CAPABILITIES: dict[str, bool] = {
    "surfaces": True,
    "open_app": True,
    "open_document": True,
    "open_window": True,
    "open_menu": True,
    "open_surface": True,
    "extract": True,
    "screenshot": True,
    "click": True,
    "type": True,
    "select_option": False,
    "set_checked": True,
    "select": True,
    "expand": True,
    "menu": True,
    "focus": True,
    "key": True,
    "back": False,
    "scroll": True,
    "click_at": False,
    "wait": True,
    "modal_ownership": False,
    "window_switch": True,
    "crop_bounds": True,
}

UIA_SURFACE_POLL_INTERVAL_SECONDS = 0.05

UIA_CAPABILITY_NOTES: dict[str, str] = {
    "select_option": "use select for SelectionItem controls; combo-box option enumeration is not implemented",
    "click_at": "coordinate input is gated behind the allow_desktop_click_at safety policy",
    "modal_ownership": "UIA modal ownership is not normalised yet",
}

UIA_KEY_MODIFIERS = {
    "CTRL": "^",
    "CONTROL": "^",
    "CONTROLORMETA": "^",
    "ALT": "%",
    "OPTION": "%",
    "SHIFT": "+",
}

UIA_NAMED_KEYS = {
    "ENTER": "{ENTER}",
    "TAB": "{TAB}",
    "ESC": "{ESC}",
    "ESCAPE": "{ESC}",
    "SPACE": "{SPACE}",
    "BACKSPACE": "{BACKSPACE}",
    "DELETE": "{DELETE}",
    "INSERT": "{INSERT}",
    "HOME": "{HOME}",
    "END": "{END}",
    "PGUP": "{PGUP}",
    "PGDN": "{PGDN}",
    "PAGEUP": "{PGUP}",
    "PAGEDOWN": "{PGDN}",
    "UP": "{UP}",
    "DOWN": "{DOWN}",
    "LEFT": "{LEFT}",
    "RIGHT": "{RIGHT}",
    **{f"F{index}": f"{{F{index}}}" for index in range(1, 13)},
}


def uia_key_sequence(chord: str) -> str:
    """Translate one key chord into a pywinauto type_keys sequence, refusing focus-global input.

    Modifiers map to pywinauto's ^/%/+ prefixes; literals are single ASCII letters/digits or explicitly
    named keys. The Windows/Meta key and the global focus-sensitive chords Alt+Tab, Alt+Escape and
    Ctrl+Esc are never generated.
    """
    tokens = [token.strip().upper() for token in str(chord or "").split("+")]
    if not tokens or any(not token for token in tokens):
        raise AdapterError("invalid_argument", f"malformed key chord {chord!r}")
    modifiers: list[str] = []
    seen_modifiers: set[str] = set()
    key_parts: list[str] = []
    for token in tokens:
        if token in {"META", "WIN", "WINDOWS", "CMD", "COMMAND", "SUPER"}:
            raise AdapterError("invalid_argument", "the Windows/Meta key is not supported in key chords")
        if token in UIA_KEY_MODIFIERS:
            if key_parts:
                raise AdapterError("invalid_argument", f"modifier {token!r} must precede the key in {chord!r}")
            canonical = UIA_KEY_MODIFIERS[token]
            if canonical in seen_modifiers:
                raise AdapterError("invalid_argument", f"duplicate modifier in key chord {chord!r}")
            seen_modifiers.add(canonical)
            modifiers.append(canonical)
            continue
        if len(token) == 1 and token.isascii() and token.isalnum():
            key_parts.append(token.lower())
        elif token in UIA_NAMED_KEYS:
            key_parts.append(UIA_NAMED_KEYS[token])
        else:
            raise AdapterError("invalid_argument", f"unsupported key token {token!r} in chord {chord!r}")
    if len(key_parts) != 1:
        raise AdapterError("invalid_argument", f"key chord {chord!r} must end in exactly one key")
    key = key_parts[0]
    if "%" in seen_modifiers and key in {"{TAB}", "{ESC}"}:
        raise AdapterError("invalid_argument", "Alt+Tab and Alt+Escape switch global focus and are refused")
    if "^" in seen_modifiers and key == "{ESC}":
        raise AdapterError("invalid_argument", "Ctrl+Esc opens the system menu and is refused")
    return "".join(modifiers) + key


def foreground_window_handle() -> int | None:
    """The current Win32 foreground window handle, isolated for tests to patch."""
    try:
        import win32gui

        return int(win32gui.GetForegroundWindow())
    except Exception:
        return None


def window_from_point_ancestor(point: tuple[int, int]) -> int | None:
    """The GA_ROOT ancestor of whatever window covers one screen point, isolated for tests to patch."""
    try:
        import win32gui

        return int(win32gui.GetAncestor(win32gui.WindowFromPoint(point), 2))
    except Exception:
        return None


def _pattern(control: Any, name: str) -> Any:
    try:
        return getattr(control, name)
    except Exception as exc:
        raise AdapterError("not_actionable", f"the target does not expose UIA pattern {name.removeprefix('iface_')}") from exc


def _numeric(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _toggle_state(control: Any) -> int | None:
    try:
        return int(control.iface_toggle.CurrentToggleState)
    except Exception:
        return None


def _selected_state(control: Any) -> bool | None:
    try:
        return bool(control.iface_selection_item.CurrentIsSelected)
    except Exception:
        return None


def perform_uia_action(window: Any, control: Any | None, action: dict[str, Any], element: Element | None = None) -> dict[str, Any]:
    """Dispatch one validated action through UIA control patterns on duck-typed pywinauto wrappers."""
    op = str(action.get("op", ""))

    if op == "click":
        if control is None:
            raise AdapterError("invalid_argument", "click requires a node reference")
        _pattern(control, "iface_invoke").Invoke()
        return {"method": "Invoke"}

    if op == "type":
        if control is None:
            raise AdapterError("invalid_argument", "type requires a node reference")
        text = str(action.get("text", ""))
        if element is not None and element.role == "slider":
            try:
                value = float(text)
            except ValueError as exc:
                raise AdapterError("invalid_argument", "a slider value must be numeric") from exc
            _pattern(control, "iface_range_value").SetValue(value)
            return {"method": "RangeValue.SetValue"}
        iface = _pattern(control, "iface_value")
        if bool(getattr(iface, "CurrentIsReadOnly", False)):
            raise AdapterError("disabled", "the target value is read-only")
        if not action.get("replace", True):
            text = str(getattr(iface, "CurrentValue", "")) + text
        iface.SetValue(text)
        return {"method": "Value.SetValue"}

    if op == "select":
        if control is None:
            raise AdapterError("invalid_argument", "select requires a node reference")
        _pattern(control, "iface_selection_item").Select()
        return {"method": "SelectionItem.Select"}

    if op == "set_checked":
        if control is None:
            raise AdapterError("invalid_argument", "set_checked requires a node reference")
        desired = bool(action.get("checked"))
        is_radio = element is not None and element.role == "radio"
        if is_radio:
            selected = _selected_state(control)
            if selected and not desired:
                raise AdapterError("unsupported", "a checked radio button cannot be unchecked directly")
            if not selected:
                _pattern(control, "iface_selection_item").Select()
                return {"method": "SelectionItem.Select radio"}
            return {"method": "already-set"}
        iface = _pattern(control, "iface_toggle")
        if _toggle_state(control) == int(desired):
            return {"method": "already-set"}
        for _ in range(2):
            iface.Toggle()
            if _toggle_state(control) == int(desired):
                return {"method": "Toggle"}
        raise AdapterError("action_failed", "Toggle did not reach the requested checked state")

    if op == "expand":
        if control is None:
            raise AdapterError("invalid_argument", "expand requires a node reference")
        iface = _pattern(control, "iface_expand_collapse")
        if action.get("expanded"):
            iface.Expand()
            return {"method": "ExpandCollapse.Expand"}
        iface.Collapse()
        return {"method": "ExpandCollapse.Collapse"}

    if op == "scroll":
        target = control or window
        direction = str(action.get("direction", "down")).casefold()
        if direction not in {"up", "down", "left", "right"}:
            raise AdapterError("invalid_argument", "scroll direction must be up, down, left or right")
        pages = max(1, round(float(action.get("pages", 1))))
        try:
            target.scroll(direction, "page", count=pages, retry_interval=0)
        except AttributeError as exc:
            raise AdapterError("not_actionable", "the target does not expose the UIA Scroll pattern") from exc
        return {"method": "Scroll"}

    if op == "menu":
        path = action.get("path") or []
        if not isinstance(path, list) or not path:
            raise AdapterError("invalid_argument", "menu requires a non-empty path")
        try:
            window.menu_select("->".join(str(part) for part in path), exact=True)
        except Exception as exc:
            raise AdapterError("not_found", f"menu path was not found or could not be invoked: {exc}") from exc
        return {"method": "menu_select"}

    if op == "focus":
        (control or window).set_focus()
        return {"method": "SetFocus"}

    if op == "key":
        # Validate the chord before touching focus: an invalid chord must never move input focus.
        keys = uia_key_sequence(str(action.get("chord", "")))
        (control or window).set_focus()
        handle = _window_handle(window)
        if handle is None or foreground_window_handle() != handle:
            raise AdapterError("unavailable", "the target window did not receive foreground focus; key input is refused")
        window.type_keys(keys, set_foreground=False, vk_packet=False, turn_off_numlock=False)
        return {"method": "SendInput"}

    raise AdapterError("unsupported", f"UIA action {op!r} is not implemented")


@dataclass
class LocatedControl:
    control: Any
    node: dict[str, Any]


def validate_live_node(node: dict[str, Any], element: Element) -> None:
    """Ensure the freshly resolved UIA node is the same control captured in the live reference."""
    control_type = str(node.get("control_type", "")).casefold()
    if element.tag and control_type != element.tag.casefold():
        raise AdapterError("stale_ref", f"fresh control type {control_type!r} does not match {element.tag!r}")
    label = " ".join(str(node.get("name", "")).split())
    if label != element.text:
        raise AdapterError("stale_ref", "fresh control label does not match the referenced element")
    bounds = node.get("rect") or []
    if len(bounds) == 4 and len(element.abs_box) == 4 and any(
        abs(float(a) - float(b)) > 3.0 for a, b in zip(bounds, element.abs_box)
    ):
        raise AdapterError("invalid_bounds", "the referenced control moved since the revision was captured")


def locate_uia_control(window: Any, node_id: str) -> LocatedControl:
    """Resolve one deterministic extracted node id to a live pywinauto UIAWrapper."""
    try:
        from pywinauto.controls.uiawrapper import UIAWrapper
    except ImportError as exc:
        raise AdapterError("unsupported", "install the Windows-only extra: pip install tiny-grounder[windows]") from exc
    used_ids: set[str] = set()

    def visit(info: Any, path: str) -> LocatedControl | None:
        node = shallow_uia_element(info)
        if is_included_uia_node(node):
            current_id = uia_element_node_id(node, path, used_ids)
            if current_id == node_id:
                return LocatedControl(UIAWrapper(info), node)
        try:
            children = list(info.children())
        except Exception:
            children = []
        for index, child in enumerate(children):
            if found := visit(child, f"{path}.{index}"):
                return found
        return None

    found = visit(window.element_info, "0")
    if found is None:
        raise AdapterError("stale_ref", f"node {node_id!r} is absent from the live UIA tree")
    return found


def _window_handle(window: Any) -> int | None:
    try:
        return int(window.handle)
    except Exception:
        try:
            return int(window.element_info.handle)
        except Exception:
            return None


class UIAutomationAdapter(DesktopAdapter):
    """Live Windows adapter with stable handle-based surface ids."""

    name = "uia"
    capabilities: ClassVar[dict[str, bool]] = dict(UIA_CAPABILITIES)
    capability_notes: ClassVar[dict[str, str]] = dict(UIA_CAPABILITY_NOTES)

    def __init__(self, *, declared_apps: tuple[str, ...] = (), safety_policy: SafetyPolicy | None = None) -> None:
        if sys.platform != "win32":
            raise AdapterError("unsupported", "live UI Automation requires Windows; use page_from_tree fixtures elsewhere")
        try:
            from pywinauto import Desktop
        except ImportError as exc:
            raise AdapterError("unsupported", "install the Windows-only extra: pip install tiny-grounder[windows]") from exc
        self._desktop = Desktop(backend="uia")
        self._surfaces: dict[str, dict[str, Any]] = {}
        self._last_pages: dict[str, Page] = {}
        self.declared_apps = {str(app) for app in declared_apps if str(app).strip()}
        self.safety_policy = safety_policy or SafetyPolicy.default()
        self.created_documents = CreatedDocumentRegistry()
        self.capabilities = dict(self.capabilities, click_at=self.safety_policy.allow_desktop_click_at)

    def _windows(self) -> list[Any]:
        try:
            return [w for w in self._desktop.windows() if w.window_text()]
        except Exception as exc:
            raise AdapterError("extract_failed", str(exc)) from exc

    def surfaces(self) -> list[dict[str, Any]]:
        out = []
        seen = set()
        for window in self._windows():
            handle = _window_handle(window)
            if handle is None:
                continue
            title = window.window_text()
            sid = f"uia-{handle}"
            seen.add(sid)
            info = self._surfaces.setdefault(sid, {"id": sid, "kind": "desktop.window", "parent": None, "adapter": self.name})
            process = ""
            try:
                process = str(window.process_id())
                self.declared_apps.add(process)
            except Exception:
                pass
            info.update({"title": title, "active": bool(window.is_active()), "handle": handle, "app": process})
            out.append(dict(info, supported_operations=self.supported_operations()))
        for sid in list(self._surfaces):
            if sid not in seen:
                self._surfaces.pop(sid, None)
                self._last_pages.pop(sid, None)
        return out

    def _active_window(self) -> Any:
        for window in self._windows():
            try:
                if window.is_active():
                    return window
            except Exception:
                continue
        raise AdapterError("unknown_surface", "no active UIA window")

    def _window_for(self, surface: str):
        if surface in {"uia-active", "uia-focused"}:
            return self._active_window()
        try:
            handle = int(surface.removeprefix("uia-"))
        except ValueError as exc:
            raise AdapterError("unknown_surface", f"unknown UIA surface {surface!r}") from exc
        for window in self._windows():
            if _window_handle(window) == handle:
                return window
        if surface in self._surfaces:
            raise AdapterError("unavailable", f"UIA surface {surface!r} closed during or after the action")
        raise AdapterError("unknown_surface", f"unknown UIA surface {surface!r}")

    def snapshot(self, surface: str) -> Page:
        if surface in {"uia-active", "uia-focused"}:
            page = dump_focused_window()
        else:
            window = self._window_for(surface)
            raw = {"window": serialize_uia_element(window.element_info), "title": window.window_text()}
            page = page_from_tree(raw, page_id=surface, site=window.window_text() or "windows")
        for element in page.elements:
            if not element.node_id:
                element.node_id = f"uia{element.id}"
        self._last_pages[surface] = page
        return page

    def wait_for_new_surface(self, before: set[str], timeout: float = 8.0) -> str:
        """Wait until window enumeration observes a surface absent from `before` (or an active fallback)."""
        def appeared() -> str | None:
            current = {info["id"] for info in self.surfaces()}
            new = sorted(current - before)
            return new[0] if new else None

        found = wait_until(appeared, timeout, interval=UIA_SURFACE_POLL_INTERVAL_SECONDS)
        if found:
            return found
        active = next((info["id"] for info in self.surfaces() if info.get("active")), "")
        if active:
            return active
        raise AdapterError("open_failed", "the target did not expose an observable window")

    def _wait_for_surface(self, before: set[str], timeout: float = 8.0) -> str:
        return self.wait_for_new_surface(before, timeout)

    def open_target(self, kind: str, target: str, disposition: str = "current") -> str:
        if kind in {"surface", "window"}:
            window = self._window_for(target)
            window.set_focus()
            return target
        if kind == "menu":
            surface = next((info["id"] for info in self.surfaces() if info.get("active")), "")
            if not surface:
                raise AdapterError("unknown_surface", "no active UIA surface is open for a menu target")
            self.act(surface, {"op": "menu", "path": target}, None)
            return surface
        if kind not in {"app", "document"}:
            raise AdapterError("unsupported", self.capability_notes.get(f"open_{kind}", f"opening {kind} targets is unsupported"))
        if not target:
            raise AdapterError("invalid_argument", f"{kind} target is empty")
        before = {info["id"] for info in self.surfaces()}
        try:
            if kind == "app":
                subprocess.Popen([target], shell=False)
            else:
                import os

                os.startfile(target)  # type: ignore[attr-defined]
        except Exception as exc:
            raise AdapterError("open_failed", str(exc)) from exc
        return self._wait_for_surface(before)

    def _element_for_action(self, surface: str, node_id: str | None) -> Element | None:
        if node_id is None:
            return None
        page = self._last_pages.get(surface) or self.snapshot(surface)
        element = next((item for item in page.elements if item.node_id == node_id), None)
        if element is None:
            raise AdapterError("stale_ref", f"node {node_id!r} is absent from the current UIA snapshot")
        return element

    def act(self, surface: str, action: dict[str, Any], node_id: str | None = None) -> dict[str, Any]:
        op = str(action.get("op", ""))
        if not self.capabilities.get(op):
            raise AdapterError("unsupported", self.capability_notes.get(op, "unsupported UIA action"))
        window = self._window_for(surface)
        info = self._surfaces.get(surface, {})
        element = self._element_for_action(surface, node_id)
        enforce_desktop_safety(
            element,
            action,
            self.safety_policy,
            app=str(info.get("app", "")),
            window_title=str(info.get("title") or info.get("window_title") or ""),
            created_documents=self.created_documents,
        )
        control = None
        if op != "click_at":
            # coordinate_target already rejects app overrides, so coordinates skip cross-app resolution.
            resolve_declared_app(str(info.get("app", "")), action, self.declared_apps)
            if node_id is not None:
                located = locate_uia_control(window, node_id)
                if element is not None:
                    validate_live_node(located.node, element)
                control = located.control
        before_page = self._last_pages.get(surface)
        before = {"title": before_page.title if before_page else window.window_text(), "url": before_page.url if before_page else ""}
        try:
            result = self._click_at(window, surface, action) if op == "click_at" else perform_uia_action(window, control, action, element)
            if action.get("discard_created_document") is True:
                self.created_documents.discard(str(info.get("app", "")), str(info.get("title") or info.get("window_title") or ""))
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError("action_failed", str(exc)) from exc
        return {"before": before, "after": dict(before), "dispatched_at": time.time(), **result}

    def crop_bounds(self, surface: str, node_id: str) -> list[float] | None:
        page = self._last_pages.get(surface) or self.snapshot(surface)
        element = next((e for e in page.elements if e.node_id == node_id), None)
        return list(element.abs_box) if element is not None else None

    # ---- window-bound visual reads and coordinate input --------------------------------

    @staticmethod
    def _uia_window_info(window: Any) -> dict[str, Any]:
        """Fresh binding facts for one window: handle, pid and `[x, y, w, h]` screen-pixel bounds."""
        import win32gui
        import win32process

        handle = _window_handle(window)
        if handle is None or not win32gui.IsWindow(handle) or not win32gui.IsWindowVisible(handle) or win32gui.IsIconic(handle):
            raise AdapterError("unavailable", "the target window is gone, hidden or minimised")
        pid = int(win32process.GetWindowThreadProcessId(handle)[1])
        left, top, right, bottom = win32gui.GetWindowRect(handle)
        return {"handle": handle, "pid": pid, "bounds": [float(left), float(top), float(right - left), float(bottom - top)]}

    @staticmethod
    def _require_same_uia_window(before: dict[str, Any], after: dict[str, Any]) -> None:
        same = (
            before["handle"] == after["handle"] and before["pid"] == after["pid"]
            and all(abs(a - b) <= 1.0 for a, b in zip(before["bounds"], after["bounds"]))
        )
        if not same:
            raise AdapterError("stale_ref", "the window changed while it was being captured")

    def _crop_for_window(self, surface: str, window: Any, node_id: str) -> list[float]:
        """The exact screen-space rectangle of one live crop element, revalidated against the snapshot."""
        element = self._element_for_action(surface, node_id)
        located = locate_uia_control(window, node_id)
        if element is not None:
            validate_live_node(located.node, element)
        rect = located.node.get("rect") or []
        if len(rect) != 4 or float(rect[2]) <= 0 or float(rect[3]) <= 0:
            raise AdapterError("invalid_bounds", "the crop element did not produce a window frame")
        return [float(v) for v in rect]

    def screenshot(self, surface: str, node_id: str | None = None) -> tuple[bytes, dict[str, Any]]:
        window = self._window_for(surface)
        before = self._uia_window_info(window)
        crop = None
        if node_id is not None:
            crop = self._crop_for_window(surface, window, node_id)
        fd, raw_path = tempfile.mkstemp(suffix=".png", prefix="grounder-capture-")
        os.close(fd)
        try:
            try:
                proc = subprocess.run(
                    [sys.executable, "-m", "grounder_tool.server.uia_capture", str(before["handle"]), str(before["pid"]), raw_path],
                    capture_output=True, text=True, timeout=8,
                )
            except subprocess.TimeoutExpired as exc:
                raise AdapterError("timeout", "the UIA capture helper did not finish within 8s") from exc
            if proc.returncode != 0:
                raise AdapterError("unavailable", f"window capture failed: {proc.stderr.strip() or proc.returncode}")
            after = self._uia_window_info(window)
            self._require_same_uia_window(before, after)
            if node_id is not None and self._crop_for_window(surface, window, node_id) != crop:
                raise AdapterError("stale_ref", "the crop element moved while the window was being captured")
            return load_window_png(
                raw_path, before["bounds"], crop, units="screen_pixels",
                pid=before["pid"], window_id=before["handle"],
            )
        finally:
            try:
                os.unlink(raw_path)
            except OSError:
                pass

    def _click_at(self, window: Any, surface: str, action: dict[str, Any]) -> dict[str, Any]:
        """One validated coordinate click: fresh binding must match the captured frame exactly."""
        frame, x, y = coordinate_target(action)
        info = self._surfaces.get(surface, {})
        page = self._last_pages.get(surface) or self.snapshot(surface)
        px, py = frame_screen_point(frame, x, y)
        int_x, int_y = math.floor(px), math.floor(py)
        # The click lands on the floored pixel: run the label-safety scan at that exact snapped point by
        # converting it back into frame coordinates, so a boundary rounding can never dodge a blocked label.
        bx, by, bw, bh = (float(v) for v in frame["window_bounds"])
        vw, vh = (float(v) for v in frame["viewport"])
        snapped_x = (int_x - bx) * (vw / bw)
        snapped_y = (int_y - by) * (vh / bh)
        enforce_coordinate_safety(
            page, frame, snapped_x, snapped_y, self.safety_policy,
            app=str(info.get("app", "")), window_title=str(info.get("title") or info.get("window_title") or ""),
            created_documents=self.created_documents,
        )
        fresh = self._uia_window_info(window)
        bounds = frame.get("window_bounds") or []
        same = (
            int(frame.get("pid") or -1) == fresh["pid"]
            and int(frame.get("window_id") or -1) == fresh["handle"]
            and len(bounds) == 4 and all(abs(float(a) - float(b)) <= 1.0 for a, b in zip(bounds, fresh["bounds"]))
        )
        if not same:
            raise AdapterError("stale_ref", "the window changed since the screenshot was captured")
        handle = fresh["handle"]
        if foreground_window_handle() != handle:
            raise AdapterError("unavailable", "the captured window is not the foreground window")
        if window_from_point_ancestor((int_x, int_y)) != handle:
            raise AdapterError("invalid_bounds", "the target pixel is covered by another window")
        try:
            from pywinauto import mouse

            mouse.click(coords=(int_x, int_y))
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError("action_failed", str(exc)) from exc
        return {"method": "SendInput click"}
