"""Supported-operation hints and minimal payload examples for serialized controls."""

from __future__ import annotations

import re

from typing import Any, Iterable

from grounder.records import Element

_OPERATION_ORDER = ("type", "fill", "select_option", "set_checked", "select", "expand", "adjust", "click", "hover", "focus", "key")


def is_web_search_input(element: Element) -> bool:
    """A search input can take text directly, including ARIA autocomplete comboboxes."""
    return (
        element.source == "dom" and element.tag.casefold() == "input"
        and element.enabled and not element.readonly
        and (element.role == "searchbox" or (
            element.role in {"textbox", "combobox"}
            and element.text.strip().rstrip(":… .").casefold() == "search"
        ))
    )


def semantic_operations(element: Element, *, kind: str = "", role_defaults: bool = False) -> list[str]:
    """Operations implied by one extracted control's role/state, before adapter capability filtering."""
    role = element.role
    tag = element.tag.casefold()
    checked = element.checked
    selected = element.selected
    if role_defaults:
        if checked is None and role in {"checkbox", "radio", "switch"}:
            checked = False
        if selected is None and role in {"option", "tab", "menuitem"}:
            selected = False
    ops: list[str] = []
    input_combo = role == "combobox" and tag == "input" and element.source == "dom"
    if (role in {"textbox", "searchbox"} or input_combo) and not element.readonly:
        ops.append("type")
    if role == "slider":
        ops.append("adjust")
    if tag == "select" or (role == "combobox" and not input_combo) or element.submenu:
        ops.append("select_option")
    if role in {"checkbox", "radio", "switch"} or checked is not None:
        ops.append("set_checked")
    if role in {"option", "tab", "menuitem"} or selected is not None:
        ops.append("select")
    if element.expanded is not None:
        ops.append("expand")
    if input_combo or role in {"button", "link", "checkbox", "radio", "switch", "option", "tab", "menuitem", "image", "other", "unknown"}:
        ops.append("click")
    if kind in {"tree", "menu", "tab"}:
        ops.append("select")
    ops.extend(["hover", "focus"])
    return [op for op in _OPERATION_ORDER if op in ops]


def supported_operations(element: Element, capabilities: dict[str, bool] | None = None) -> list[str]:
    """Control-specific operations intersected with the active adapter's capabilities."""
    ops = semantic_operations(element)
    if capabilities is None:
        return ops
    return [op for op in ops if capabilities.get(op)]


def operation_example(op: str, ref: str, element: Element | None = None) -> dict[str, Any]:
    """One syntactically valid act payload for `op`, using the real ref whenever possible."""
    if op == "type":
        if element is not None and is_web_search_input(element):
            return {"op": "type", "ref": ref, "text": "<query>", "replace": True, "submit": True}
        return {"op": "type", "ref": ref, "text": "text", "replace": True}
    if op == "fill":
        return {"op": "fill", "fields": [{"ref": ref, "text": "text"}]}
    if op == "adjust":
        return {"op": "adjust", "ref": ref, "amount": 1}
    if op == "select_option":
        value = (element.value if element and element.value else "value")
        return {"op": "select_option", "ref": ref, "values": [value]}
    if op == "set_checked":
        checked = not bool(element.checked) if element and element.checked is not None else True
        return {"op": "set_checked", "ref": ref, "checked": checked}
    if op == "expand":
        return {"op": "expand", "ref": ref, "expanded": not bool(element and element.expanded)}
    if op in {"click", "select", "hover", "focus"}:
        return {"op": op, "ref": ref}
    if op == "key":
        return {"op": "key", "ref": ref, "chord": "ENTER"}
    return {"op": op, "ref": ref}


_CELL_REFERENCE_RE = re.compile(r"[A-Z]{1,3}[0-9]{1,5}(:[A-Z]{1,3}[0-9]{1,5})?")


def control_descriptor(
    element: Element,
    ref: str,
    *,
    capabilities: dict[str, bool] | None = None,
    include_examples: bool = True,
) -> dict[str, Any]:
    """Compact public identity plus exact operation guidance for a control candidate."""
    ops = supported_operations(element, capabilities)
    out: dict[str, Any] = {
        "ref": ref,
        "role": element.role,
        "label": element.text,
        "parent": element.context,
        "operations": ops,
    }
    if element.readonly:
        out["readonly"] = True
    if element.group:
        out["group"] = element.group
    if element.href:
        out["href"] = element.href
    if element.checked is not None:
        out["checked"] = element.checked
    if element.selected is not None:
        out["selected"] = element.selected
    if element.expanded is not None:
        out["expanded"] = element.expanded
    if not element.readonly and element.role in {"textbox", "combobox", "searchbox", "spinbutton"}:
        # Spreadsheet name boxes are editable controls whose live value is a cell reference (Excel and
        # LibreOffice share the pattern). They look identical to data-entry fields in flat control lists,
        # and mistaking one for the input line silently types data into a navigation control. The hint is
        # informational and only emitted on positive detection, so it costs nothing on ordinary controls.
        display = element.value if element.value not in (None, "") else element.text
        if isinstance(display, str) and _CELL_REFERENCE_RE.fullmatch(display.strip()):
            out["hint"] = "cell navigator: typing here jumps to a cell instead of entering data"
    if include_examples and ops:
        out["example"] = operation_example(ops[0], ref, element)
    return out


def operation_map(elements: Iterable[Element], capabilities: dict[str, bool] | None = None) -> dict[str, list[str]]:
    """Testing/introspection helper mapping node ids to supported operations."""
    return {element.node_id: supported_operations(element, capabilities) for element in elements if element.node_id}
