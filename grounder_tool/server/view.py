"""Observation rendering for compact, full and image server views."""

from __future__ import annotations

import base64
import re
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from grounder.records import Collection, Page
from grounder_tool.server.adapter import DesktopAdapter
from grounder_tool.server.collection_identity import remember_handle_aliases
from grounder_tool.server.errors import ServerError
from grounder_tool.server.records_view import element_line, element_state
from grounder_tool.server.refs import SurfaceState, expand_ref, ref_for_element
from grounder_tool.server.semantic import canonical_label, navigation_edges, semantic_collection_names
from grounder_tool.server.visual import desktop_image_data
from grounder.features import content_tokens
from grounder_tool.views import (
    _cell_text,
    _goal_words,
    _lexical_collection_match,
    est_tokens,
    render,
)

ExtractForState = Callable[[SurfaceState], Page]


def ordered_collections(page: Page, goal: str) -> list[Collection]:
    def rank(pair: tuple[int, Collection]) -> tuple[bool, bool, int]:
        position, collection = pair
        q = _goal_words(goal)
        own = content_tokens(" ".join([collection.label, *(c.get("label", "") for c in collection.columns)]))
        own_match = bool(q and own & q)
        return (not own_match, not _lexical_collection_match(collection, goal), position)

    indexed = list(enumerate(page.collections))
    indexed.sort(key=rank)
    return [collection for _pos, collection in indexed]


class ViewService:
    """Render observation payloads while owning collection handles on `SurfaceState`."""

    def __init__(self, extract_page: ExtractForState, *, instrument_timing: bool = False) -> None:
        self.extract_page = extract_page
        self.instrument_timing = instrument_timing

    @staticmethod
    def _handle_references(state: SurfaceState) -> dict[str, Collection]:
        return {
            key[7:]: collection
            for key, collection in state.collection_history.items()
            if key.startswith("handle:") and isinstance(collection, Collection)
        }

    @staticmethod
    def _identity_score(page: Page, reference: Collection, candidate: Collection) -> float:
        from grounder_tool.server.traverse import collection_match_score

        names = semantic_collection_names(page)
        return collection_match_score(reference, candidate, semantic_name=names.get(candidate.id, ""), page=page)

    def _match_existing_handles(self, state: SurfaceState, page: Page, ordered: list[Collection]) -> tuple[dict[str, str], list[Collection]]:
        handles: dict[str, str] = {}
        unresolved: list[Collection] = []
        references = self._handle_references(state)
        old_by_id = {collection_id: handle for handle, collection_id in state.handles.items()}
        for collection in ordered:
            handle = old_by_id.get(collection.id)
            reference = references.get(handle or "")
            if handle and (reference is None or self._identity_score(page, reference, collection) >= 4.0):
                handles[handle] = collection.id
            else:
                unresolved.append(collection)
        return handles, unresolved

    def _rebind_known_collections(self, state: SurfaceState, page: Page, unresolved: list[Collection], handles: dict[str, str]) -> list[Collection]:
        references = self._handle_references(state)
        remaining = []
        for collection in unresolved:
            scored = []
            for handle, reference in references.items():
                if handle in handles:
                    continue
                score = self._identity_score(page, reference, collection)
                if score >= 4.0:
                    scored.append((score, handle))
            best = max((score for score, _handle in scored), default=0.0)
            winners = [handle for score, handle in scored if score == best]
            if best and len(winners) == 1:
                handles[winners[0]] = collection.id
            else:
                remaining.append(collection)
        return remaining

    @staticmethod
    def _allocate_handles(unresolved: list[Collection], handles: dict[str, str]) -> None:
        next_number = 1
        for collection in unresolved:
            while f"C{next_number}" in handles:
                next_number += 1
            handles[f"C{next_number}"] = collection.id
            next_number += 1

    def remember_handles(self, state: SurfaceState, page: Page, goal: str) -> dict[str, str]:
        ordered = ordered_collections(page, goal)
        handles, unresolved = self._match_existing_handles(state, page, ordered)
        unresolved = self._rebind_known_collections(state, page, unresolved, handles)
        self._allocate_handles(unresolved, handles)
        state.handles = handles
        remember_handle_aliases(state, page)
        return handles

    def translate_refs(self, text: str, state: SurfaceState) -> str:
        id_to_ref = {e.id: ref_for_element(state, e) for e in (state.page.elements if state.page else [])}

        def replace_next(match: re.Match) -> str:
            element_id = int(match.group(1))
            ref = id_to_ref.get(element_id)
            return f"next={ref or element_id}"

        lines: list[str] = []
        in_controls = False
        for line in text.splitlines():
            if line == "--- other controls ---":
                in_controls = True
            elif in_controls:
                match = re.match(r"^(\d+)(?=\|)", line)
                if match and int(match.group(1)) in id_to_ref:
                    line = id_to_ref[int(match.group(1))] + line[match.end(1):]
            line = re.sub(r"next=(\d+)", replace_next, line)
            lines.append(line)
        return "\n".join(lines)

    def collection_summary(self, state: SurfaceState, collection: Collection) -> dict[str, Any]:
        by_id = {e.id: e for e in (state.page.elements if state.page else [])}
        pager = dict(collection.pager or {})
        for key in ("next_ref", "prev_ref"):
            if isinstance(pager.get(key), int):
                pager[key] = ref_for_element(state, by_id.get(pager[key]))
        return {
            "id": collection.id,
            "kind": collection.kind,
            "label": collection.label,
            "columns": collection.columns,
            "row_count": len(collection.rows),
            "coverage": collection.coverage,
            "pager": pager or None,
        }

    def full_text(self, state: SurfaceState, page: Page) -> str:
        lines = [f"url: {page.url}", f"title: {page.title}", f"surface: {state.id} revision: {state.revision}"]
        lines.append("--- elements (ref|role|name|context|state) ---")
        lines.extend(element_line(ref_for_element(state, element), element) for element in page.elements)
        handles = {v: k for k, v in state.handles.items()}
        for collection in page.collections:
            handle = handles.get(collection.id, collection.id)
            coverage = collection.coverage or {}
            total = coverage.get("total")
            total_text = str(total) if total is not None else "?"
            coverage_state = coverage.get("state")
            if coverage_state == "loading":
                count_text = "loading"
            elif coverage_state == "empty":
                count_text = "empty"
            else:
                complete = "complete" if coverage.get("complete", True) else "partial"
                count_text = f"rows {len(collection.rows)}/{total_text} {complete}"
            lines.append(f"--- collection {handle} id={collection.id} {collection.kind} {count_text} ---")
            labels = {c.get("id", ""): c.get("label", c.get("id", "")) for c in collection.columns}
            columns = [c.get("id", "") for c in collection.columns]
            if not columns and collection.rows:
                columns = list(dict.fromkeys(cell.column for row in collection.rows for cell in row.cells))
            lines.append("#key|" + "|".join(labels.get(c, c) for c in columns) + "|actions")
            by_id = {e.id: e for e in page.elements}
            for row in collection.rows:
                cells = {cell.column: _cell_text(cell) for cell in row.cells}
                action_refs = []
                for action_id in row.actions:
                    ref = ref_for_element(state, by_id.get(action_id))
                    if ref:
                        action_refs.append(ref)
                values = [row.key, *(cells.get(c, "") for c in columns), ",".join(action_refs)]
                lines.append("|".join(values))
        return "\n".join(lines)

    def compact_view(self, state: SurfaceState, page: Page, goal: str, budget: int):
        view = render(page, goal, budget)
        handles = self.remember_handles(state, page, goal)
        view.text = self.translate_refs(view.text, state)
        return view, handles

    def short_view(self, state: SurfaceState, page: Page, budget: int = 140) -> tuple[str, int]:
        view, _handles = self.compact_view(state, page, "", budget)
        text = view.text
        if est_tokens(text) > 150:
            text = text[: int(145 * 3.5)].rstrip() + "…"
        return text, est_tokens(text)

    def scoped_page(self, state: SurfaceState, page: Page, root: str | None) -> Page:
        if not root:
            return page
        root = str(root).strip()
        collection_id = state.handles.get(root, root)
        collection = next((c for c in page.collections if c.id == collection_id), None)
        if collection is not None:
            return replace(page, collections=[collection], elements=[])

        # Visible collection titles/headings are valid expansion roots, not only positional handles.
        names = semantic_collection_names(page)
        wanted = canonical_label(root)
        named = [
            c for c in page.collections
            if wanted and (
                canonical_label(names.get(c.id, "")) == wanted
                or canonical_label(c.label) == wanted
                or wanted in canonical_label(names.get(c.id, ""))
                or wanted in canonical_label(c.label)
                or (canonical_label(names.get(c.id, "")) and canonical_label(names.get(c.id, "")) in wanted)
                or (canonical_label(c.label) and canonical_label(c.label) in wanted)
            )
        ]
        unique_named = list({item.id: item for item in named}.values())
        if len(unique_named) == 1:
            return replace(page, collections=[unique_named[0]], elements=[])
        if len(unique_named) > 1:
            candidates = [
                {"handle": next((h for h, cid in state.handles.items() if cid == c.id), c.id), "title": names.get(c.id, c.label), "rows": len(c.rows)}
                for c in unique_named[:5]
            ]
            raise ServerError("ambiguous_root", f"expansion root {root!r} is ambiguous", {"candidates": candidates})

        for candidate in page.collections:
            row = next((r for r in candidate.rows if r.key == root), None)
            if row is not None:
                narrowed = replace(candidate, rows=[row], coverage={"seen": 1, "total": 1, "complete": True})
                return replace(page, collections=[narrowed], elements=[])
        root = expand_ref(root, state.id) if isinstance(root, str) else root
        if root in state.refs:
            target = state.refs[root]
            elements = [e for e in page.elements if e.id == target.id or (target.context and e.context == target.context)]
            return replace(page, elements=elements, collections=[])

        # Agents often copy the node suffix (`n43`) shown inside a ref, or a visible section/tab label.
        numeric = re.fullmatch(r"n?(\d+)", root.casefold())
        element_matches = []
        if numeric:
            element_id = int(numeric.group(1))
            element_matches = [e for e in page.elements if e.id == element_id]
        if not element_matches:
            element_matches = [e for e in page.elements if e.node_id == root]
        if not element_matches and wanted:
            edges = navigation_edges(page, state)
            edge_matches = [edge for edge in edges if edge.canonical == wanted or wanted in edge.canonical]
            nodes = {edge.node_id for edge in edge_matches}
            element_matches = [e for e in page.elements if e.node_id in nodes]
        if len(element_matches) == 1:
            target = element_matches[0]
            elements = [e for e in page.elements if e.id == target.id or (target.context and e.context == target.context)]
            return replace(page, elements=elements, collections=[])
        if len(element_matches) > 1:
            candidates = [
                {"ref": ref_for_element(state, e), "role": e.role, "label": e.text, "parent": e.context}
                for e in element_matches[:5]
            ]
            raise ServerError("ambiguous_root", f"expansion root {root!r} is ambiguous", {"candidates": candidates})

        # Pager chrome is intentionally excluded from broad navigation, but it is a meaningful explicit root.
        if wanted in {"pagination", "pager", "pages", "page controls"}:
            pager_ids = set()
            for candidate in page.collections:
                for key in ("next_ref", "prev_ref"):
                    value = (candidate.pager or {}).get(key)
                    if isinstance(value, int):
                        pager_ids.add(value)
            elements = [
                e for e in page.elements
                if e.id in pager_ids or canonical_label(e.text) in {"next", "previous", "prev"} or canonical_label(e.text).startswith("page ")
            ]
            if elements:
                return replace(page, elements=elements, collections=[])

        valid_roots = [
            {"handle": next((h for h, cid in state.handles.items() if cid == c.id), c.id), "title": names.get(c.id, c.label), "rows": len(c.rows)}
            for c in page.collections[:5]
        ]
        valid_roots.extend(
            {"ref": ref_for_element(state, e), "label": e.text, "role": e.role}
            for e in page.elements[:5] if e.node_id and e.text
        )
        raise ServerError(
            "unknown_root",
            f"unknown expansion root {root!r}",
            {"valid_options": valid_roots, "corrected_call": {"root": valid_roots[0].get("handle") or valid_roots[0].get("ref")} if valid_roots else None},
        )

    def observe_data(
        self,
        state: SurfaceState,
        adapter: Any,
        goal: str,
        view: str,
        root: str | None,
        budget: int,
        next_: str | None,
    ) -> dict[str, Any]:
        if not adapter.capabilities.get("extract"):
            raise ServerError("unsupported", f"adapter {adapter.name} does not implement observation")
        if view not in {"auto", "compact", "full", "image"}:
            raise ServerError("invalid_argument", "view must be auto, compact, full or image")
        if isinstance(budget, bool) or not isinstance(budget, int) or budget <= 0:
            raise ServerError("invalid_argument", "budget must be a positive integer")
        root = root or next_
        observe_started = time.perf_counter()
        extract_started = time.perf_counter()
        page = self.extract_page(state)
        extract_ms = (time.perf_counter() - extract_started) * 1000
        self.remember_handles(state, page, goal)
        scoped = self.scoped_page(state, page, root)
        render_started = time.perf_counter()

        if view == "image":
            if not adapter.capabilities.get("screenshot"):
                raise ServerError("unsupported", f"adapter {adapter.name} does not implement screenshots")
            # Every new image read invalidates the prior coordinate token before capture.
            state.image_revision = None
            state.image_frame = None
            if isinstance(adapter, DesktopAdapter):
                png, frame = adapter.screenshot(state.id)
                data = desktop_image_data(adapter, png, frame)
                state.image_revision = state.revision
                state.image_frame = frame
                data["revision"] = state.revision
                return data
            png, frame = adapter.screenshot(state.id)
            return {
                "view": "image",
                "mime_type": "image/png",
                "image_base64": base64.b64encode(png).decode("ascii"),
                "coordinate_frame": frame,
                "revision": state.revision,
            }

        if view == "compact":
            compact, handles = self.compact_view(state, scoped, goal, budget)
            chosen = "compact"
            text, tokens, shown, omitted = compact.text, compact.tokens, compact.shown, compact.omitted
        elif view == "full":
            text = self.full_text(state, scoped)
            chosen = "full"
            tokens, shown, omitted, handles = est_tokens(text), {}, {}, state.handles
        else:
            rough_chars = len(scoped.elements) * 55 + sum(len(c.rows) * 100 + 180 for c in scoped.collections)
            full_text = self.full_text(state, scoped) if rough_chars <= budget * 3.5 else ""
            if full_text and est_tokens(full_text) <= budget:
                chosen = "full"
                text, tokens = full_text, est_tokens(full_text)
                shown, omitted, handles = {}, {}, state.handles
            else:
                compact, handles = self.compact_view(state, scoped, goal, budget)
                chosen = "compact"
                text, tokens, shown, omitted = compact.text, compact.tokens, compact.shown, compact.omitted

        collections = [self.collection_summary(state, c) for c in ordered_collections(scoped, goal)]
        render_ms = (time.perf_counter() - render_started) * 1000
        data = {
            "view": chosen,
            "text": text,
            "tokens": tokens,
            "shown": shown,
            "omitted": omitted,
            "scope": {"root": root or "page", "elements": len(scoped.elements), "collections": len(scoped.collections)},
            "handles": handles,
            "collections": collections,
        }
        worst = float(getattr(state, "extraction_ms_worst", 0.0) or 0.0)
        if isinstance(adapter, DesktopAdapter) and worst >= 4000.0:
            # Honest cost disclosure: on pathological hosts (MMC consoles materialize tens of
            # thousands of nodes) every mutation-triggered re-read costs this much again, and an
            # agent that knows the price can choose a shallow interaction plan or report blocked
            # instead of grinding the whole attempt budget away one slow read at a time.
            data["surface_performance"] = {
                "extraction_ms": round(worst),
                "note": "this surface's UI tree is unusually expensive to read; every action re-reads it at this cost",
            }
        if self.instrument_timing:
            data["timing_ms"] = {
                "extract": round(extract_ms, 3),
                "render": round(render_ms, 3),
                "core_total": round((time.perf_counter() - observe_started) * 1000, 3),
            }
        return data


__all__ = ["ViewService", "element_state", "ordered_collections"]
