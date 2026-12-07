"""Compact grep-like search across controls, navigation paths and collection rows."""

from __future__ import annotations

from difflib import SequenceMatcher
from typing import Any

from grounder.features import content_tokens, query_tokens
from grounder.records import Element, Page
from grounder_tool.server.destination_match import DiscoveredPath, discover_paths, nearest_path_matches
from grounder_tool.server.records_view import row_score
from grounder_tool.server.refs import SurfaceState, make_ref, ref_for_element
from grounder_tool.server.semantic import canonical_label, navigation_edges, semantic_collection_names


def _text_score(query: str, text: str) -> float:
    wanted = canonical_label(query)
    haystack = canonical_label(text)
    if not wanted or not haystack:
        return 0.0
    if wanted == haystack:
        return 100.0
    if wanted in haystack:
        return 82.0 + min(10.0, len(wanted) / max(1, len(haystack)))
    q_tokens = query_tokens(query)
    overlap = q_tokens & content_tokens(text)
    if overlap:
        return 42.0 + 30.0 * len(overlap) / max(1, len(q_tokens))
    ratio = SequenceMatcher(None, wanted, haystack).ratio()
    return 25.0 * ratio if ratio >= 0.62 else 0.0


def _control_call(element: Element, ref: str) -> dict[str, Any]:
    return {"tool": "act", "arguments": {"action": {"op": "click", "ref": ref}}}


def _control_match(state: SurfaceState, element: Element, score: float) -> dict[str, Any] | None:
    ref = ref_for_element(state, element)
    if not ref:
        return None
    return {
        "type": "control",
        "text": element.text,
        "role": element.role,
        "parent": element.context,
        "ref": ref,
        "score": round(score, 2),
        "call": _control_call(element, ref),
    }


def _navigation_matches(state: SurfaceState, page: Page, text: str, limit: int) -> list[dict[str, Any]]:
    entries = discover_paths(navigation_edges(page, state))
    scored = []
    for entry in entries:
        haystack = " > ".join(entry.path)
        leaf_score = _text_score(text, entry.path[-1])
        path_score = _text_score(text, haystack) * 0.9
        score = max(leaf_score, path_score) if ">" in text else leaf_score
        if ">" not in text:
            score = min(score, 89.0)
        if not score and path_score:
            score = min(35.0, path_score * 0.35)
        if score:
            scored.append((score, entry))
    if not scored and entries:
        near = nearest_path_matches((text,), entries, k=limit)
        scored = [
            (min(35.0, item.score * 0.5), DiscoveredPath(item.path, item.edge))
            for item in near
            if item.score >= 40.0 or item.leaf_score >= 0.5
        ]
    scored.sort(key=lambda item: (-item[0], len(item[1].path), item[1].path))
    out = []
    for score, entry in scored[:limit]:
        ref = make_ref(state.id, state.revision, entry.edge.node_id) if entry.edge.node_id else ""
        path = " > ".join(entry.path)
        out.append({
            "type": "navigation",
            "text": entry.path[-1],
            "parent": " > ".join(entry.path[:-1]),
            "path": list(entry.path),
            "ref": ref or None,
            "score": round(score, 2),
            "call": {"tool": "open", "arguments": {"destination": path}},
        })
    return out


def _row_matches(state: SurfaceState, page: Page, text: str, limit: int) -> list[dict[str, Any]]:
    names = semantic_collection_names(page)
    handles = {collection_id: handle for handle, collection_id in state.handles.items()}
    by_id = {element.id: element for element in page.elements}
    scored = []
    for collection in page.collections:
        for row in collection.rows:
            raw_score = row_score(text, collection, row)
            score = min(90.0, raw_score / 10.0) if raw_score > 0 else 0.0
            row_text = " ".join(cell.text for cell in row.cells)
            if canonical_label(text) and canonical_label(text) in canonical_label(row_text):
                score = max(score, 95.0)
            if score <= 0:
                score = max((_text_score(text, cell.text) for cell in row.cells), default=0.0)
            if score > 0:
                scored.append((score, collection, row))
    scored.sort(key=lambda item: (-item[0], item[1].id, item[2].key))
    return [_row_match(state, names, handles, by_id, item, text) for item in scored[:limit]]


def _row_match(state: SurfaceState, names: dict[str, str], handles: dict[str, str], by_id: dict[int, Element], item: tuple[float, Any, Any], text: str) -> dict[str, Any]:
    score, collection, row = item
    first_ref = next((ref_for_element(state, by_id.get(element_id)) for element_id in row.actions if ref_for_element(state, by_id.get(element_id))), "")
    cells = [{"column": cell.column, "text": cell.text[:100]} for cell in row.cells[:4] if canonical_label(text) in canonical_label(cell.text) or len(row.cells) <= 4]
    if not cells:
        cells = [{"column": cell.column, "text": cell.text[:100]} for cell in row.cells[:3]]
    name = names.get(collection.id, collection.label or collection.id)
    handle = handles.get(collection.id, collection.id)
    call = {"tool": "act", "arguments": {"action": {"op": "click", "ref": first_ref}}} if first_ref else {
        "tool": "read_rows", "arguments": {"collection": handle, "scope": "visible", "limit": 5}
    }
    return {
        "type": "row",
        "text": next((cell.text for cell in row.cells if cell.text), row.key),
        "parent": name,
        "collection": handle,
        "row_key": row.key,
        "ref": first_ref or None,
        "cells": cells[:3],
        "score": round(float(score), 2),
        "call": call,
    }


def _control_score(query: str, element: Element) -> float:
    """Score the control's own label first; ancestry is only weak supporting evidence."""
    label_score = _text_score(query, element.text)
    if label_score:
        return label_score
    return min(35.0, _text_score(query, element.context) * 0.35)


def find_text_data(state: SurfaceState, page: Page, text: str, k: int) -> dict[str, Any]:
    """Return compact matches and copyable next calls; near matches beat an empty answer."""
    query = str(text or "").strip()
    controls = []
    for element in page.elements:
        score = _control_score(query, element)
        if score:
            match = _control_match(state, element, score)
            if match is not None:
                controls.append(match)
    navigation = _navigation_matches(state, page, query, max(3, k // 2))
    rows = _row_matches(state, page, query, k)
    type_rank = {"control": 0, "row": 1, "navigation": 2}
    ranked = sorted(
        [*controls, *navigation, *rows],
        key=lambda item: (-float(item["score"]), type_rank.get(str(item["type"]), 3), str(item.get("text") or "")),
    )
    ranked = [item for item in ranked if float(item["score"]) >= 12.0]
    strong = [item for item in ranked if float(item["score"]) >= 40]
    matches = (strong or ranked)[:k]
    status = "ok" if strong else "near_matches" if matches else "absent"
    data = {"status": status, "query": query, "matches": matches}
    if strong:
        data["next_call"] = matches[0]["call"]
    return data
