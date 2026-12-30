"""Resolve a desktop click by an exact label on the pre-dispatch observation."""
from __future__ import annotations

from typing import Any

from grounder.records import MAX_TEXT_CHARS, Page
from grounder_tool.server.errors import ServerError
from grounder_tool.server.refs import SurfaceState, ref_for_element

# Limit this shortcut to discrete controls. File rows, editors and window
# chrome need the stronger identity and intent supplied by an explicit ref.
_CLICK_ROLES = {"button", "checkbox", "radio", "switch", "tab", "menuitem", "link"}


def validate_label_click(action: dict[str, Any]) -> None:
    label = action["exact_label"]
    if (action.get("op") != "click" or action.keys() - {"op", "surface", "exact_label"}
            or not isinstance(label, str) or not label.strip() or len(label) >= MAX_TEXT_CHARS
            or ("surface" in action and (not isinstance(action["surface"], str) or not action["surface"].strip()))):
        raise ServerError("invalid_argument", "exact_label requires a plain click with a short, nonempty label and optional surface")


def exact_click_ref(state: SurfaceState, page: Page, label: str) -> str:
    recovery = {"next_call": {"tool": "find", "arguments": {"surface": state.id, "text": label}}}
    if getattr(page, "_grounder_unbound_popup", False):
        raise ServerError("unavailable", "a popup may belong to another window; inspect its owner and use a ref", recovery)
    if getattr(page, "_grounder_partial_tree", False):
        raise ServerError("unavailable", "the control tree is partial; use a visible ref", recovery)
    # Count conflicting controls before checking visibility or enabled state.
    # An inactive namesake must never cause us to choose another control.
    matches = [e for e in page.elements if e.text == label]
    if not matches:
        raise ServerError("unknown_control", "no exact label in the current window", recovery)
    if len(matches) != 1:
        raise ServerError("ambiguous_control", "multiple controls have this label; use a ref", recovery)
    element = matches[0]
    if (element.role not in _CLICK_ROLES or not element.node_id or element.chrome or element.collection_row
            or not element.in_viewport or not element.enabled or element.conf != 1
            or sum(e.node_id == element.node_id for e in page.elements) != 1):
        raise ServerError("not_actionable", "exact label needs one visible enabled control; inspect its ref", recovery)
    return ref_for_element(state, element)
