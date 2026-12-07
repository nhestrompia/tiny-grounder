"""Snapshot-first observation data shared by web, macOS AX and Windows UIA."""

from __future__ import annotations

import json
from typing import Any

from grounder.records import Collection, Page
from grounder_tool.server.control_ops import control_descriptor
from grounder_tool.server.errors import ServerError
from grounder_tool.server.refs import SurfaceState, ref_for_element
from grounder_tool.server.semantic import (
    active_view_state,
    canonical_label,
    collection_ready,
    edge_public,
    infer_breadcrumb,
    navigation_edges,
    semantic_collection_names,
)
from grounder_tool.server.serialization import jsonable
from grounder_tool.views import est_tokens

DEFAULT_SNAPSHOT_BUDGET = 500
SNAPSHOT_ENVELOPE_OVERHEAD_TOKENS = 34
MAX_SNAPSHOT_NAVIGATION = 30
MAX_SNAPSHOT_CONTROLS = 12


def _field_specs(collection: Collection) -> list[dict[str, str]]:
    specs: dict[str, dict[str, str]] = {}
    for spec in collection.columns:
        ident = str(spec.get("id") or "")
        if ident and ident not in specs:
            specs[ident] = {"id": ident, "label": str(spec.get("label") or ident)}
    for row in collection.rows:
        for cell in row.cells:
            if cell.column not in specs:
                specs[cell.column] = {"id": cell.column, "label": cell.column}
    return list(specs.values())


def _sample_text(text: str, limit: int = 180) -> tuple[str, bool]:
    return (text, False) if len(text) <= limit else (text[:limit] + "…", True)


def _sample_row(state: SurfaceState, page: Page, collection: Collection, fields: list[dict[str, str]]) -> dict[str, Any] | None:
    if not collection.rows:
        return None
    row = collection.rows[0]
    labels = {spec["id"]: spec["label"] for spec in fields}
    by_id = {element.id: element for element in page.elements}
    actions = []
    for element_id in row.actions:
        element = by_id.get(element_id)
        ref = ref_for_element(state, element)
        if ref:
            actions.append({"ref": ref, "role": element.role, "label": element.text})
    cells: dict[str, Any] = {}
    abbreviated = False
    for cell in row.cells:
        label = labels.get(cell.column, cell.column)
        raw = cell.value if cell.value is not None else cell.text
        element = by_id.get(cell.ref) if cell.ref is not None else None
        ref = ref_for_element(state, element)
        if isinstance(raw, str):
            raw, clipped = _sample_text(raw)
            abbreviated = abbreviated or clipped
        cells[label] = raw
        if ref:
            text, clipped = _sample_text(cell.text)
            abbreviated = abbreviated or clipped
            cells[label] = {"text": text, "ref": ref}
    out = {"key": row.key, "cells": cells, "actions": actions[:4]}
    if abbreviated:
        out["abbreviated"] = True
        out["note"] = "sample text is abbreviated; use read_rows for the lossless row"
    return out


def collection_snapshot(state: SurfaceState, page: Page, collection: Collection, semantic_name: str) -> dict[str, Any]:
    coverage = dict(collection.coverage or {})
    fields = _field_specs(collection)
    sample = _sample_row(state, page, collection, fields)
    executable_fields = [spec["label"] for spec in fields[:2] if spec.get("label")]
    example = {
        "tool": "read_rows",
        "arguments": {
            "collection": semantic_name,
            **({"columns": executable_fields} if executable_fields else {}),
        },
    }
    total = coverage.get("total")
    if (isinstance(total, int) and total > len(collection.rows)) or coverage.get("complete") is False:
        example["arguments"]["scope"] = "traverse"
    handle = next((handle for handle, cid in state.handles.items() if cid == collection.id), collection.id)
    return {
        "name": semantic_name,
        "handle": handle,
        "id": collection.id,
        "kind": collection.kind,
        "label": collection.label,
        "state": coverage.get("state", "loading" if any(v in {"…", "loading"} for v in coverage.values()) else "loaded"),
        "ready": collection_ready(collection),
        "visible": len(collection.rows),
        "total": coverage.get("total", len(collection.rows)),
        "coverage": coverage,
        "fields": fields,
        "sample_row": sample,
        "read_rows_example": example,
        "sort": collection.sort or None,
        "filter": collection.filter or None,
    }



CONTROL_ROLES = {"textbox", "searchbox", "combobox", "button", "checkbox", "radio", "switch", "slider", "spinbutton"}


def _slim_controls(state: SurfaceState, page: Page, limit: int = 4) -> list[dict[str, Any]]:
    priority = {
        "textbox": 0, "searchbox": 0, "combobox": 0, "spinbutton": 0,
        "checkbox": 1, "radio": 1, "switch": 1,
    }
    candidates = []
    for index, element in enumerate(page.elements):
        if element.role not in CONTROL_ROLES or element.enabled is False:
            continue
        ref = ref_for_element(state, element)
        if not ref:
            continue
        item = {"label": element.text, "ref": ref, "role": element.role}
        candidates.append((priority.get(element.role, 2), index, item))
    return [item for _priority, _index, item in sorted(candidates)[:limit]]


def compact_post_state(state: SurfaceState, page: Page, before: Page | None = None, *, max_collections: int = 3) -> dict[str, Any]:
    """Bounded post-action/open state designed to remove most follow-up snapshots."""
    edges = navigation_edges(page, state)
    names = semantic_collection_names(page)
    handles = {collection_id: handle for handle, collection_id in state.handles.items()}
    before_keys = set()
    if before is not None:
        before_names = semantic_collection_names(before)
        before_keys = {
            (collection.id, canonical_label(before_names.get(collection.id, collection.label)))
            for collection in before.collections
        }
    collections = []
    newly_visible = []
    for collection in page.collections[: max_collections * 2]:
        coverage = collection.coverage or {}
        item = {
            "handle": handles.get(collection.id, collection.id),
            "id": collection.id,
            "title": names.get(collection.id, collection.label),
            "kind": collection.kind,
            "state": coverage.get("state", "loaded"),
            "rows_visible": len(collection.rows),
            "total": coverage.get("total"),
            "complete": bool(coverage.get("complete", True)),
        }
        if len(collections) < max_collections:
            collections.append(item)
        key = (collection.id, canonical_label(names.get(collection.id, collection.label)))
        if before is not None and key not in before_keys and len(newly_visible) < max_collections:
            newly_visible.append(item)
    active_filters, active_sort = active_view_state(page)
    return {
        "title": page.title,
        "url": page.url,
        "breadcrumb": infer_breadcrumb(page, edges),
        "selected": [edge.label for edge in edges if edge.selected is True][:4],
        "navigation": [{"label": edge.label, "ref": edge.ref, "kind": edge.kind} for edge in edges[:6] if edge.ref],
        "controls": _slim_controls(state, page),
        "active_filters": active_filters[:5],
        "active_sort": active_sort[:5],
        "collections": collections,
        "newly_visible_collections": newly_visible,
    }

def _text_matches(state: SurfaceState, page: Page, text: str, limit: int = 5) -> list[dict[str, Any]]:
    wanted = canonical_label(text)
    if not wanted:
        return []
    matches = []
    for element in page.elements:
        haystack = canonical_label(f"{element.text} {element.context}")
        if wanted in haystack:
            matches.append({
                "ref": ref_for_element(state, element),
                "role": element.role,
                "label": element.text,
                "parent": element.context,
                "score": 1.0 if canonical_label(element.text) == wanted else 0.7,
            })
        if len(matches) >= limit:
            break
    if len(matches) < limit:
        for collection in page.collections:
            names = semantic_collection_names(page)
            for row in collection.rows:
                row_text = " ".join(cell.text for cell in row.cells)
                if wanted in canonical_label(row_text):
                    matches.append({
                        "row_key": row.key,
                        "collection": names[collection.id],
                        "text": row_text[:240],
                        "score": 0.6,
                    })
                if len(matches) >= limit:
                    break
            if len(matches) >= limit:
                break
    return matches


def _other_controls(state: SurfaceState, page: Page, edges: list[Any], limit: int, capabilities: dict[str, bool] | None = None) -> list[dict[str, Any]]:
    edge_nodes = {edge.node_id for edge in edges}
    controls = []
    for element in page.elements:
        if element.node_id in edge_nodes or not element.node_id:
            continue
        if element.role in {"static", "image", "row", "cell"}:
            continue
        controls.append({
            **control_descriptor(element, ref_for_element(state, element), capabilities=capabilities),
            "enabled": element.enabled,
        })
        if len(controls) >= limit:
            break
    return controls


def snapshot_data(state: SurfaceState, page: Page, *, text: str | None = None, root: str | None = None, budget: int = DEFAULT_SNAPSHOT_BUDGET, view_service: Any = None, capabilities: dict[str, bool] | None = None) -> dict[str, Any]:
    """Build ordered observation data and fit the complete payload, including metadata, into budget."""
    if isinstance(budget, bool) or not isinstance(budget, int) or budget <= 0:
        raise ServerError("invalid_argument", "budget must be a positive integer")
    if budget < 80:
        raise ServerError("invalid_argument", "budget must be at least 80 tokens for surface metadata and navigation")
    # Handles are allocated before scoping so root handles and sample refs remain stable within this revision.
    if view_service is not None:
        view_service.remember_handles(state, page, "")
    scoped = view_service.scoped_page(state, page, root) if root and view_service is not None else page
    edges = navigation_edges(scoped, state)
    names = semantic_collection_names(scoped)
    active_filters, active_sort = active_view_state(scoped)
    collections = [collection_snapshot(state, scoped, collection, names[collection.id]) for collection in scoped.collections]
    data: dict[str, Any] = {
        "surface": {
            "id": state.id,
            "adapter": state.adapter,
            "kind": state.kind,
            "title": page.title,
            "url": page.url,
        },
        "breadcrumb": infer_breadcrumb(scoped, edges),
        "navigation": [edge_public(edge) for edge in edges[:MAX_SNAPSHOT_NAVIGATION]],
        "active_filters": active_filters,
        "active_sort": active_sort,
        "collections": collections,
        "other_controls": _other_controls(state, scoped, edges, MAX_SNAPSHOT_CONTROLS, capabilities),
    }
    if text:
        data["find"] = {"text": text, "matches": _text_matches(state, scoped, text)}
    if root:
        data["root"] = root
    # Budget the entire structured reply, not only collection rows. Shrinking order is deliberate:
    # broad controls first, then navigation tails, then fields/sample detail; visible navigation is never
    # displaced by product rows because this snapshot contains at most one sample row per collection.
    encoded = json.dumps(jsonable({"surface": state.id, "revision": state.revision, "kind": "snapshot", "data": data}), sort_keys=False)
    tokens = est_tokens(encoded)
    while tokens > budget and len(data["other_controls"]) > 3:
        data["other_controls"] = data["other_controls"][:-2]
        data.setdefault("omitted", {})["other_controls"] = data.setdefault("omitted", {}).get("other_controls", 0) + 2
        tokens = est_tokens(json.dumps(jsonable({"surface": state.id, "revision": state.revision, "kind": "snapshot", "data": data})))
    while tokens > budget and len(data["navigation"]) > 12:
        data["navigation"] = data["navigation"][:-3]
        data.setdefault("omitted", {})["navigation"] = data.setdefault("omitted", {}).get("navigation", 0) + 3
        tokens = est_tokens(json.dumps(jsonable({"surface": state.id, "revision": state.revision, "kind": "snapshot", "data": data})))
    while tokens > budget and any(len(item.get("fields", [])) > 4 for item in data["collections"]):
        for item in data["collections"]:
            if len(item.get("fields", [])) > 4:
                item["fields"] = item["fields"][: max(2, len(item["fields"]) - 3)]
                item["fields_omitted"] = True
        tokens = est_tokens(json.dumps(jsonable({"surface": state.id, "revision": state.revision, "kind": "snapshot", "data": data})))
    if tokens > budget:
        for item in data["collections"]:
            item["sample_row"] = None
        data.setdefault("omitted", {})["sample_rows"] = True
        tokens = est_tokens(json.dumps(jsonable({"surface": state.id, "revision": state.revision, "kind": "snapshot", "data": data})))
    if tokens > budget:
        data["navigation"] = data["navigation"][:8]
        data["other_controls"] = data["other_controls"][:1]
        for index, item in enumerate(data["collections"]):
            item["fields"] = item.get("fields", [])[:2]
            if index:
                item["sample_row"] = None
        data.setdefault("omitted", {})["collection_detail"] = True
        tokens = est_tokens(json.dumps(jsonable({"surface": state.id, "revision": state.revision, "kind": "snapshot", "data": data})))
    while tokens > budget and len(data["navigation"]) > 4:
        data["navigation"] = data["navigation"][:-1]
        data.setdefault("omitted", {})["navigation"] = data.setdefault("omitted", {}).get("navigation", 0) + 1
        tokens = est_tokens(json.dumps(jsonable({"surface": state.id, "revision": state.revision, "kind": "snapshot", "data": data})))
    while tokens > budget and data["other_controls"]:
        data["other_controls"] = data["other_controls"][:-1]
        data.setdefault("omitted", {})["other_controls"] = data.setdefault("omitted", {}).get("other_controls", 0) + 1
        tokens = est_tokens(json.dumps(jsonable({"surface": state.id, "revision": state.revision, "kind": "snapshot", "data": data})))
    while tokens > budget and len(data["collections"]) > 1:
        omitted = data.setdefault("omitted", {}).get("collections", 0)
        keep = max(1, len(data["collections"]) // 2)
        omitted += len(data["collections"]) - keep
        data["collections"] = data["collections"][:keep]
        data["omitted"]["collections"] = omitted
        tokens = est_tokens(json.dumps(jsonable({"surface": state.id, "revision": state.revision, "kind": "snapshot", "data": data})))
    if tokens > budget and data["collections"]:
        data["collections"][0]["sample_row"] = None
        tokens = est_tokens(json.dumps(jsonable({"surface": state.id, "revision": state.revision, "kind": "snapshot", "data": data})))
    # The minimal navigation-first snapshot is still larger than the budget. Never fail a read for that:
    # return the minimum, flagged, so the agent can act instead of retrying with guessed budgets.
    exceeded = tokens > budget
    data["budget"] = {"requested": budget, "estimated_tokens": tokens, "exceeded": exceeded}
    if exceeded:
        data["budget"]["note"] = "minimum navigation-first snapshot exceeds the requested budget; use root= or text= to narrow it"
    return data
