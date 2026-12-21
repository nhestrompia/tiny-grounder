"""Small pywinauto bridge for the element that currently owns system UIA focus."""
from __future__ import annotations

import queue
import re
import threading
from typing import Any


def _describe_focused_control(focused: Any) -> dict[str, Any] | None:
    """Read all UIA properties before leaving the worker's COM apartment."""
    if focused is None:
        return None
    try:
        info = focused.element_info
    except Exception:
        info = None
    try:
        role = str(getattr(info, "control_type", "") or "").strip().casefold() or "unknown"
    except Exception:
        role = "unknown"
    try:
        name = str(focused.window_text() or getattr(info, "name", "") or "")
    except Exception:
        name = str(getattr(info, "name", "") or "")
    value = None
    try:
        current = focused.iface_value.CurrentValue
        if current is not None:
            value = str(current)
    except Exception:
        pass
    if value is None:
        try:
            from grounder_tool.server.uia import _text_pattern_document_range

            document = _text_pattern_document_range(focused)
            if document is not None:
                value = str(document.GetText(512))
        except Exception:
            pass
    try:
        top = focused.top_level_parent()
        window_title = str(top.window_text() or getattr(top.element_info, "name", "") or "")
    except Exception:
        top = None
        window_title = ""
    result: dict[str, Any] = {"role": role, "name": name[:72]}
    try:
        element = info.element
        runtime_id = element.GetRuntimeId()
        if runtime_id:
            result["_runtime_id"] = tuple(int(part) for part in runtime_id)
    except Exception:
        pass
    try:
        handle = int(info.element.CurrentNativeWindowHandle or 0)
        if handle:
            result["_handle"] = handle
    except Exception:
        pass
    try:
        rect = focused.rectangle()
        result["_rect"] = [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)]
    except Exception:
        pass
    try:
        handle = int(getattr(top, "handle", 0) or 0)
        if handle:
            result["_top_handle"] = handle
    except Exception:
        pass
    if value is None:
        result["value_unavailable"] = True
    else:
        result["value"] = value[:512]
        if role in {"document", "grid", "cell"}:
            result["ends_with_newline"] = value.endswith(("\n", "\r"))
    if window_title:
        result["_window_title"] = window_title[:120]
    return result


def _focused_uia_wrapper() -> Any | None:
    """Acquire the focused wrapper on the calling thread's COM apartment."""
    try:
        from pywinauto.uia_defines import IUIA
        from pywinauto.uia_element_info import UIAElementInfo
        from pywinauto.controls.uiawrapper import UIAWrapper

        element = IUIA().iuia.GetFocusedElement()
        if element is not None:
            return UIAWrapper(UIAElementInfo(element))
    except Exception:
        pass

    # Older pywinauto builds expose get_focus only on some Desktop wrappers. Avoid an
    # unconditional attribute call: this VM's Desktop has no such method.
    try:
        from pywinauto import Desktop

        desktop = Desktop(backend="uia")
        getter = getattr(type(desktop), "get_focus", None)
        if callable(getter):
            return getter(desktop)
    except Exception:
        pass
    return None


def _read_focused_uia_control(include_cell: bool = False) -> dict[str, Any] | None:
    """Read focused properties on the worker's COM apartment."""
    focused = _focused_uia_wrapper()
    result = _describe_focused_control(focused)
    if not result or not include_cell:
        return result
    try:
        top = focused.top_level_parent()
        values: dict[str, str] = {}
        for control in top.descendants():
            info = control.element_info
            label = str(control.window_text() or getattr(info, "name", "") or "").strip().casefold()
            kind = str(getattr(info, "control_type", "") or "").strip().casefold()
            name_box_label = label == "name box" or bool(re.fullmatch(r"[a-z]{1,3}[0-9]+", label, re.IGNORECASE))
            if not name_box_label and label not in {"input line", "formula bar", "formula"}:
                continue
            if (name_box_label and kind not in {"edit", "textbox", "combobox"}) or (not name_box_label and kind not in {"edit", "document"}):
                continue
            try:
                value = control.iface_value.CurrentValue
            except Exception:
                continue
            if value is not None:
                values["name box" if name_box_label else label] = str(value)
        name_box = values.get("name box")
        formula = next((values[label] for label in ("input line", "formula bar", "formula") if label in values), None)
        if name_box is not None and formula is not None:
            result["_cell_readback"] = {"ref": name_box[:120], "content": formula[:120]}
    except Exception:
        pass
    return result


class _BoundedFocusReader:
    """Serialize global UIA focus reads and abandon slow provider calls after a short deadline."""

    def __init__(self, getter, timeout_seconds: float = 0.4) -> None:
        self.getter = getter
        self.timeout_seconds = timeout_seconds
        self._requests: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def _start(self) -> None:
        def run() -> None:
            try:
                import pythoncom

                pythoncom.CoInitialize()
            except Exception:
                try:
                    from comtypes import CoInitialize

                    CoInitialize()
                except Exception:
                    pass
            while True:
                request = self._requests.get()
                try:
                    request["value"] = self.getter(*request.get("args", ()), **request.get("kwargs", {}))
                except Exception:
                    request["value"] = None
                finally:
                    request["done"].set()

        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=run, name="uia-focus-reader", daemon=True)
                self._thread.start()

    def read(self, *args: Any, **kwargs: Any) -> Any | None:
        self._start()
        request: dict[str, Any] = {"done": threading.Event(), "value": None, "args": args, "kwargs": kwargs}
        try:
            self._requests.put_nowait(request)
        except queue.Full:
            return None
        if not request["done"].wait(self.timeout_seconds):
            return None
        return request["value"]


_FOCUS_READER = _BoundedFocusReader(_read_focused_uia_control)


def focused_uia_readback(*, include_cell: bool = False) -> dict[str, Any] | None:
    """Return focused UIA control, or None when a provider call exceeds the read budget."""
    return _FOCUS_READER.read(include_cell)


def focused_uia_control() -> Any | None:
    """Return a focused UIA wrapper for adapter dispatch on the current COM thread."""
    return _focused_uia_wrapper()

