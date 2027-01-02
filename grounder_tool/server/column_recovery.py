"""No-dead-end recovery for structured row-query column misspellings."""

from __future__ import annotations

import difflib
from copy import deepcopy
from typing import Any

from grounder.records import Collection, Page
from grounder_tool.query import QueryError, validate_query_plan
from grounder_tool.query.schema import column_matches, column_specs
from grounder_tool.server.control_ops import control_descriptor
from grounder_tool.server.errors import ServerError
from grounder_tool.server.refs import SurfaceState, ref_for_element
from grounder_tool.server.semantic import canonical_label, semantic_collection_names


def nearest_columns(name: str, specs: list[dict[str, str]], limit: int = 4) -> list[dict[str, Any]]:
    wanted = canonical_label(name)
    ranked = []
    for spec in specs:
        choices = [canonical_label(spec["id"]), canonical_label(spec["label"])]
        score = max(difflib.SequenceMatcher(None, wanted, choice).ratio() for choice in choices if choice) if wanted else 0.0
        wanted_tokens = set(wanted.split())
        target_tokens = set(choices[0].split()) | set(choices[1].split())
        if wanted_tokens & target_tokens:
            score = max(score, 0.55 + 0.35 * len(wanted_tokens & target_tokens) / len(wanted_tokens | target_tokens))
        ranked.append({"id": spec["id"], "label": spec["label"], "score": round(score, 3)})
    return sorted(ranked, key=lambda item: (-item["score"], item["id"]))[:limit]


def _collection_handle(page: Page, collection: Collection, state: SurfaceState | None) -> str:
    return next((handle for handle, cid in (state.handles.items() if state else []) if cid == collection.id), collection.id)


def _read_rows_call(collection: str, plan: dict[str, Any]) -> dict[str, Any]:
    arguments = {"collection": collection}
    for key in ("columns", "where", "group_by", "measures", "sort", "limit", "scope"):
        value = plan.get(key)
        if value not in (None, "", []):
            arguments[key] = value
    return {"tool": "read_rows", "arguments": arguments}


def matching_collections(page: Page, state: SurfaceState | None, current: Collection, name: str, plan: dict[str, Any]) -> list[dict[str, Any]]:
    names = semantic_collection_names(page)
    matches = []
    for collection in page.collections:
        if collection.id == current.id:
            continue
        found, _match_class = column_matches(name, column_specs(collection), allow_partial=True)
        unique = list({spec["id"]: spec for spec in found}.values())
        if len(unique) != 1:
            continue
        retained = _validated_plan(collection, plan)
        if retained is None:
            continue
        handle = _collection_handle(page, collection, state)
        matches.append({
            "collection": handle,
            "title": names.get(collection.id, collection.label),
            "column": unique[0],
            "read_rows_call": _read_rows_call(handle, retained),
        })
    return matches[:3]


def _validated_plan(collection: Collection, plan: dict[str, Any]) -> dict[str, Any] | None:
    # Resolve using the same rules as read_rows, without entering error recovery recursively.
    from grounder_tool.server.inputs import _normalize_column_references

    retained = deepcopy(plan)
    for key in ("columns", "where", "group_by", "measures", "sort"):
        retained.setdefault(key, [])
    _normalize_column_references(retained, collection, [])
    if retained.pop("_unknown_columns", []):
        return None
    try:
        validate_query_plan(collection, **{
            key: retained.get(key) for key in ("columns", "where", "group_by", "measures", "sort", "limit")
        })
    except QueryError:
        return None
    return retained


def _facet_control_payloads(page: Page, state: SurfaceState | None, wanted: str) -> list[dict[str, Any]]:
    controls = []
    for element in page.elements:
        context = canonical_label(f"{element.text} {element.context} {element.group}")
        if wanted not in context or not element.node_id:
            continue
        if element.role not in {"link", "button", "checkbox", "radio", "option", "combobox"}:
            continue
        ref = ref_for_element(state, element) if state is not None else ""
        if not ref:
            continue
        payload = control_descriptor(element, ref)
        payload["act_call"] = {"tool": "act", "arguments": {"action": {"op": "click", "ref": ref}}}
        controls.append(payload)
        if len(controls) >= 4:
            break
    return controls


def visible_facet(page: Page, state: SurfaceState | None, name: str, operator: str | None, value: Any) -> dict[str, Any] | None:
    wanted = canonical_label(name)
    if not wanted:
        return None
    controls = _facet_control_payloads(page, state, wanted)
    label_present = any(
        canonical_label(element.text) == wanted or wanted in canonical_label(f"{element.context} {element.group}")
        for element in page.elements
    )
    if not controls and not label_present:
        return None
    out: dict[str, Any] = {"present": True, "field": name, "controls": controls}
    if value is not None:
        out["open_view_call"] = {
            "tool": "open",
            "arguments": {
                "destination": page.title,
                "view": {"filters": [{"field": name, "operator": operator or "eq", "value": value}]},
            },
        }
    return out


def _column_target(item: Any, wanted: str) -> bool:
    if isinstance(item, str):
        return canonical_label(item) == wanted
    if isinstance(item, dict):
        return any(canonical_label(str(item.get(key) or "")) == wanted for key in ("column", "field", "key"))
    if isinstance(item, (list, tuple)) and item:
        return canonical_label(str(item[0])) == wanted
    return False


def _plan_without_column(plan: dict[str, Any], name: str) -> dict[str, Any]:
    wanted = canonical_label(name)
    out = dict(plan)
    for key in ("columns", "group_by"):
        out[key] = [item for item in (plan.get(key) or []) if not _column_target(item, wanted)]
    for key in ("where", "measures", "sort"):
        out[key] = [item for item in (plan.get(key) or []) if not _column_target(item, wanted)]
    return out


def fallback_read_rows_call(collection: str, plan: dict[str, Any], name: str) -> dict[str, Any]:
    fallback = _plan_without_column(plan, name)
    return _read_rows_call(collection, fallback)


def _discovery_plan(plan: dict[str, Any], names: list[str]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    fallback = deepcopy(plan)
    for name in names:
        fallback = _plan_without_column(fallback, name)
    # Sorts over omitted measures are also unavailable, even when they use an alias.
    removed_measures = [item for item in plan.get("measures", []) if item not in fallback.get("measures", [])]
    aliases = {
        str(item.get("as") or f"{item.get('measure') or item.get('op')}({item.get('column')})")
        for item in removed_measures if isinstance(item, dict)
    }
    for alias in aliases:
        fallback["sort"] = [item for item in fallback.get("sort", []) if not _column_target(item, canonical_label(alias))]
    omitted = [
        {"field": f"{key}[{index}]", "value": deepcopy(item)}
        for key in ("columns", "where", "group_by", "measures", "sort")
        for index, item in enumerate(plan.get(key) or [])
        if item not in fallback.get(key, [])
    ]
    return fallback, omitted


def unknown_column_error(
    page: Page,
    state: SurfaceState | None,
    collection: Collection,
    *,
    name: str,
    plan: dict[str, Any],
    operator: str | None = None,
    value: Any = None,
    unknown_columns: list[dict[str, Any]] | None = None,
) -> ServerError:
    specs = column_specs(collection)
    unknown = unknown_columns or [{"name": name, "operator": operator, "value": value}]
    names = list(dict.fromkeys(item["name"] for item in unknown))
    nearest = nearest_columns(name, specs)
    other = matching_collections(page, state, collection, name, plan)
    # A single page filter cannot represent a range or a conjunction. Keep the
    # controls discoverable without suggesting an open that drops predicates.
    facet = visible_facet(page, state, name, operator, value if len(plan.get("where") or []) <= 1 else None)
    fallback, omitted = _discovery_plan(plan, names)
    retained = _validated_plan(collection, fallback)
    recovery: dict[str, Any] = {
        "available_columns": specs,
        "nearest_columns": nearest,
        "unknown_columns": names,
        "visible_filter": facet or {"present": False, "field": name},
        "action": "Choose available columns or apply the visible filters.",
    }
    if retained is not None:
        call = _read_rows_call(_collection_handle(page, collection, state), retained)
        recovery.update({
            "fallback_call": call,
            "corrected_call": call,
            "corrected_call_kind": "relaxed_discovery",
            "omitted_constraints": omitted,
            "action": "The suggested read omits constraints. Use it for discovery only.",
        })
    if other:
        recovery["matching_collections"] = other
        recovery["corrected_call"] = other[0]["read_rows_call"]
        recovery["corrected_call_kind"] = "matching_collection"
        recovery["action"] = "Check the suggested collection before retrying."
        if retained is not None:
            recovery["action"] += " Only fallback_call omits constraints."
    detail = f"unknown column {name!r}; nearest columns: {', '.join(item['id'] for item in nearest[:3])}"
    if facet:
        detail += f"; a visible {name!r} filter is present on the page"
    else:
        detail += f"; no visible {name!r} filter is present on the page"
    return ServerError("unknown_column", detail, recovery)
