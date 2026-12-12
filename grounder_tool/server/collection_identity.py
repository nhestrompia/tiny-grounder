"""Stable structural identity for user-visible collection names.

Extractor collection ids are positional and can change across full-page transitions. Agents, however,
reasonably reuse the visible heading or the last handle they saw. This module remembers only schema-level
collection identity (never row payloads) and uses the same conservative structural score as traversal when
an alias must be rediscovered.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from urllib.parse import urlparse

from grounder.records import Collection, Page
from grounder_tool.server.errors import ServerError
from grounder_tool.server.refs import SurfaceState
from grounder_tool.server.semantic import canonical_label, collection_title_contradiction, semantic_collection_names

MAX_COLLECTION_ALIASES = 128
_ALIAS_PREFIXES = ("id:", "name:", "label:", "handle:")


def structural_collection(collection: Collection) -> Collection:
    """Retain only identity evidence: id/kind/label/columns/coverage totals/pager presence, never rows."""
    pager = None
    if collection.pager:
        pager = {key: value for key, value in collection.pager.items() if key in {"page_label", "type"}}
    return replace(collection, rows=[], pager=pager)


def _put_alias(state: SurfaceState, key: str, collection: Collection) -> None:
    if not key or len(key) > 240:
        return
    state.collection_history[key] = structural_collection(collection)
    while len(state.collection_history) > MAX_COLLECTION_ALIASES:
        state.collection_history.pop(next(iter(state.collection_history)), None)


def remember_collection_aliases(state: SurfaceState, page: Page) -> None:
    """Remember current collection aliases without overwriting handle ownership."""
    names = semantic_collection_names(page)
    handles = {collection_id: handle for handle, collection_id in state.handles.items()}
    for collection in page.collections:
        keys = {f"id:{collection.id}"}
        name = names.get(collection.id, "")
        for prefix, value in (("name:", name), ("label:", collection.label)):
            canonical = canonical_label(value)
            if canonical:
                keys.add(prefix + canonical)
        handle = handles.get(collection.id)
        if handle:
            previous = state.collection_history.get(f"id:{collection.id}")
            bind = previous is None
            if isinstance(previous, Collection):
                from grounder_tool.server.traverse import collection_match_score

                bind = collection_match_score(previous, collection, semantic_name=name, page=page) >= 4.0
            if bind:
                keys.add(f"handle:{handle}")
        for key in keys:
            _put_alias(state, key, collection)
    remember_collection_sources(state, page)


def alias_keys(requested: str, *, name: str = "", label: str = "", handle: str = "") -> list[str]:
    keys = [f"id:{requested}"]
    canonical = canonical_label(requested)
    if canonical:
        keys.extend((f"name:{canonical}", f"label:{canonical}"))
    if requested.startswith("C") and requested[1:].isdigit():
        keys.append(f"handle:{requested}")
    # Exact current metadata gets precedence through these keys when callers resolve normalized names.
    for prefix, value in (("name:", name), ("label:", label), ("handle:", handle)):
        if value and prefix == "handle:":
            keys.append(prefix + value)
        elif value and canonical_label(value):
            keys.append(prefix + canonical_label(value))
    return list(dict.fromkeys(keys))


def rediscover_aliased_collection(page: Page, requested: str, state: SurfaceState | None) -> Collection | None:
    """Rediscover a remembered collection in the current page, or return None when not provable."""
    if state is None or not state.collection_history:
        return None
    from grounder_tool.server.traverse import collection_match_score

    references = []
    for key in alias_keys(requested):
        reference = state.collection_history.get(key)
        if isinstance(reference, Collection):
            references.append(reference)
    if not references:
        return None
    matches: list[tuple[float, Collection, Collection]] = []
    names = semantic_collection_names(page)
    for reference in references:
        for candidate in page.collections:
            if collection_title_contradiction(requested, names.get(candidate.id, candidate.label), candidate.label):
                continue
            score = collection_match_score(reference, candidate, semantic_name=reference.label, page=page)
            if score >= 4.0:
                matches.append((score, candidate, reference))
    if not matches:
        return None
    best = max(score for score, _candidate, _reference in matches)
    winners = {candidate.id: candidate for score, candidate, _reference in matches if score == best}
    if len(winners) != 1:
        return None
    return next(iter(winners.values()))


def _put_source_alias(state: SurfaceState, key: str, entry: dict[str, Any]) -> None:
    if not key or len(key) > 240:
        return
    bucket = state.collection_sources.setdefault(key, [])
    identity = (entry.get("url"), entry.get("id"), tuple(entry.get("columns") or ()))
    bucket[:] = [
        item for item in bucket
        if (item.get("url"), item.get("id"), tuple(item.get("columns") or ())) != identity
    ]
    bucket.append(dict(entry))
    del bucket[:-4]
    while len(state.collection_sources) > MAX_COLLECTION_ALIASES:
        state.collection_sources.pop(next(iter(state.collection_sources)), None)


def remember_collection_sources(state: SurfaceState, page: Page) -> None:
    """Remember where each currently visible collection schema was observed, without row payloads."""
    names = semantic_collection_names(page)
    handles = {collection_id: handle for handle, collection_id in state.handles.items()}
    for collection in page.collections:
        name = names.get(collection.id, "")
        entry = {
            "url": page.url,
            "id": collection.id,
            "title": name,
            "label": collection.label,
            "handle": handles.get(collection.id, ""),
            "columns": [str(column.get("id") or "") for column in collection.columns or []],
            "filter": str(collection.filter or ""),
            "sort": str(collection.sort or ""),
            "rows_total": collection.coverage.get("total"),
        }
        keys = {f"id:{collection.id}"}
        for prefix, value in (("name:", name), ("label:", collection.label)):
            canonical = canonical_label(value)
            if canonical:
                keys.add(prefix + canonical)
        if entry["handle"]:
            keys.add(f"handle:{entry['handle']}")
        for key in keys:
            _put_source_alias(state, key, entry)


def unique_collection_source(state: SurfaceState | None, requested: str, *, current_url: str = "") -> dict[str, Any] | None:
    """Exactly one earlier same-schema source for a requested name, or None when absent/ambiguous."""
    if state is None or not state.collection_sources:
        return None
    entries: list[dict[str, Any]] = []
    for key in alias_keys(requested):
        entries.extend(state.collection_sources.get(key) or [])
    if not entries:
        return None
    unique: dict[tuple[str, str, tuple[str, ...]], dict[str, Any]] = {}
    for entry in entries:
        title = str(entry.get("title") or "")
        label = str(entry.get("label") or "")
        if collection_title_contradiction(requested, title, label):
            continue
        url = str(entry.get("url") or "").split("#", 1)[0]
        if not url or urlparse(url).scheme not in {"http", "https"}:
            continue
        identity = (url, str(entry.get("label") or ""), tuple(str(item) for item in entry.get("columns") or ()))
        unique.setdefault(identity, {**entry, "url": url})
    if len(unique) != 1:
        return None
    entry = next(iter(unique.values()))
    if current_url and entry["url"] == current_url.split("#", 1)[0]:
        # A same-URL SPA may have replaced the collection client-side; static HTML would describe the
        # initial document, not necessarily the state the agent saw.
        return None
    return entry


def remember_handle_aliases(state: SurfaceState, page: Page) -> None:
    """Bind the currently allocated public handles to their immutable structural collection identities."""
    for handle, collection_id in state.handles.items():
        collection = next((item for item in page.collections if item.id == collection_id), None)
        if collection is not None:
            _put_alias(state, f"handle:{handle}", collection)
    remember_collection_sources(state, page)


def collection_choice(page: Page, collection: Collection, name: str, handle: str = "") -> dict[str, Any]:
    return {
        "handle": handle or collection.id,
        "id": collection.id,
        "title": name,
        "label": collection.label,
        "kind": collection.kind,
        "rows": len(collection.rows),
        "row_count": len(collection.rows),
        "total": collection.coverage.get("total"),
    }


def ambiguous_collection_error(requested: str, candidates: list[dict[str, Any]]) -> ServerError:
    return ServerError(
        "ambiguous_collection",
        f"collection {requested!r} is ambiguous",
        {"candidates": candidates[:5], "action": "copy the handle or full visible title of the intended collection"},
    )
