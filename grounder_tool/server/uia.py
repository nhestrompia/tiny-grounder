"""Windows UI Automation desktop adapter.

The pywinauto dependency is confined to the live Windows adapter. The action dispatcher itself is
duck-typed and unit-tested on every platform with fakes, so non-Windows tests exercise validation and
pattern-selection logic without importing pywinauto.
"""

from __future__ import annotations

import math
import ntpath
import os
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Any, ClassVar

from grounder.extract.uia import (
    dump_focused_window,
    is_included_uia_node,
    live_uia_elements_by_node_id,
    page_from_tree,
    serialize_uia_element,
    serialize_uia_element_cached,
    shallow_current_uia_element,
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


def _is_uia_timeout(exc: BaseException) -> bool:
    text = str(exc).casefold()
    return "-2146233083" in text or "0x80131505" in text or "timed out" in text or "timeout" in text


def _control_is_alive(control: Any) -> bool:
    try:
        element = getattr(getattr(control, "element_info", None), "element", None)
        if element is not None:
            element.CurrentControlType
            return True
        control.rectangle()
        return True
    except Exception:
        return False


def _modal_or_transition_for_window(window: Any) -> bool:
    """Whether a same-process foreground/owned dialog appeared after a provider-side Invoke timeout."""
    owner = _window_handle(window)
    if owner is None:
        return False
    try:
        import win32gui
        import win32process

        pid = int(win32process.GetWindowThreadProcessId(owner)[1])
        foreground = win32gui.GetForegroundWindow()
        if foreground and foreground != owner:
            try:
                if int(win32process.GetWindowThreadProcessId(foreground)[1]) == pid:
                    return True
            except Exception:
                pass
        matches: list[int] = []

        def enum_proc(hwnd: int, extra: list[int]) -> bool:
            try:
                if hwnd != owner and win32gui.IsWindowVisible(hwnd) and int(win32gui.GetWindow(hwnd, 4)) == owner:
                    extra.append(hwnd)
            except Exception:
                pass
            return True

        win32gui.EnumWindows(enum_proc, matches)
        return bool(matches)
    except Exception:
        foreground = foreground_window_handle()
        return bool(foreground and foreground != owner)


def _invoke_control(window: Any, control: Any) -> dict[str, Any]:
    """Invoke a control without letting a modal provider block the automation thread.

    UIA providers commonly implement a modal-opening Invoke synchronously: the action starts, then the COM
    call remains until the modal closes (or COM reports a timeout). The invocation itself is still dispatched,
    so cap the synchronous wait and treat a still-running provider call as asynchronous input rather than
    freezing every subsequent extraction and remediation step.
    """
    iface = _pattern(control, "iface_invoke")
    outcome: dict[str, Any] = {}
    finished = threading.Event()

    def worker() -> None:
        try:
            try:
                import pythoncom

                pythoncom.CoInitialize()
            except Exception:
                pass
            iface.Invoke()
            outcome["ok"] = True
        except Exception as exc:  # propagated in the controlling thread below
            outcome["error"] = exc
        finally:
            try:
                import pythoncom

                pythoncom.CoUninitialize()
            except Exception:
                pass
            finished.set()

    thread = threading.Thread(target=worker, name="grounder-uia-invoke", daemon=True)
    thread.start()
    if finished.wait(0.75):
        error = outcome.get("error")
        if error is None:
            return {"method": "Invoke"}
        if _is_uia_timeout(error) and (_modal_or_transition_for_window(window) or not _control_is_alive(control)):
            return {"method": "Invoke", "timeout_tolerated": True}
        raise error
    return {"method": "Invoke", "async": True}


def _native_window_handle(control: Any) -> int | None:
    try:
        element = getattr(getattr(control, "element_info", None), "element", None)
        value = getattr(element, "CurrentNativeWindowHandle", 0) if element is not None else 0
        return int(value) if value else None
    except Exception:
        return None


def _send_message_timeout(hwnd: int, message: int, wparam: int, lparam: int, timeout_ms: int) -> bool:
    """Isolated Win32 SendMessageTimeout call; tests patch this rather than exposing a Windows dependency."""
    import ctypes

    result = ctypes.c_ulong()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    # No SMTO_ABORTIFHUNG: a modal click handler legitimately remains busy after dispatching the click.
    sent = user32.SendMessageTimeoutW(int(hwnd), int(message), int(wparam), int(lparam), 0, int(timeout_ms), ctypes.byref(result))
    return bool(sent) or ctypes.get_last_error() == 1460  # ERROR_TIMEOUT means the receiver is still executing the click.


def _native_button_click(control: Any) -> dict[str, Any] | None:
    """Asynchronously activate an HWND-backed button with BM_CLICK.

    Unlike a synchronous UIA Invoke provider call, a window-message click returns to the normal message
    loop before a click handler opens a modal dialog. A timeout therefore still means the click was
    delivered; the mandatory post-action extraction supplies the outcome evidence.
    """
    hwnd = _native_window_handle(control)
    if hwnd is None:
        return None
    try:
        if not _send_message_timeout(hwnd, 0x00F5, 0, 0, 180):  # BM_CLICK
            return None
        return {"method": "BM_CLICK", "windowed": True}
    except Exception:
        return None


def _menu_label(text: Any) -> str:
    """Canonical visible menu-item label: mnemonics, ellipsis and accelerators are display details."""
    value = str(text or "").split("\t", 1)[0]
    value = value.replace("&", "").replace("...", "")
    return " ".join(value.split()).casefold()


def _menu_items(window: Any) -> list[Any]:
    try:
        return list(window.descendants(control_type="MenuItem"))
    except Exception:
        return []


def _find_menu_item(window: Any, label: str, timeout: float = 0.8) -> Any | None:
    wanted = _menu_label(label)
    deadline = time.monotonic() + timeout
    while True:
        for item in _menu_items(window):
            try:
                if _menu_label(item.window_text() or getattr(item.element_info, "name", "")) == wanted:
                    return item
            except Exception:
                continue
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.04)


def _open_menu_item(item: Any) -> None:
    """Open one menu item using the strongest pattern it exposes, with input only as a fallback."""
    try:
        expand = getattr(item, "iface_expand_collapse")
        expand.Expand()
        return
    except Exception:
        pass
    try:
        invoke = getattr(item, "iface_invoke")
        invoke.Invoke()
        return
    except Exception:
        pass
    item.click_input()


def _perform_uia_menu(window: Any, path: list[Any]) -> dict[str, Any]:
    """Traverse menu items exposed through UIA rather than assuming a Win32 HMENU-backed menu bar."""
    parts = [str(part) for part in path if str(part).strip()]
    if not parts:
        raise AdapterError("invalid_argument", "menu requires a non-empty path")
    traversed: list[str] = []
    for depth, part in enumerate(parts):
        # The first level is present while closed. Popup items materialize only after the parent opens,
        # so each later lookup waits briefly for the provider to realize them.
        item = _find_menu_item(window, part, timeout=0.15 if depth == 0 else 0.8)
        if item is None:
            raise AdapterError("not_found", f"menu path item {part!r} was not found after {'->'.join(traversed)!r}")
        if depth == len(parts) - 1:
            outcome = _invoke_control(window, item)
            return {"method": "UIA menuitem Invoke" if outcome["method"] == "Invoke" else outcome["method"]}
        try:
            _open_menu_item(item)
        except Exception as exc:
            raise AdapterError("not_found", f"menu path item {part!r} could not be opened: {exc}") from exc
        traversed.append(part)
    raise AdapterError("invalid_argument", "menu requires a non-empty path")


def _scrollable_candidates(control: Any | None, window: Any) -> list[Any]:
    candidates: list[Any] = []
    current = control
    for _depth in range(9):
        if current is None:
            break
        candidates.append(current)
        try:
            current = current.parent()
        except Exception:
            current = None
    candidates.append(window)
    out = []
    seen = set()
    for candidate in candidates:
        identity = id(candidate)
        if identity not in seen:
            seen.add(identity)
            out.append(candidate)
    return out


def _scroll_pattern_usable(candidate: Any, direction: str) -> bool:
    try:
        iface = candidate.iface_scroll
    except Exception:
        return False
    try:
        if direction in {"up", "down"}:
            return bool(iface.CurrentVerticallyScrollable)
        return bool(iface.CurrentHorizontallyScrollable)
    except Exception:
        return False


def _scroll_center(control: Any) -> tuple[int, int] | None:
    try:
        rect = control.rectangle()
        return int((rect.left + rect.right) / 2), int((rect.top + rect.bottom) / 2)
    except Exception:
        return None


def _perform_uia_scroll(window: Any, control: Any | None, action: dict[str, Any]) -> dict[str, Any]:
    """Scroll through the nearest usable owner, then ScrollItem, then wheel input over the target."""
    direction = str(action.get("direction", "down")).casefold()
    pages = max(1, round(float(action.get("pages", 1))))
    candidates = _scrollable_candidates(control, window)
    for candidate in candidates:
        try:
            candidate.iface_scroll
            pattern_known = True
        except Exception:
            pattern_known = False
        if pattern_known and not _scroll_pattern_usable(candidate, direction):
            continue
        try:
            candidate.scroll(direction, "page", count=pages, retry_interval=0)
            return {"method": "Scroll", "target": "nearest-scrollable-owner"}
        except (AttributeError, TypeError):
            continue
        except Exception:
            continue
    if control is not None:
        try:
            _pattern(control, "iface_scroll_item").ScrollIntoView()
            return {"method": "ScrollItem.ScrollIntoView"}
        except AdapterError:
            pass
        except Exception:
            pass
    if direction in {"up", "down"}:
        point = _scroll_center(control) if control is not None else _scroll_center(window)
        if point is not None:
            try:
                from pywinauto import mouse

                wheel = (-1 if direction == "down" else 1) * pages
                mouse.scroll(coords=point, wheel_dist=wheel)
                return {"method": "SendInput wheel"}
            except Exception:
                pass
    raise AdapterError("not_actionable", "the target does not expose the UIA Scroll pattern")


def perform_uia_action(window: Any, control: Any | None, action: dict[str, Any], element: Element | None = None) -> dict[str, Any]:
    """Dispatch one validated action through UIA control patterns on duck-typed pywinauto wrappers."""
    op = str(action.get("op", ""))

    if op == "click":
        if control is None:
            raise AdapterError("invalid_argument", "click requires a node reference")
        is_button = element is not None and (element.role == "button" or element.tag.casefold() in {"button", "splitbutton"})
        if is_button:
            native = _native_button_click(control)
            if native is not None:
                return native
        return _invoke_control(window, control)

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
        return _perform_uia_scroll(window, control, action)

    if op == "menu":
        path = action.get("path") or []
        if not isinstance(path, list) or not path:
            raise AdapterError("invalid_argument", "menu requires a non-empty path")
        return _perform_uia_menu(window, path)

    if op == "focus":
        activated = activate_uia_window(window)
        (control or window).set_focus()
        return {"method": "SetFocus", "foreground": activated}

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


def uia_node_label(node: dict[str, Any]) -> str:
    """The visible control label used in extraction identity comparisons."""
    return " ".join(str(node.get("visible_text") or node.get("name") or "").split())


def _win32_control_text(hwnd: int) -> str:
    """Read a native Win32 control caption, the only source for visible text overridden by UIA names."""
    try:
        import win32gui

        return str(win32gui.GetWindowText(int(hwnd)) or "")
    except Exception:
        return ""


def populate_win32_visible_text(node: dict[str, Any]) -> dict[str, Any]:
    """Fill `visible_text` for HWND-backed static controls in-place and return the node."""
    try:
        hwnd = int(node.get("native_window_handle") or 0)
    except Exception:
        hwnd = 0
    if hwnd and str(node.get("control_type", "")).casefold() == "text":
        text = _win32_control_text(hwnd)
        if text and text != str(node.get("name") or ""):
            node["visible_text"] = text
    return node


def populate_win32_visible_text_tree(node: dict[str, Any]) -> None:
    populate_win32_visible_text(node)
    for child in node.get("children") or []:
        if isinstance(child, dict):
            populate_win32_visible_text_tree(child)


def augment_explorer_shell_item_names(root: dict[str, Any], items: list[tuple[str, str, str]]) -> int:
    """Attach filesystem-real names to Explorer rows whose shell display names hide extensions."""
    if not items:
        return 0
    by_index = list(items)
    by_display: dict[str, list[tuple[str, str, str]]] = {}
    for item in items:
        by_display.setdefault(" ".join(item[0].casefold().split()), []).append(item)
    changed = 0

    def visit(node: dict[str, Any]) -> None:
        nonlocal changed
        ctype = str(node.get("control_type", "")).casefold()
        if ctype in {"listitem", "dataitem", "treeitem"}:
            display_name = " ".join(str(node.get("name") or "").casefold().split())
            item = None
            try:
                index = int(str(node.get("automation_id") or ""))
            except (TypeError, ValueError):
                index = -1
            if 0 <= index < len(by_index) and " ".join(by_index[index][0].casefold().split()) == display_name:
                item = by_index[index]
            else:
                matches = by_display.get(display_name) or []
                if len(matches) == 1:
                    item = matches[0]
            if item is not None:
                semantic = item[1]
                if semantic and semantic != str(node.get("name") or ""):
                    node["semantic_name"] = semantic
                    node["shell_path"] = item[2]
                    for child in node.get("children") or []:
                        if not isinstance(child, dict):
                            continue
                        if str(child.get("control_type", "")).casefold() == "edit" and str(child.get("name") or "").casefold() == "name":
                            child["semantic_name"] = semantic
                            break
                    changed += 1
        for child in node.get("children") or []:
            if isinstance(child, dict):
                visit(child)

    visit(root)
    return changed


def explorer_shell_items(window: Any) -> list[tuple[str, str, str]]:
    """Read the folder items for a File Explorer HWND through the supported Shell Automation object."""
    handle = _window_handle(window)
    if handle is None:
        return []
    try:
        import win32gui

        if str(win32gui.GetClassName(handle)) not in {"CabinetWClass", "ExploreWClass"}:
            return []
    except Exception:
        return []
    try:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        shell = win32com.client.Dispatch("Shell.Application")
        for shell_window in shell.Windows():
            try:
                if int(shell_window.HWND) != handle:
                    continue
                out = []
                for item in shell_window.Document.Folder.Items():
                    display = str(item.Name or "")
                    path = str(item.Path or "")
                    semantic = ntpath.basename(path) or display
                    if display:
                        out.append((display, semantic, path))
                return out
            except Exception:
                continue
    except Exception:
        pass
    return []


def validate_live_node(node: dict[str, Any], element: Element) -> None:
    """Ensure the freshly resolved UIA node is the same control captured in the live reference."""
    control_type = str(node.get("control_type", "")).casefold()
    if element.tag and control_type != element.tag.casefold():
        raise AdapterError("stale_ref", f"fresh control type {control_type!r} does not match {element.tag!r}")
    labels = {uia_node_label(node)}
    if node.get("semantic_name"):
        labels.add(" ".join(str(node.get("semantic_name")).split()))
    if element.text not in labels:
        raise AdapterError("stale_ref", "fresh control label does not match the referenced element")
    bounds = node.get("rect") or []
    if len(bounds) == 4 and len(element.abs_box) == 4 and any(
        abs(float(a) - float(b)) > 3.0 for a, b in zip(bounds, element.abs_box)
    ):
        raise AdapterError("invalid_bounds", "the referenced control moved since the revision was captured")


def _uia_wrapper_for_element(element: Any) -> Any:
    """Construct a pywinauto wrapper around an existing full-reference IUIAutomationElement."""
    from pywinauto.controls.uiawrapper import UIAWrapper
    from pywinauto.uia_element_info import UIAElementInfo

    return UIAWrapper(UIAElementInfo(element))


def locate_uia_control(
    window: Any,
    node_id: str,
    cached_elements: dict[str, tuple[Any, dict[str, Any]]] | None = None,
) -> LocatedControl:
    """Resolve one deterministic extracted node id to a live pywinauto UIAWrapper."""
    if cached_elements is not None:
        cached = cached_elements.get(node_id)
        if cached is not None:
            element, captured_node = cached
            try:
                fresh_node = populate_win32_visible_text(shallow_current_uia_element(element))
                for key in ("semantic_name", "shell_path"):
                    if captured_node.get(key):
                        fresh_node[key] = captured_node[key]
                return LocatedControl(_uia_wrapper_for_element(element), fresh_node)
            except Exception as exc:
                raise AdapterError("stale_ref", f"UIA node {node_id} no longer refers to a live control") from exc
    try:
        from pywinauto.controls.uiawrapper import UIAWrapper
    except ImportError as exc:
        raise AdapterError("unsupported", "install the Windows-only extra: pip install tiny-grounder[windows]") from exc
    used_ids: set[str] = set()

    def visit(info: Any, path: str) -> LocatedControl | None:
        node = populate_win32_visible_text(shallow_uia_element(info))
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


def activate_uia_window(window: Any) -> bool:
    """Best-effort foreground activation for a window opened or focused through the adapter."""
    if sys.platform != "win32":
        return False
    handle = _window_handle(window)
    if handle is None:
        return False
    try:
        import win32gui

        if win32gui.IsIconic(handle):
            win32gui.ShowWindow(handle, 9)  # SW_RESTORE
        else:
            win32gui.ShowWindow(handle, 5)  # SW_SHOW
        win32gui.BringWindowToTop(handle)
        win32gui.SetForegroundWindow(handle)
        return bool(win32gui.GetForegroundWindow() == handle)
    except Exception:
        return False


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
        self._last_uia_elements: dict[str, dict[str, tuple[Any, dict[str, Any]]]] = {}
        self._window_wrappers: dict[int, Any] = {}
        self.declared_apps = {str(app) for app in declared_apps if str(app).strip()}
        self.safety_policy = safety_policy or SafetyPolicy.default()
        self.created_documents = CreatedDocumentRegistry()
        self.capabilities = dict(self.capabilities, click_at=self.safety_policy.allow_desktop_click_at)

    def _window_handles(self) -> list[int] | None:
        try:
            import win32gui
        except ImportError:
            return None
        handles: list[int] = []

        def enum_proc(hwnd: int, extra: list[int]) -> bool:
            try:
                if win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd):
                    extra.append(int(hwnd))
            except Exception:
                pass
            return True

        try:
            win32gui.EnumWindows(enum_proc, handles)
            return handles
        except Exception as exc:
            raise AdapterError("extract_failed", str(exc)) from exc

    def _wrap_window_handle(self, hwnd: int) -> Any:
        wrappers = getattr(self, "_window_wrappers", None)
        if wrappers is None:
            wrappers = self._window_wrappers = {}
        cached = wrappers.get(int(hwnd))
        if cached is not None:
            return cached
        try:
            from pywinauto.controls.uiawrapper import UIAWrapper
            from pywinauto.uia_element_info import UIAElementInfo

            wrapper = UIAWrapper(UIAElementInfo(int(hwnd)))
            wrappers[int(hwnd)] = wrapper
            return wrapper
        except Exception as exc:
            raise AdapterError("extract_failed", str(exc)) from exc

    def _windows(self) -> list[Any]:
        """Enumerate visible top-level HWNDs directly, then wrap each as UIA.

        Desktop().windows() performs one deep root-tree query. Besides being slower, that query can omit
        owned modal WinForms windows while their owner is disabled. Win32 enumeration is shallow and exact;
        UIA is still the authority for each returned window's control tree.
        """
        try:
            import win32gui
            from pywinauto.controls.uiawrapper import UIAWrapper
            from pywinauto.uia_element_info import UIAElementInfo
        except ImportError:
            try:
                return [w for w in self._desktop.windows() if w.window_text()]
            except Exception as exc:
                raise AdapterError("extract_failed", str(exc)) from exc
        try:

            handles: list[int] = []

            def enum_proc(hwnd: int, extra: list[int]) -> bool:
                try:
                    if win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd):
                        extra.append(int(hwnd))
                except Exception:
                    pass
                return True

            win32gui.EnumWindows(enum_proc, handles)
            out = []
            for hwnd in handles:
                try:
                    out.append(UIAWrapper(UIAElementInfo(hwnd)))
                except Exception:
                    continue
            return out
        except Exception as exc:
            raise AdapterError("extract_failed", str(exc)) from exc

    def surfaces(self) -> list[dict[str, Any]]:
        out = []
        seen = set()
        try:
            import win32gui
            import win32process
        except Exception as exc:
            raise AdapterError("extract_failed", str(exc)) from exc
        handles = self._window_handles()
        if handles is None:
            handles = [handle for handle in (_window_handle(window) for window in self._windows()) if handle is not None]
        for handle in handles:
            try:
                title = str(win32gui.GetWindowText(handle) or "")
                active = bool(win32gui.GetForegroundWindow() == handle)
                process = str(win32process.GetWindowThreadProcessId(handle)[1])
            except Exception:
                continue
            sid = f"uia-{handle}"
            seen.add(sid)
            info = self._surfaces.setdefault(sid, {"id": sid, "kind": "desktop.window", "parent": None, "adapter": self.name})
            self.declared_apps.add(process)
            info.update({"title": title, "active": active, "handle": handle, "app": process})
            out.append(dict(info, supported_operations=self.supported_operations()))
        for sid in list(self._surfaces):
            if sid not in seen:
                self._surfaces.pop(sid, None)
                self._last_pages.pop(sid, None)
                self._last_uia_elements.pop(sid, None)
                try:
                    getattr(self, "_window_wrappers", {}).pop(int(sid.removeprefix("uia-")), None)
                except Exception:
                    pass
        return out

    def _active_window(self) -> Any:
        handles = self._window_handles()
        if handles is not None:
            try:
                import win32gui

                foreground = int(win32gui.GetForegroundWindow() or 0)
            except Exception:
                foreground = 0
            if foreground in handles:
                return self._wrap_window_handle(foreground)
        else:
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
        handles = self._window_handles()
        if handles is not None:
            if handle in handles:
                return self._wrap_window_handle(handle)
        else:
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
            try:
                rawnode, elements_by_path = serialize_uia_element_cached(
                    window.element_info.element,
                    handle=_window_handle(window),
                )
            except Exception:
                rawnode = serialize_uia_element(window.element_info)
                elements_by_path = {}
            populate_win32_visible_text_tree(rawnode)
            augment_explorer_shell_item_names(rawnode, explorer_shell_items(window))
            raw = {"window": rawnode, "title": window.window_text()}
            page = page_from_tree(raw, page_id=surface, site=window.window_text() or "windows")
            self._last_uia_elements[surface] = (
                live_uia_elements_by_node_id(rawnode, elements_by_path) if elements_by_path else {}
            )
        for element in page.elements:
            if not element.node_id:
                element.node_id = f"uia{element.id}"
        self._last_pages[surface] = page
        return page

    def wait_for_new_surface(self, before: set[str], timeout: float = 8.0) -> str:
        """Wait until window enumeration observes a surface absent from `before` (or an active fallback)."""
        candidate = ""
        observations = 0

        def appeared() -> str | None:
            nonlocal candidate, observations
            current = {info["id"] for info in self.surfaces()}
            new = sorted(current - before)
            if candidate not in new:
                candidate = ""
                observations = 0
            if not candidate:
                if not new:
                    return None
                candidate = new[0]
                observations = 1
                return None
            observations += 1
            return candidate if observations >= 3 else None

        found = wait_until(appeared, timeout, interval=UIA_SURFACE_POLL_INTERVAL_SECONDS)
        if found:
            return found
        active = next((info["id"] for info in self.surfaces() if info.get("active")), "")
        if active:
            return active
        raise AdapterError("open_failed", "the target did not expose an observable window")

    def _wait_for_surface(self, before: set[str], timeout: float = 8.0) -> str:
        return self.wait_for_new_surface(before, timeout)

    def cached_action_available(self, surface: str, node: dict[str, Any] | None) -> bool:
        """A live UIA ref remains valid because extraction keeps its full-reference automation element."""
        node_id = str(node.get("node_id") if isinstance(node, dict) else node or "")
        cached = self._last_uia_elements.get(surface, {}).get(node_id)
        if cached is None:
            return False
        element, _ = cached
        try:
            shallow_current_uia_element(element)
            return True
        except Exception:
            return False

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
        surface = self._wait_for_surface(before)
        try:
            activate_uia_window(self._window_for(surface))
        except Exception:
            pass
        return surface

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
                located = locate_uia_control(window, node_id, cached_elements=getattr(self, "_last_uia_elements", {}).get(surface))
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
        located = locate_uia_control(window, node_id, cached_elements=getattr(self, "_last_uia_elements", {}).get(surface))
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
