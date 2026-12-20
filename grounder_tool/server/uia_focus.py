"""Small pywinauto bridge for the element that currently owns system UIA focus."""
from __future__ import annotations

from typing import Any


def focused_uia_control() -> Any | None:
    """Return a UIAWrapper for GetFocusedElement, with a guarded pywinauto fallback."""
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

