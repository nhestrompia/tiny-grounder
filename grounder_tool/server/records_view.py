"""Pure record presentation and row-scoring helpers for server views."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urljoin

from grounder.features import content_tokens, query_tokens
from grounder.records import Collection, Element, Page, Row

RefForElement = Callable[[Element | None], str]


def absolute_destination(page: Page, href: str | None) -> str | None:
    if not href:
        return None
    return urljoin(page.url, href)


def element_state(element: Element) -> dict[str, Any]:
    state: dict[str, Any] = {"enabled": element.enabled}
    for key in ("checked", "selected", "expanded", "group"):
        value = getattr(element, key)
        if value is not None and value != "":
            state[key] = value
    if element.value is not None:
        state["value"] = element.value
    return state


def element_line(ref: str, element: Element) -> str:
    bits = [f"{key}={value}" for key, value in element_state(element).items()]
    suffix = "|" + ",".join(bits) if bits else ""
    return f"{ref}|{element.role}|{element.text}|{element.context}{suffix}"


def row_search_text(collection: Collection, row: Row) -> str:
    labels = {spec.get("id", ""): spec.get("label", spec.get("id", "")) for spec in collection.columns}
    parts = [collection.label]
    for cell in row.cells:
        parts.extend((labels.get(cell.column, cell.column), cell.text))
    return " ".join(part for part in parts if part)


def row_score(query: str, collection: Collection, row: Row) -> float:
    q = query_tokens(query)
    if not q:
        return 0.0
    tokens = content_tokens(row_search_text(collection, row))
    overlap = len(q & tokens) / len(q)
    if overlap <= 0:
        return 0.0
    exactish = q <= tokens or tokens <= q
    return (500.0 if exactish else 0.0) + overlap * 400.0


def row_for_element(page: Page, element: Element) -> tuple[Collection, Row] | tuple[None, None]:
    for collection in page.collections:
        for row in collection.rows:
            if element.id in row.actions or any(cell.ref == element.id for cell in row.cells):
                return collection, row
    return None, None


def actions_for(element: Element) -> list[str]:
    actions = ["click"]
    if element.role in {"textbox", "searchbox"}:
        actions.append("type")
    if element.role == "combobox":
        actions.extend(["type", "select_option"])
    if element.role in {"checkbox", "radio", "switch"}:
        actions.append("set_checked")
    if element.selected is not None:
        actions.append("select")
    if element.expanded is not None:
        actions.append("expand")
    return actions


def row_record(
    page: Page,
    collection: Collection,
    row: Row,
    ref_for_element: RefForElement,
) -> dict[str, Any]:
    """Expand one row into typed fields, values, refs and radio/checkbox group membership."""
    by_id = {element.id: element for element in page.elements}
    labels = {spec.get("id", ""): spec.get("label", spec.get("id", "")) for spec in collection.columns}
    fields = []
    values: dict[str, Any] = {}
    refs: dict[str, str] = {}
    group_name = ""
    for cell in row.cells:
        state_dict = dict(cell.state or {})
        rating = None
        if isinstance(state_dict.get("checked_of"), list) and len(state_dict["checked_of"]) == 2:
            rating = {"value": state_dict["checked_of"][0], "scale": state_dict["checked_of"][1]}
        elif state_dict.get("of") not in (None, "") and cell.value is not None:
            rating = {"value": cell.value, "scale": state_dict["of"]}
        if rating is not None:
            try:
                rating["percent"] = round(float(rating["value"]) / float(rating["scale"]) * 100, 6)
            except (TypeError, ValueError, ZeroDivisionError):
                pass
            state_dict["rating"] = rating
        if state_dict.get("group") and not group_name:
            group_name = str(state_dict["group"])
        ref = ref_for_element(by_id.get(cell.ref)) if cell.ref is not None else ""
        if ref:
            refs[cell.column] = ref
        destination = absolute_destination(page, cell.href)
        field = {
            "id": cell.column,
            "label": labels.get(cell.column, cell.column),
            "text": cell.text,
            "value": cell.value,
            "unit": cell.unit or None,
            "state": state_dict,
            "ref": ref or None,
            "href": cell.href or None,
            "destination": destination,
        }
        fields.append(field)
        values[cell.column] = {
            "text": cell.text,
            "value": cell.value,
            "unit": cell.unit or None,
            "state": state_dict,
        }
    action_refs = []
    for element_id in row.actions:
        ref = ref_for_element(by_id.get(element_id))
        if ref and ref not in action_refs:
            action_refs.append(ref)
    group = None
    if not group_name:
        for element_id in row.actions:
            element = by_id.get(element_id)
            if element is not None and element.group:
                group_name = element.group
                break
    if group_name:
        members = []
        checked_ref = None
        for element in page.elements:
            if element.group != group_name:
                continue
            ref = ref_for_element(element)
            members.append({
                "ref": ref,
                "label": element.text,
                "checked": element.checked,
                "selected": element.selected,
            })
            if element.checked is True:
                checked_ref = ref
        group = {"name": group_name, "members": members, "checked_ref": checked_ref}
    return {
        "collection": collection.id,
        "collection_label": collection.label,
        "collection_kind": collection.kind,
        "row_key": row.key,
        "key_quality": row.key_quality,
        "fields": fields,
        "values": values,
        "refs": refs,
        "action_refs": action_refs,
        "selected": row.selected,
        "expanded": row.expanded,
        "depth": row.depth,
        "parent_key": row.parent_key,
        "group": group,
    }

