"""Shared discovery and verification primitives for visible collection filters."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from grounder.records import Element, Page, Row
from grounder_tool.server.navigation_model import FilterRequest
from grounder_tool.server.refs import SurfaceState, ref_for_element
from grounder_tool.server.semantic import active_view_state, canonical_label, navigation_collection

COUNT_TEXT_RE = re.compile(r"(?:\s+\d[\d,]*(?:\.\d+)?\s+(?:items?|results?|records?|reviews?))+\s*$", re.IGNORECASE)
PAREN_COUNT_TEXT_RE = re.compile(r"\s*\(\d[\d,]*\)\s*$", re.IGNORECASE)
ITEM_OR_COUNT_RE = re.compile(r"\b\d[\d,]*\s+(?:items?|results?|records?|reviews?)\b", re.IGNORECASE)
FILTER_GROUP_WORDS = {
    "filter", "filters", "filtered", "filtering", "facet", "facets", "refine", "refinement",
    "narrow", "shop by", "applied filters", "active filters",
}
APPLY_WORDS = {"apply", "apply filters", "filter", "go", "search", "update"}
REMOVE_WORDS = {"remove", "clear", "delete", "reset", "x", "×"}
DATA_ACTION_WORDS = {
    "add to cart", "add to wish list", "add to compare", "compare", "wishlist", "buy now",
    "edit", "delete", "view", "next", "previous", "page",
}
TERM_COLUMNS = {"term", "label", "field", "filter", "name"}
VALUE_COLUMNS = {"value", "description", "selection"}


@dataclass(frozen=True)
class FilterControl:
    """One visible control that can express a filter value, with the grouping semantics extraction saw."""

    element: Element
    mechanism: str
    label: str
    value_label: str
    field_label: str
    ref: str
    href: str = ""
    checked: bool | str | None = None
    selected: bool | None = None
    source: str = "element"

    @property
    def node_id(self) -> str:
        return self.element.node_id


def display_facet_value(text: str) -> str:
    """Visible value text without trailing result counts, preserving range and currency punctuation."""
    value = " ".join(str(text or "").split())
    value = PAREN_COUNT_TEXT_RE.sub("", value)
    value = COUNT_TEXT_RE.sub("", value)
    return value.strip()


def _cells_by_column(row: Row) -> dict[str, str]:
    return {str(cell.column).casefold(): str(cell.text or "") for cell in row.cells}


def _row_filter_field(row: Row) -> str:
    cells = _cells_by_column(row)
    term = next((cells[key] for key in TERM_COLUMNS if cells.get(key)), "")
    value = next((cells[key] for key in VALUE_COLUMNS if cells.get(key)), "")
    return term if term and value else ""


def _filterish_label(text: str) -> bool:
    folded = canonical_label(text)
    return any(word in folded for word in FILTER_GROUP_WORDS)


def _remove_control(element: Element) -> bool:
    label = canonical_label(element.text)
    href = str(element.href or "").casefold()
    first_word = label.split()[0] if label.split() else ""
    return (
        label in REMOVE_WORDS
        or first_word in {"remove", "clear", "delete", "reset"}
        or any(word in href for word in ("remove-filter", "clear-filter", "delete-filter", "reset-filter"))
    )


def _mechanism(element: Element) -> str:
    if element.role in {"option", "menuitemradio", "menuitemcheckbox", "tab"}:
        return "facet_control"
    if element.role in {"checkbox", "radio", "switch"} or element.checked is not None:
        return "checkbox"
    if element.role == "combobox" or element.tag.casefold() == "select":
        return "select"
    if element.role in {"textbox", "searchbox"}:
        return "text_input"
    if element.role in {"link", "button", "option", "menuitem", "tab"}:
        return "facet_control"
    return ""


def _actionable_filter_element(element: Element) -> bool:
    if not element.node_id or not element.enabled or not element.in_viewport or not element.text:
        return False
    if _remove_control(element):
        return False
    return canonical_label(element.text) not in DATA_ACTION_WORDS | APPLY_WORDS


def discover_filter_controls(page: Page, state: SurfaceState) -> list[FilterControl]:
    """Discover facet values and form controls, including links serialized inside facet rows.

    Facet controls are often extracted as row actions rather than top-level navigation edges. Row
    term/value structure (`Category` / link-bearing description) supplies the missing field label;
    free-standing controls use the label/context extraction already present in the snapshot.
    """
    controls: list[FilterControl] = []
    row_action_ids: set[int] = set()
    by_id = {element.id: element for element in page.elements}
    for collection in page.collections:
        if navigation_collection(collection):
            continue
        collection_field = collection.label if _filterish_label(collection.label) else ""
        for row in collection.rows:
            field = _row_filter_field(row) or collection_field
            if not field:
                continue
            for element_id in row.actions:
                row_action_ids.add(element_id)
                element = by_id.get(element_id)
                if element is None or not _actionable_filter_element(element):
                    continue
                mechanism = _mechanism(element)
                if not mechanism:
                    continue
                controls.append(FilterControl(
                    element=element,
                    mechanism=mechanism,
                    label=element.text,
                    value_label=display_facet_value(element.text),
                    field_label=field,
                    ref=ref_for_element(state, element),
                    href=element.href,
                    checked=element.checked,
                    selected=element.selected,
                    source="facet_row",
                ))
    for element in page.elements:
        if element.id in row_action_ids or not _actionable_filter_element(element):
            continue
        mechanism = _mechanism(element)
        if not mechanism:
            continue
        if mechanism == "facet_control" and not (element.href or element.selected is not None or element.checked is not None or element.context):
            continue
        controls.append(FilterControl(
            element=element,
            mechanism=mechanism,
            label=element.text,
            value_label=display_facet_value(element.text),
            field_label=element.context,
            ref=ref_for_element(state, element),
            href=element.href,
            checked=element.checked,
            selected=element.selected,
        ))
    return controls


def _text_match(wanted: str, actual: str) -> int:
    wanted_c = canonical_label(wanted)
    actual_c = canonical_label(actual)
    if not wanted_c or not actual_c:
        return 0
    if wanted_c == actual_c:
        return 4
    if wanted_c in actual_c.split() or f" {wanted_c} " in f" {actual_c} ":
        return 3
    if wanted_c in actual_c:
        return 2
    return 0


def _value_match(wanted: str, actual: str) -> int:
    """Exact value equality after visible-count and punctuation normalization.

    Equality filters must not treat a different longer facet (`Dark Red`) as the requested value
    (`Red`); otherwise an unavailable value is silently applied as the wrong result set.
    """
    wanted_c = canonical_label(wanted)
    actual_c = canonical_label(display_facet_value(actual))
    return 4 if wanted_c and wanted_c == actual_c else 0


def _bare_countless_value(text: str) -> str:
    """Remove one trailing bare facet-count token without treating it as part of the value."""
    return re.sub(r"\s+\d[\d,]*$", "", display_facet_value(text)).strip()


def control_match_score(control: FilterControl, field: str, value: Any = None) -> int:
    field_score = _text_match(field, control.field_label)
    combined = f"{control.field_label} {control.label}"
    field_c = canonical_label(field)
    label_c = canonical_label(control.label)
    # A product title containing a category word is not evidence that the link is that
    # category's filter. Use the label as field evidence only when the label itself is
    # field-prefixed (`Price 0-20`) or the surrounding control group is explicitly filter-like.
    if (field_c and label_c.startswith(field_c)) or _filterish_label(control.field_label):
        field_score = max(field_score, _text_match(field, combined) - 1)
    if control.mechanism in {"select", "text_input"}:
        return field_score * 10 if field_score >= 2 else 0
    value_score = _value_match(str(value), control.value_label)
    actual_c = canonical_label(display_facet_value(control.value_label))
    if not value_score and field_c and actual_c.startswith(f"{field_c} "):
        value_score = _value_match(str(value), actual_c[len(field_c) + 1:])
    if not value_score and not any(ch.isdigit() for ch in canonical_label(str(value))):
        countless = _bare_countless_value(control.value_label)
        value_score = 3 if _value_match(str(value), countless) else 0
        if not value_score and field_c:
            countless_c = canonical_label(countless)
            if countless_c.startswith(f"{field_c} "):
                value_score = 3 if _value_match(str(value), countless_c[len(field_c) + 1:]) else 0
    if not value_score or not field_score:
        return 0
    return field_score * 10 + value_score + (2 if control.source == "facet_row" else 0)


def matching_filter_controls(
    controls: list[FilterControl],
    filter_request: FilterRequest,
) -> list[FilterControl]:
    scored = [
        (control_match_score(control, filter_request.field, filter_request.value), control)
        for control in controls
        if control.mechanism not in {"select", "text_input"}
    ]
    matches = [(score, control) for score, control in scored if score]
    matches.sort(key=lambda item: (-item[0], item[1].label, item[1].ref))
    return [control for _score, control in matches]


def field_controls(controls: list[FilterControl], field: str) -> list[FilterControl]:
    return [control for control in controls if _text_match(field, control.field_label) >= 2]


def available_control_values(controls: list[FilterControl], field: str, limit: int = 8) -> list[str]:
    values: list[str] = []
    for control in field_controls(controls, field):
        if control.mechanism in {"select", "text_input"}:
            continue
        value = display_facet_value(control.value_label)
        if value and value not in values:
            values.append(value)
        if len(values) >= limit:
            break
    return values


def control_is_active(control: FilterControl, resolution: dict[str, Any] | None = None) -> bool:
    resolution = resolution or {}
    if control.mechanism == "checkbox":
        checked = resolution.get("checked", control.checked)
        return checked is True
    if resolution.get("selected", control.selected) is True:
        return True
    if control.mechanism == "facet_control" and resolution.get("checked", control.checked) is True:
        return True
    return bool(control.element.current)


def control_action(control: FilterControl, capabilities: dict[str, bool]) -> dict[str, Any] | None:
    if control.mechanism == "checkbox" and capabilities.get("set_checked"):
        return {"op": "set_checked", "ref": control.ref, "checked": True}
    selectable_role = control.element.role in {"option", "tab", "treeitem", "menuitem", "menuitemcheckbox", "menuitemradio"}
    if control.mechanism == "facet_control" and (control.selected is not None or control.checked is not None or selectable_role) and capabilities.get("select"):
        return {"op": "select", "ref": control.ref}
    if capabilities.get("click"):
        return {"op": "click", "ref": control.ref}
    return None


def find_apply_control(page: Page, state: SurfaceState, field: str) -> FilterControl | None:
    candidates: list[tuple[int, FilterControl]] = []
    for element in page.elements:
        if not element.node_id or not element.enabled or not element.in_viewport or element.role != "button":
            continue
        label = canonical_label(element.text)
        if label not in APPLY_WORDS:
            continue
        score = 2 if label == "apply" else 1
        if _text_match(field, element.context):
            score += 2
        elif element.context and not _filterish_label(element.context):
            score -= 1
        candidates.append((score, FilterControl(
            element=element,
            mechanism="apply",
            label=element.text,
            value_label=element.text,
            field_label=element.context,
            ref=ref_for_element(state, element),
        )))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (-item[0], item[1].label, item[1].ref))
    best = candidates[0][0]
    winners = [control for score, control in candidates if score == best]
    return winners[0] if len(winners) == 1 or best >= 4 else None


def active_filter_match(page: Page, filter_request: FilterRequest) -> str:
    """The first observed active-filter label matching both the requested field and value."""
    field = canonical_label(filter_request.field)
    value = canonical_label(str(filter_request.value))
    entries, _sorts = active_view_state(page)
    for entry in entries:
        folded = canonical_label(entry)
        if not field or field not in folded:
            continue
        if filter_request.operator in {"eq", "=", "=="}:
            if value and value in folded:
                return entry
        elif field in folded:
            numbers = [float(item.replace(",", "")) for item in re.findall(r"(?<![\w.])\d[\d,]*(?:\.\d+)?(?![\w.])", entry)]
            try:
                wanted_values = filter_request.value if isinstance(filter_request.value, (list, tuple)) else [filter_request.value]
                wanted = [float(str(item).replace(",", "")) for item in wanted_values]
            except (TypeError, ValueError):
                wanted = []
            if wanted and any(abs(number - wanted[0]) < 1.0 or abs(number - wanted[-1]) < 1.0 for number in numbers):
                return entry
    return ""


def _row_looks_like_facet_link(row: Row) -> bool:
    """Whether a serialized row is a range/count facet rather than a data record.

    Some catalog markup makes price facet anchors look like product cards because the anchor text
    starts with currency. The decisive generic cue is not the currency text; it is a row/link key
    carrying a range-valued query parameter, or row text carrying both a range and a result count.
    """
    key = str(row.key or "").casefold()
    query = key.partition("?")[2]
    range_parameter = bool(re.search(r"[?&;][^=&]+=[^&=]*\d(?:\.\d+)?-\d", key))
    row_text = " ".join(str(cell.text or "") for cell in row.cells)
    range_and_count = bool(re.search(r"\d(?:\.\d+)?\s*-\s*\d", row_text) and ITEM_OR_COUNT_RE.search(row_text))
    labeled_range = bool(re.search(r"(?:price|range|cost)=", query)) and bool(re.search(r"\d(?:\.\d+)?-\d", query))
    return range_parameter or range_and_count or labeled_range


def filterish_collection(collection: Any) -> bool:
    if navigation_collection(collection):
        return True
    if _filterish_label(collection.label):
        return True
    rows = list(collection.rows[:4])
    if any(_row_filter_field(row) for row in rows):
        return True
    facet_rows = sum(_row_looks_like_facet_link(row) for row in rows)
    return bool(rows and facet_rows and facet_rows >= min(2, len(rows)))


def _data_collections(page: Page) -> list[Any]:
    collections = [collection for collection in page.collections if not filterish_collection(collection)]
    return collections or list(page.collections)


def _collection_signatures(page: Page) -> list[dict[str, Any]]:
    signatures = []
    for collection in _data_collections(page):
        coverage = collection.coverage or {}
        signatures.append({
            "id": collection.id,
            "label": collection.label,
            "rows": len(collection.rows),
            "total": coverage.get("total"),
            "state": coverage.get("state", "loaded"),
            "keys": [
                f"{row.key}|" + "|".join(str(cell.text or "") for cell in row.cells[:4])
                for row in collection.rows[:5]
            ],
        })
    return signatures


def _cell_values(row: Row, columns: set[str]) -> list[Any]:
    return [cell for cell in row.cells if cell.column in columns]


def _equality_range_text(text: str) -> tuple[float, float] | None:
    match = re.fullmatch(r"\s*(\d[\d,]*(?:\.\d+)?)\s*-\s*(\d[\d,]*(?:\.\d+)?)\s*", str(text or ""))
    if not match:
        return None
    return float(match.group(1).replace(",", "")), float(match.group(2).replace(",", ""))


def _consistent_equal_text(cell: Any, wanted: str) -> bool:
    wanted_c = canonical_label(wanted)
    if wanted_c and (canonical_label(cell.text) == wanted_c or wanted_c in canonical_label(cell.text)):
        return True
    # Some sites expose a numeric bucket as an equality facet (`price=0-20`) rather than
    # through a typed range operator. Verify the cell against that visible bucket semantics.
    bounds = _equality_range_text(wanted)
    if bounds is not None:
        values = _numeric_values(cell)
        return bool(values and bounds[0] <= values[0] <= bounds[1])
    return False


def _numeric_values(cell: Any) -> list[float]:
    if isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool):
        return [float(cell.value)]
    return [float(item.replace(",", "")) for item in re.findall(r"(?<![\w.])\d[\d,]*(?:\.\d+)?(?![\w.])", str(cell.text or ""))]


def _consistent_range_cell(cell: Any, operator: str, value: Any) -> bool:
    values = _numeric_values(cell)
    if not values:
        return False
    requested = value if isinstance(value, (list, tuple)) else [value]
    try:
        bounds = [float(str(item).replace(",", "")) for item in requested]
    except (TypeError, ValueError):
        return False
    number = values[0]
    if operator == "between" and len(bounds) >= 2:
        return min(bounds[:2]) <= number <= max(bounds[:2])
    if not bounds:
        return False
    bound = bounds[0]
    if operator == "lt":
        return number < bound
    if operator == "le":
        return number <= bound
    if operator == "gt":
        return number > bound
    if operator == "ge":
        return number >= bound
    return False


def row_consistency(page: Page, filter_request: FilterRequest) -> dict[str, Any]:
    """Whether visible rows in the best field-bearing collection are consistent with the request."""
    field = canonical_label(filter_request.field)
    best: dict[str, Any] | None = None
    for collection in _data_collections(page):
        labels = {str(spec.get("id", "")): canonical_label(str(spec.get("label", spec.get("id", "")))) for spec in collection.columns}
        columns = {
            column for column, label in labels.items()
            if canonical_label(column) == field or label == field or field in label
        }
        if not columns:
            continue
        checked = 0
        consistent = 0
        for row in collection.rows:
            for cell in _cell_values(row, columns):
                checked += 1
                if filter_request.operator in {"eq", "=", "==", "contains"}:
                    consistent += int(_consistent_equal_text(cell, str(filter_request.value)))
                else:
                    consistent += int(_consistent_range_cell(cell, filter_request.operator, filter_request.value))
        evidence = {"collection": collection.label or collection.id, "rows_checked": checked, "rows_consistent": consistent}
        if best is None or checked > best["rows_checked"]:
            best = evidence
    if best is None:
        return {"consistent": False, "rows_checked": 0, "reason": "no visible collection column matched the filter field"}
    best["consistent"] = bool(best["rows_checked"] and best["rows_consistent"] == best["rows_checked"])
    if not best["consistent"]:
        best["reason"] = "visible rows are not consistently inside the requested filter"
    return best


def collection_result_effect(evidence: dict[str, Any]) -> bool:
    """Whether collection evidence supports the requested result set without contradicting it.

    A row/total change is evidence only when visible field cells do not contradict the filter.
    When the field column is visible, consistency of those cells is stronger evidence than motion
    alone; this prevents a checked control whose handler rendered the wrong rows from looking applied.
    """
    rows_checked = evidence.get("rows_checked")
    rows_consistent = evidence.get("rows_consistent")
    contradicted = bool(
        isinstance(rows_checked, int) and rows_checked > 0
        and isinstance(rows_consistent, int) and rows_consistent != rows_checked
    )
    return bool(evidence.get("consistent") or (evidence.get("changed") and not contradicted))


def active_filter_result_effect(active_entry: str, evidence: dict[str, Any]) -> bool:
    """Whether the page's own active-filter label is uncontradicted result-set evidence.

    Many collections do not repeat faceted fields such as category in every row. Requiring row
    evidence there would make a confirmed active filter permanently ambiguous. The active label is
    sufficient when present, but visible contradictory rows still veto confirmation.
    """
    return bool(active_entry and not evidence.get("contradicted"))


def collection_filter_evidence(before: Page, after: Page, filter_request: FilterRequest) -> dict[str, Any]:
    before_signatures = _collection_signatures(before)
    after_signatures = _collection_signatures(after)
    comparable = []
    for after_item in after_signatures:
        before_item = next(
            (item for item in before_signatures if item["id"] == after_item["id"] or item["label"] == after_item["label"]),
            before_signatures[0] if len(before_signatures) == 1 and len(after_signatures) == 1 else None,
        )
        if before_item is None:
            continue
        comparable.append((before_item, after_item))
    changed = any(
        left["rows"] != right["rows"] or left["total"] != right["total"] or left["keys"] != right["keys"] or left["state"] != right["state"]
        for left, right in comparable
    )
    totals = [
        {
            "label": right["label"],
            "before_rows": left["rows"],
            "after_rows": right["rows"],
            "before_total": left["total"],
            "after_total": right["total"],
        }
        for left, right in comparable[:3]
    ]
    consistency = row_consistency(after, filter_request)
    evidence = {
        "changed": bool(changed),
        "consistent": bool(consistency.pop("consistent")),
        **consistency,
        "totals": totals,
    }
    evidence["contradicted"] = bool(
        evidence.get("rows_checked") and evidence.get("rows_consistent") != evidence.get("rows_checked")
    )
    return evidence

