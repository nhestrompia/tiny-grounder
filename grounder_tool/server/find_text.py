"""Compact grep-like search across controls, navigation paths and collection rows."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from grounder.features import stem
from grounder.records import Collection, Element, Page, Row
from grounder_tool.relevance import (
    RelevanceCandidate,
    RelevanceQuery,
    relevance_enabled,
    relevance_fusion_enabled,
    rerank_fusion,
    rerank_relevance,
)
from grounder_tool.server.control_ops import is_web_search_input, operation_example
from grounder_tool.server.destination_match import DiscoveredPath, discover_paths
from grounder_tool.server.records_view import row_search_text
from grounder_tool.server.refs import SurfaceState, make_ref, ref_for_element
from grounder_tool.server.semantic import canonical_label, observable_navigation_edges, semantic_collection_names

RANGE_VALUE_RE = re.compile(r"\d+(?:\.\d+)?-(?:\d+(?:\.\d+)?)?")
STATIC_ROLES = {"text", "static", "image", "row", "cell"}
ITEM_COUNT_RE = re.compile(r"\b\d[\d,]*\s+(?:items?|results?|records?|reviews?)\b", re.I)


@dataclass
class _SearchCandidate:
    label: str
    context: str
    element: Element | None = None
    entry: DiscoveredPath | None = None
    collection: Collection | None = None
    row: Row | None = None
    aliases: tuple[str, ...] = ()


def _direct_control_entry(entry: DiscoveredPath) -> bool:
    canonical = canonical_label(f"{entry.edge.canonical} {entry.edge.label}")
    direction_toggle = "direction" in canonical and ("ascending" in canonical or "descending" in canonical)
    selectable = entry.edge.selected is not None and entry.edge.role in {"option", "tab", "menuitemradio", "menuitemcheckbox", "treeitem"}
    return direction_toggle or selectable or bool(ITEM_COUNT_RE.search(entry.edge.label or ""))


def _action_value(candidate: _SearchCandidate) -> int:
    """Rank executable filters/view controls above generic navigation and display rows."""
    if candidate.row is not None:
        return 1
    if candidate.entry is not None and _direct_control_entry(candidate.entry):
        return 5
    if candidate.element is not None and ITEM_COUNT_RE.search(candidate.element.text or ""):
        return 5
    if candidate.entry is not None:
        return 4 if len(candidate.entry.path) > 1 else 3
    if candidate.element is not None and candidate.element.enabled and candidate.element.role not in STATIC_ROLES:
        return 2
    return 1


def _control_call(element: Element, ref: str) -> dict[str, Any]:
    """Copyable control execution that is idempotent for binary filter state.

    Clicking an already-checked facet toggles it off. `set_checked`/`select` express the desired
    end state instead, so repeating a found control cannot undo a filter that is already active.
    """
    if is_web_search_input(element):
        return {"tool": "act", "arguments": {"action": operation_example("type", ref, element)}}
    if element.role == "slider" and element.source == "ax":
        # Clicking a native slider moves it to wherever the pointer lands; adjust sets it exactly.
        return {"tool": "act", "arguments": {"action": {"op": "adjust", "ref": ref, "value": "<number within min..max>"}}}
    if element.checked is not None:
        return {"tool": "act", "arguments": {"action": {"op": "set_checked", "ref": ref, "checked": True}}}
    if element.selected is not None and element.role in {"tab", "option", "menuitemradio", "radio"}:
        return {"tool": "act", "arguments": {"action": {"op": "select", "ref": ref}}}
    return {"tool": "act", "arguments": {"action": {"op": "click", "ref": ref}}}


def _control_match(state: SurfaceState, element: Element, score: float) -> dict[str, Any] | None:
    ref = ref_for_element(state, element)
    if not ref:
        return None
    return {
        "type": "control",
        "text": element.text,
        "role": element.role,
        **({"readonly": True} if element.readonly else {}),
        **({"value": element.value} if element.role == "slider" and element.value not in (None, "") else {}),
        # A text area whose content matched carries it in full (up to the extractor's value cap): the label
        # stops at 80 characters, which cut a listed file's items mid-word.
        **({"value": element.value} if element.role in {"textbox", "searchbox"} and isinstance(element.value, str)
           and len(element.value) > len(element.text) and " ".join(element.value.split()).startswith(element.text[:40]) else {}),
        **({"parent": element.context} if element.context else {}),
        **({"checked": element.checked} if element.checked is not None else {}),
        **({"selected": element.selected} if element.selected is not None else {}),
        "ref": ref,
        "score": round(score, 2),
        "call": _control_call(element, ref),
    }


def _navigation_match(state: SurfaceState, entry: DiscoveredPath, score: float, element: Element | None = None) -> dict[str, Any]:
    ref = make_ref(state.id, state.revision, entry.edge.node_id) if entry.edge.node_id else ""
    path = " > ".join(entry.path)
    parent = " > ".join(entry.path[:-1])
    direct_control = _direct_control_entry(entry)
    call = (_control_call(element, ref) if element is not None else {"tool": "act", "arguments": {"action": {"op": "click", "ref": ref}}}) if direct_control and ref else {"tool": "open", "arguments": {"destination": path}}
    if getattr(state, "adapter", "") == "ax" and ref and not entry.edge.hidden and not direct_control:
        # A visible macOS sidebar/outline row is one direct act away. An open() path has to re-derive the
        # row from a label lineage that Finder and System Settings rebuild on every retitle, and it
        # stalls on duplicate labels (the Desktop sidebar row and a Desktop folder icon).
        call = {"tool": "act", "arguments": {"action": {"op": "select" if entry.edge.kind == "tree" else "click", "ref": ref}}}
    # On uia the destination string in `call` already carries the full lineage; serializing it twice
    # more as `parent` and `path` tripled the per-match cost of navigation finds.
    drop_lineage = getattr(state, "adapter", "") == "uia" and not direct_control
    return {
        "type": "view_control" if direct_control else "navigation",
        "text": entry.path[-1],
        **({"parent": parent} if parent and not drop_lineage else {}),
        **({"path": list(entry.path)} if len(entry.path) > 1 and not drop_lineage else {}),
        **({"hidden": True} if entry.edge.hidden else {}),
        **({"ref": ref} if ref else {}),
        **({"selected": element.selected} if element is not None and element.selected is not None else {}),
        **({"checked": element.checked} if element is not None and element.checked is not None else {}),
        "score": round(score, 2),
        "call": call,
    }


def _row_match(state: SurfaceState, names: dict[str, str], handles: dict[str, str], by_id: dict[int, Element], item: tuple[float, Any, Any], text: str) -> dict[str, Any]:
    score, collection, row = item
    first_element = next((by_id.get(element_id) for element_id in row.actions if by_id.get(element_id) is not None and ref_for_element(state, by_id.get(element_id))), None)
    first_ref = ref_for_element(state, first_element) if first_element is not None else ""
    if str(getattr(state, "adapter", "") or "") == "uia":
        # Desktop rows carry the factual payload — status columns, startup types, sizes — which is often
        # the answer itself. Query-matching filtering hid exactly those columns whenever the row had
        # more than four, so report the leading cells rather than only query-echoing ones.
        # uia rows are direct-read per column position, so an empty cell is real evidence (a stopped
        # service has an empty Status column) and must be visible as explicitly empty rather than
        # indistinguishable from an unextracted column.
        include_empty = str(getattr(state, "adapter", "") or "") == "uia"
        cells = [{"column": cell.column, "text": cell.text[:100]} for cell in row.cells[:5] if cell.text or include_empty]
    else:
        cells = [{"column": cell.column, "text": cell.text[:100]} for cell in row.cells[:4] if canonical_label(text) in canonical_label(cell.text) or len(row.cells) <= 4]
        if not cells:
            cells = [{"column": cell.column, "text": cell.text[:100]} for cell in row.cells[:3]]
    name = names.get(collection.id, collection.label or collection.id)
    handle = handles.get(collection.id, collection.id)
    ax_rows = str(getattr(state, "adapter", "") or "") == "ax"
    if first_element is not None and first_ref:
        call = _control_call(first_element, first_ref)
        if ax_rows and call["arguments"]["action"]["op"] == "click" and first_element.selected is not None:
            # A native list/outline row is chosen by selecting it; its text cell often has no AXPress.
            call = {"tool": "act", "arguments": {"action": {"op": "select", "ref": first_ref}}}
    elif ax_rows and any(cell.text for cell in row.cells):
        # A sidebar/list row scrolled out of view has no backing element yet. The row key is still a
        # target: act scrolls the owning list until the row is realized, then selects it. Label-less
        # rows (section separators) are never actionable and keep the read_rows pointer.
        call = {"tool": "act", "arguments": {"action": {"op": "select", "ref": row.key, "collection": handle}}}
    elif str(getattr(state, "adapter", "") or "") == "uia":
        # Unrealized desktop rows have no backing ref, yet they are still clickable through the row key:
        # row-scoped resolution scrolls direct-read rows into the realized slice on demand. Pointing
        # the agent at read_rows here instead dead-ends every manipulation task into coordinate clicking.
        call = {"tool": "act", "arguments": {"action": {"op": "click", "ref": row.key, "collection": handle}}}
    else:
        call = {"tool": "read_rows", "arguments": {"collection": handle, "scope": "visible", "limit": 5}}
    return {
        "type": "row",
        "text": next((cell.text for cell in row.cells if cell.text), row.key),
        "parent": name,
        "collection": handle,
        "row_key": row.key,
        **({"ref": first_ref} if first_ref else {}),
        "cells": cells[:5] if str(getattr(state, "adapter", "") or "") == "uia" else cells[:3],
        "score": round(float(score), 2),
        "call": call,
    }


def observed_range_filter(page: Page, query_text: str) -> dict[str, Any] | None:
    """Numeric range links (`?price=0-1000`) the page offers, when the search is about that facet or a number."""
    groups: dict[tuple[str, str], list[str]] = {}
    for element in page.elements:
        parsed = urlparse(element.href or "")
        for key, value in parse_qsl(parsed.query):
            if RANGE_VALUE_RE.fullmatch(value):
                groups.setdefault((parsed.path, key), []).append(element.href)
    has_number = bool(re.search(r"\d", query_text))
    words = set(canonical_label(query_text).split())
    for (_path, key), hrefs in groups.items():
        if len(set(hrefs)) >= 2 and (has_number or canonical_label(key) in words):
            first = urlparse(hrefs[0])
            pairs = [(name, "MIN-MAX" if name == key else value) for name, value in parse_qsl(first.query)]
            return {
                "field": key,
                "url": urlunparse(first._replace(query=urlencode(pairs))),
                "note": "listed ranges are presets; for another range open this url with your own numbers and check the rows",
            }
    return None


def text_matches(page_text: str, query_text: str, limit: int = 3) -> list[dict[str, str]]:
    """Visible passages containing the text; exact matches first, then simple stem/inflection matches."""
    words = [part.casefold() for part in query_text.split() if part.strip()]
    if not words:
        return []
    exact = re.compile(r"(?<!\w)" + r"\s+".join(re.escape(word) for word in words), re.I)
    passages: list[dict[str, str]] = []
    occupied: set[tuple[str, int, int]] = set()

    def add(line: str, start: int, end: int) -> bool:
        left, right = max(0, start - 80), min(len(line), end + 100)
        passage = ("…" if left else "") + line[left:right].strip() + ("…" if right < len(line) else "")
        if any(item["text"] == passage for item in passages):
            return False
        passages.append({"type": "text", "text": passage})
        occupied.add((line, start, end))
        return True

    lines = []
    for raw in str(page_text or "").splitlines():
        line = " ".join(raw.split())
        if line:
            lines.append(line)
    for line in lines:
        match = exact.search(line)
        if match is not None:
            add(line, match.start(), match.end())
        if len(passages) >= limit:
            return passages

    # Tokenization splits hyphenated compounds ("12-pair" -> "12", "pair"), and stem equality
    # covers simple inflections such as pair/pairs and slide/slides. Exact matches were collected first.
    wanted = [stem(word) for word in words]
    if not any(wanted):
        return passages
    token_pattern = re.compile(r"[^\W_]+", re.UNICODE)
    for line in lines:
        tokens = list(token_pattern.finditer(line.casefold()))
        for offset in range(0, len(tokens) - len(words) + 1):
            window = tokens[offset:offset + len(words)]
            if [stem(token.group(0)) for token in window] != wanted:
                continue
            start, end = window[0].start(), window[-1].end()
            if not any(line == used_line and start < used_end and end > used_start for used_line, used_start, used_end in occupied):
                add(line, start, end)
            break
        if len(passages) >= limit:
            break
    return passages


def _display_score(tier: int, strong: bool, bm25: float) -> float:
    if tier == 3:
        return 100.0
    if tier == 2:
        return 85.0
    base = 65.0 if tier == 1 and strong else 40.0 if strong else 12.0
    return base + 24.0 * bm25 / (1.0 + bm25)


def find_text_data(state: SurfaceState, page: Page, text: str, k: int) -> dict[str, Any]:
    """Return compact matches and copyable next calls; near matches beat an empty answer."""
    query_text = str(text or "").strip()
    query = RelevanceQuery(query_text)
    oracle = state.relevance_oracle.for_page(page) if state.relevance_oracle else None
    nav_edges = observable_navigation_edges(page, state)
    entries = discover_paths(nav_edges)
    edge_by_node = {entry.edge.node_id: entry for entry in entries if entry.edge.node_id}
    entry_path_by_edge_key = {
        (entry.edge.canonical, entry.edge.href, tuple(canonical_label(part) for part in entry.edge.parent_path), entry.edge.kind): entry.path
        for entry in entries
    }
    nav_edge_by_node = {edge.node_id: edge for edge in nav_edges if edge.node_id}
    candidates: list[_SearchCandidate] = []

    for element in page.elements:
        if not element.node_id:
            continue
        entry = edge_by_node.pop(element.node_id, None)
        if entry is None and element.node_id in nav_edge_by_node:
            nav_edge = nav_edge_by_node[element.node_id]
            label = nav_edge.label or element.text
            edge_key = (nav_edge.canonical, nav_edge.href, tuple(canonical_label(part) for part in nav_edge.parent_path), nav_edge.kind)
            entry = DiscoveredPath(entry_path_by_edge_key.get(edge_key, (*nav_edge.parent_path, label)), nav_edge)
        if entry is not None:
            label = element.text or entry.path[-1]
            context = " ".join(part for part in (element.context, " ".join(entry.path[:-1])) if part)
            aliases = []
            if entry.path[-1] != label:
                aliases.append(entry.path[-1])
            if ">" in query_text:
                aliases.append(" ".join(entry.path))
            candidates.append(_SearchCandidate(label, context, element=element, entry=entry, aliases=tuple(aliases)))
        else:
            candidates.append(_SearchCandidate(element.text, element.context, element=element))

    navigation_entries = [*edge_by_node.values(), *(entry for entry in entries if not entry.edge.node_id)]
    for entry in navigation_entries:
        aliases = tuple(filter(None, (
            entry.path[-1],
            " ".join(entry.path) if ">" in query_text else "",
        )))
        candidates.append(_SearchCandidate(entry.path[-1], " ".join(entry.path[:-1]), entry=entry, aliases=aliases))

    for collection in page.collections:
        for row in collection.rows:
            label = " ".join(cell.text for cell in row.cells if cell.text)
            candidates.append(_SearchCandidate(
                label,
                row_search_text(collection, row),
                collection=collection,
                row=row,
                aliases=tuple(cell.text for cell in row.cells if cell.text),
            ))

    scores = query.score([(candidate.label, candidate.context) for candidate in candidates])
    use_relevance = relevance_enabled()
    ranked = []
    lexical_info = []
    for source_order, (candidate, relevance) in enumerate(zip(candidates, scores)):
        aliases = (*candidate.aliases, canonical_label(candidate.label))
        tier = max(relevance.tier, max((query.exact_tier(alias) for alias in aliases), default=0))
        lexical = bool(tier or relevance.hits)
        element = candidate.element
        cue = None if lexical else query_text
        boosted = bool(oracle and (
            (element is not None and oracle.element(element, query=cue))
            or (candidate.entry is not None and oracle.edge(candidate.entry.edge, query=cue))
            or (candidate.row is not None and candidate.collection is not None
                and oracle.row(candidate.collection, candidate.row, query=cue))
        ))
        if not use_relevance and not lexical and not boosted:
            continue
        strong = lexical and bool(tier >= 2 or relevance.label_hits or (candidate.row is not None and relevance.hits == len(query.terms)))
        focused = int(bool(element and element.focused))
        active_region = int(bool(element and element.active_region))
        interactive = int(bool(candidate.entry is not None or (element and element.enabled and element.role not in STATIC_ROLES)))
        action_value = _action_value(candidate)
        # A hidden menu item that shares only some of the query words is a guess about another page; on-page
        # rows and controls of the same tier are what the caller can read now, so they rank first.
        hidden_partial = int(bool(
            candidate.entry is not None and candidate.entry.edge.hidden and tier < 2
            and query.terms and relevance.hits < len(query.terms)
        ))
        key = (not boosted, -tier, hidden_partial, -action_value, -relevance.bm25, -int(strong), -focused, -active_region, -interactive, source_order)
        item = (key, candidate, relevance, tier, strong)
        if use_relevance:
            lexical_info.append(item)
        if lexical or boosted:
            ranked.append(item)

    ranked.sort(key=lambda item: item[0])
    has_strong = any(strong for _key, _candidate, _relevance, _tier, strong in ranked)
    if has_strong:
        ranked = [item for item in ranked if not item[0][0] or item[4] or item[3] > 0]

    model_scores: dict[int, float] = {}
    fusion = use_relevance and relevance_fusion_enabled()
    if use_relevance and not oracle and (fusion or not has_strong):
        model_candidates = [
            RelevanceCandidate(
                candidate.label,
                candidate.element.role if candidate.element else 'row' if candidate.row else 'link',
                candidate.context,
            )
            for _key, candidate, _relevance, _tier, _strong in lexical_info
        ]
        if fusion:
            pins = [item[0][-1] for item in ranked if item[3] == 3]
            accepted = rerank_fusion(query_text, model_candidates, pins=pins, revision=(state.id, state.revision))
        else:
            order = [
                item[0][-1]
                for item in sorted(
                    lexical_info,
                    key=lambda entry: (entry[0][1], entry[0][2], entry[0][3], entry[0][4], entry[0][6], entry[0][7], entry[0][8], entry[0][9]),
                )
            ]
            accepted = rerank_relevance(
                query_text,
                model_candidates,
                order,
                confident=False,
                revision=(state.id, state.revision),
            )
        if accepted:
            by_source = {item[0][-1]: item for item in lexical_info}
            ranked_sources = {item[0][-1] for item in ranked}
            promoted = []
            seen = set()
            for source_order, score in accepted:
                if source_order in seen:
                    continue
                item = by_source.get(source_order)
                if item is None:
                    continue
                if fusion and score is None and source_order not in ranked_sources:
                    continue
                seen.add(source_order)
                if fusion:
                    # Native strong candidates keep their display score and next_call; model-only stays weak.
                    if score is not None and (not item[4] or source_order not in ranked_sources):
                        model_scores[source_order] = score
                else:
                    model_scores[source_order] = score
                promoted.append(item)
            ranked = promoted + [item for item in ranked if item[0][-1] not in seen]

    names = semantic_collection_names(page)
    handles = {collection_id: handle for handle, collection_id in state.handles.items()}
    by_id = {element.id: element for element in page.elements}
    selected = []
    strong_matches = []
    for key, candidate, relevance, tier, strong in ranked[:k]:
        source_order = key[-1]
        if source_order in model_scores:
            score = 12 + 24 * max(0, model_scores[source_order])
            strong = False
        else:
            score = _display_score(tier, strong, relevance.bm25)
        if candidate.row is not None and candidate.collection is not None:
            match = _row_match(state, names, handles, by_id, (score, candidate.collection, candidate.row), query_text)
        elif candidate.entry is not None:
            match = _navigation_match(state, candidate.entry, score, candidate.element)
        elif candidate.element is not None:
            match = _control_match(state, candidate.element, score)
        else:
            continue
        if match is None:
            continue
        selected.append((match, strong))
        if strong:
            strong_matches.append(match)

    matches = [match for match, _strong in selected]
    status = "ok" if strong_matches else "near_matches" if matches else "absent"
    data = {"status": status, "query": query_text, "matches": matches}
    range_filter = observed_range_filter(page, query_text)
    if range_filter:
        data["range_filter"] = range_filter
    if strong_matches:
        data["next_call"] = strong_matches[0]["call"]
    if status != "ok":
        # Virtualized and paged collections only realize a slice of their rows, so a text miss
        # over the realized slice is not evidence of absence. Report the gap honestly and hand
        # back the scan call that settles it instead of a bare "absent".
        partial = []
        for collection in page.collections:
            coverage = collection.coverage or {}
            if coverage.get("complete") is False or coverage.get("state") == "partial":
                pager = collection.pager or {}
                if pager.get("next_ref") is not None or coverage.get("total") is None or (
                    isinstance(coverage.get("total"), int) and int(coverage.get("seen") or 0) < int(coverage["total"])
                ):
                    partial.append({
                        "collection": collection.label or collection.id,
                        "seen": coverage.get("seen"),
                        "total": coverage.get("total"),
                    })
        if partial:
            data["coverage"] = {
                "partial": True,
                "collections": partial,
                "detail": (
                    "the search covered only the realized rows of "
                    + ", ".join(str(item["collection"]) for item in partial)
                    + "; off-screen rows were not searched, so absence is not definitive"
                ),
            }
            first = partial[0]
            data["next_call"] = {
                "tool": "read_rows",
                "args": {"collection": first["collection"], "scope": "traverse"},
                "note": "scan the full population to search rows that are not realized on screen",
            }
    return data
