"""Compact primary-form controls for open and action receipts."""

from __future__ import annotations

import json
from typing import Any

from grounder.records import Element, Page
from grounder_tool.server.refs import SurfaceState, ref_for_element

FORM_CONTROL_LIMIT = 12
FORM_RECEIPT_CHARS = 900
FIELD_ROLES = {"textbox", "searchbox", "combobox", "checkbox", "radio", "switch", "slider", "spinbutton"}
SUBMIT_LABELS = {
    "apply", "apply filters", "filter", "search", "submit", "run", "run report", "go", "update",
    "generate", "generate report", "view", "view report", "show", "show results", "save", "ok",
}
EXCLUDED_WORDS = ("newsletter", "subscribe", "sign in", "signin", "log in", "login", "password")


def primary_collection_empty_or_absent(page: Page) -> bool:
    """Whether the receipt's primary collection position has no visible rows."""
    if not page.collections:
        return True
    return len(page.collections[0].rows) == 0


def _compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _clip(text: Any, limit: int) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: max(0, limit - 1)].rstrip() + "…"


def _row_control_ids(page: Page) -> set[int]:
    ids: set[int] = set()
    for collection in page.collections:
        for row in collection.rows:
            ids.update(int(item) for item in row.actions if isinstance(item, int))
            for cell in row.cells:
                if cell.ref is not None:
                    ids.add(int(cell.ref))
    return ids


def _fallback_candidates(page: Page) -> dict[int, dict[str, Any]]:
    """Best-effort form grouping for non-DOM adapters and unit fixtures without extractor metadata."""
    row_ids = _row_control_ids(page)
    fields: dict[int, dict[str, Any]] = {}
    buttons: dict[int, dict[str, Any]] = {}
    for element in page.elements:
        if element.id in row_ids or element.enabled is False or not element.node_id:
            continue
        label_context = f"{element.text} {element.context} {element.group}".casefold()
        if any(word in label_context for word in EXCLUDED_WORDS):
            continue
        if element.role in FIELD_ROLES and element.text:
            if element.role == "searchbox" and "search" in element.text.casefold() and not element.context:
                continue
            fields[element.id] = {"element": element.id, "kind": "field"}
        elif element.role == "button" and element.text.casefold() in SUBMIT_LABELS:
            buttons[element.id] = {"element": element.id, "kind": "submit"}
    if not fields:
        return {}
    out = dict(fields)
    out.update(buttons)
    return out


def receipt_form_controls(state: SurfaceState, page: Page) -> list[dict[str, Any]]:
    """Bounded executable controls for a primary filter/report form, or an empty list.

    DOM extraction supplies form membership, submit association, row-control exclusion and select options.
    The fallback is deliberately conservative for adapter-produced test doubles that lack that metadata.
    """
    desktop_adapter = state.adapter in {"ax", "uia"}
    if not desktop_adapter and not primary_collection_empty_or_absent(page):
        return []
    raw_items = getattr(page, "form_controls", None)
    if isinstance(raw_items, list):
        candidates = {
            int(item["element"]): dict(item)
            for item in raw_items
            if isinstance(item, dict) and isinstance(item.get("element"), int)
        }
    else:
        candidates = _fallback_candidates(page)
    if not any(item.get("kind") == "field" for item in candidates.values()):
        return []

    # Elements inside collection rows are row content, not form fields: desktop adapters like Explorer
    # realize every visible cell as an edit control, and treating them as form inputs both floods the
    # receipt with per-row noise and misleads agents into form-filling a file list.
    row_content = {
        element_id
        for collection in page.collections
        for row in collection.rows
        for element_id in row.actions
    }

    controls: list[dict[str, Any]] = []
    for element in page.elements:
        if element.id in row_content:
            continue
        item = candidates.get(element.id)
        if item is None or len(controls) >= FORM_CONTROL_LIMIT:
            continue
        ref = ref_for_element(state, element)
        if not ref:
            continue
        control: dict[str, Any] = {
            "ref": ref,
            "label": _clip(element.text, 56),
            "role": element.role,
        }
        if item.get("kind") == "field":
            value = element.selected_option if element.selected_option else element.value
            if value is not None:
                control["value"] = _clip(value, 80)
            options = item.get("options")
            if isinstance(options, list) and options:
                control["options"] = [_clip(option, 32) for option in options[:6] if str(option or "").strip()]
        else:
            control["kind"] = "submit"
        controls.append(control)

    controls = controls[:FORM_CONTROL_LIMIT]
    while controls and len(_compact_json(controls)) > FORM_RECEIPT_CHARS:
        controls.pop()
    if controls and len(_compact_json(controls)) > FORM_RECEIPT_CHARS:
        return []
    return controls
