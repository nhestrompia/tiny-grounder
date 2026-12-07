"""Windows UI Automation desktop adapter.

The pywinauto dependency is confined to the live Windows adapter. The action dispatcher itself is
duck-typed and unit-tested on every platform with fakes, so non-Windows tests exercise validation and
pattern-selection logic without importing pywinauto.
"""

from __future__ import annotations

import subprocess
import sys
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
from grounder_tool.server.desktop import enforce_desktop_safety, resolve_declared_app
from grounder_tool.server.safety import CreatedDocumentRegistry, SafetyPolicy
from grounder_tool.server.waits import wait_until

UIA_CAPABILITIES: dict[str, bool] = {
    "surfaces": True,
    "open_app": True,
    "open_document": True,
    "open_window": True,
    "open_menu": True,
    "open_surface": True,
    "extract": True,
    "screenshot": False,
    "click": True,
    "type": True,
    "select_option": False,
    "set_checked": True,
    "select": True,
    "expand": True,
    "menu": True,
    "focus": True,
    "key": False,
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
    "screenshot": "screenshot capture is not implemented in the UIA adapter yet",
    "select_option": "use select for SelectionItem controls; combo-box option enumeration is not implemented",
    "key": "raw keyboard input is not exposed by the UIA adapter; text uses the Value pattern",
    "click_at": "coordinate input is deliberately not exposed on privacy-sensitive native surfaces",
    "modal_ownership": "UIA modal ownership is not normalised yet",
}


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
        if not self.capabilities.get(str(action.get("op", ""))):
            raise AdapterError("unsupported", self.capability_notes.get(str(action.get("op", "")), "unsupported UIA action"))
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
        resolve_declared_app(str(info.get("app", "")), action, self.declared_apps)
        control = None
        if node_id is not None:
            located = locate_uia_control(window, node_id)
            if element is not None:
                validate_live_node(located.node, element)
            control = located.control
        before_page = self._last_pages.get(surface)
        before = {"title": before_page.title if before_page else window.window_text(), "url": before_page.url if before_page else ""}
        try:
            result = perform_uia_action(window, control, action, element)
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
