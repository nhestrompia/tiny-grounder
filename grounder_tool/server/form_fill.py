"""Exact resolution and canonicalization of batch form-fill operations."""

from __future__ import annotations

from typing import Any, Callable

from grounder.records import Element, Page
from grounder_tool.server.adapter import SurfaceAdapter
from grounder_tool.server.control_ops import control_descriptor
from grounder_tool.server.errors import ServerError
from grounder_tool.server.refs import SurfaceState, ref_for_element, validate_ref
from grounder_tool.server.semantic import canonical_label

TEXT_ROLES = {"textbox", "searchbox"}
CHOICE_ROLES = {"checkbox", "radio", "switch"}
MAX_FIELD_CANDIDATES = 5


def _field_value(item: dict[str, Any]) -> Any:
    return item.get("text") if "text" in item else item.get("value")


def _named_candidates(page: Page, name: str) -> list[Element]:
    wanted = canonical_label(name)
    if not wanted:
        return []
    controls = [
        element for element in page.elements
        if element.node_id and element.enabled and (element.role in TEXT_ROLES | CHOICE_ROLES or element.tag == "select")
    ]
    exact = [element for element in controls if canonical_label(element.text) == wanted]
    if exact:
        return exact
    # Labels occasionally land in context rather than text for native extraction. Require the complete label
    # as one context segment; never substring-match into a different field name.
    contextual = []
    for element in controls:
        parts = [canonical_label(part) for part in element.context.replace("·", "/").split("/")]
        if wanted in parts:
            contextual.append(element)
    return contextual


def _available_fields(state: SurfaceState, page: Page, adapter: SurfaceAdapter) -> list[dict[str, Any]]:
    out = []
    for element in page.elements:
        if not element.node_id or not (element.role in TEXT_ROLES | CHOICE_ROLES or element.tag == "select"):
            continue
        out.append(control_descriptor(element, ref_for_element(state, element), capabilities=adapter.capabilities))
        if len(out) >= MAX_FIELD_CANDIDATES:
            break
    return out


def _resolve_named_field(state: SurfaceState, page: Page, adapter: SurfaceAdapter, item: dict[str, Any], index: int) -> Element:
    name = str(item.get("name") or item.get("label") or item.get("field") or "")
    candidates = _named_candidates(page, name)
    if len(candidates) == 1:
        return candidates[0]
    available = _available_fields(state, page, adapter)
    if not candidates:
        raise ServerError(
            "invalid_argument",
            f"fill field {index} named {name!r} does not match a visible enabled form control",
            {"available_fields": available, "dispatched": False},
        )
    raise ServerError(
        "invalid_argument",
        f"fill field {index} named {name!r} is ambiguous",
        {"candidates": available, "dispatched": False},
    )


def _operation_for_element(element: Element, value: Any, item: dict[str, Any]) -> dict[str, Any]:
    if element.role in TEXT_ROLES or (element.tag in {"input", "textarea"} and element.role not in CHOICE_ROLES):
        return {
            "op": "type",
            "text": str(value),
            "replace": bool(item.get("replace", True)),
            **({"submit": True} if item.get("submit") is True else {}),
        }
    if element.tag == "select" or element.role == "combobox":
        return {"op": "select_option", "values": [str(value)]}
    if element.role in CHOICE_ROLES:
        if isinstance(value, bool):
            return {"op": "set_checked", "checked": value}
        lowered = str(value).strip().casefold()
        if lowered in {"true", "checked", "yes", "on", "1"}:
            return {"op": "set_checked", "checked": True}
        if lowered in {"false", "unchecked", "no", "off", "0"}:
            return {"op": "set_checked", "checked": False}
    raise ServerError(
        "invalid_argument",
        f"field {element.text!r} with role {element.role!r} cannot be filled with a plain value",
        {"dispatched": False},
    )


def resolve_fill_fields(
    state: SurfaceState,
    page: Page,
    adapter: SurfaceAdapter,
    fields: list[dict[str, Any]],
    recovery: Callable[[Element | None], dict[str, Any]],
    *,
    strict: bool = False,
) -> list[dict[str, Any]]:
    """Resolve every batch entry before dispatch, so name/ref errors never partially mutate the form."""
    resolved: list[dict[str, Any]] = []
    for index, item in enumerate(fields):
        if item.get("ref"):
            element, resolution, node = validate_ref(state, adapter, str(item["ref"]), recovery, strict=strict)
        else:
            element = _resolve_named_field(state, page, adapter, item, index)
            node = element.node_id
            resolution = adapter.resolve(state.id, node)
            if resolution is None:
                raise ServerError("stale_ref", f"fill field {index} backing node is gone", {"dispatched": False})
            if not resolution.get("enabled", False):
                raise ServerError("disabled", f"fill field {index} named {element.text!r} is disabled", {"dispatched": False})
        operation = _operation_for_element(element, _field_value(item), item)
        resolved.append({
            **operation,
            "node_id": node,
            "ref": ref_for_element(state, element),
            "name": element.text,
            **({"re_resolved": True} if resolution.get("re_resolved") else {}),
        })
    return resolved
