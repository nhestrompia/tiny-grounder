"""Control and collection-row ranking for the server's `find` operation."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from grounder.features import content_tokens, query_tokens
from grounder.records import Element, Page
from grounder_tool.rankers import Ranker
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.errors import ServerError
from grounder_tool.server.records_view import (
    absolute_destination,
    actions_for,
    element_state,
    row_for_element,
    row_record,
    row_score,
)
from grounder_tool.server.refs import SurfaceState, ref_for_element
from grounder_tool.server.view import ViewService

ExtractForState = Callable[[SurfaceState], Page]


def crop_for_element(adapter: Any, state: SurfaceState, element: Element) -> dict[str, Any] | None:
    crop_bounds = getattr(adapter, "crop_bounds", None)
    if crop_bounds is None or not element.node_id:
        return None
    try:
        bounds = crop_bounds(state.id, element.node_id)
    except AdapterError:
        return None
    if bounds is None:
        return None
    return {"units": "screen_points", "origin": "screen_top_left", "bounds": bounds}


class FindService:
    """Rank actionable controls and whole row records for one immediate subgoal."""

    def __init__(self, extract_page: ExtractForState, views: ViewService, ranker: Ranker) -> None:
        self.extract_page = extract_page
        self.views = views
        self.ranker = ranker

    def find_data(self, state: SurfaceState, adapter: Any, subgoal: str, root: str | None, k: int) -> dict[str, Any]:
        if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= 50:
            raise ServerError("invalid_argument", "k must be an integer between 1 and 50")
        page = self.extract_page(state)
        self.views.remember_handles(state, page, subgoal)
        scoped = self.views.scoped_page(state, page, root) if root else page
        ranked = self.ranker.rank(subgoal, scoped.elements, "do") if scoped.elements else None
        by_id = {element.id: element for element in scoped.elements}
        q = query_tokens(subgoal)
        results = []
        rows_emitted: set[tuple[str, str]] = set()

        def ref(element: Element | None) -> str:
            return ref_for_element(state, element)

        def add_element_result(element: Element, score: float) -> None:
            overlap = bool(q and content_tokens(f"{element.text} {element.context}") & q)
            exactish = score >= 1000
            if q and not overlap and not exactish:
                return
            collection, row = row_for_element(scoped, element)
            record = row_record(scoped, collection, row, ref) if collection is not None and row is not None else None
            if record is not None:
                rows_emitted.add((collection.id, row.key))
            results.append({
                "ref": ref(element),
                "role": element.role,
                "label": element.text,
                "parent": element.context,
                "state": element_state(element),
                "actions": actions_for(element),
                "score": round(float(score), 3),
                "href": element.href or None,
                "destination": absolute_destination(scoped, element.href),
                "record": record,
                "crop": crop_for_element(adapter, state, element),
            })

        for element_id, score in zip((ranked.ids if ranked else []), (ranked.scores if ranked else [])):
            add_element_result(by_id[element_id], score)
            if len(results) >= k:
                break

        row_hits = []
        for collection in scoped.collections:
            for row in collection.rows:
                score = row_score(subgoal, collection, row)
                if score > 0 and (collection.id, row.key) not in rows_emitted:
                    row_hits.append((score, collection, row))
        row_hits.sort(key=lambda item: (-item[0], item[1].id, item[2].key))
        for score, collection, row in row_hits:
            if len(results) >= k:
                break
            record = row_record(scoped, collection, row, ref)
            first_ref = (record["action_refs"] or list(record["refs"].values()) or [None])[0]
            title_field = next(
                (field for field in record["fields"] if field["id"] in {"title", "name", "field"}),
                record["fields"][0] if record["fields"] else None,
            )
            label = (title_field or {}).get("text") or row.key
            results.append({
                "ref": first_ref,
                "role": "row",
                "label": label,
                "parent": collection.label or collection.id,
                "state": {"selected": row.selected, "expanded": row.expanded},
                "actions": ((["click"] if first_ref else []) + (["select"] if row.selected is not None else []) + (["expand"] if row.expanded is not None else [])),
                "score": round(float(score), 3),
                "href": None,
                "destination": None,
                "record": record,
            })

        results.sort(key=lambda item: -float(item["score"]))
        results = results[:k]
        status = "ok" if results else "absent"
        if len(results) > 1:
            first = results[0]
            ties = [
                item for item in results[1:]
                if (item["role"], item["label"], item["parent"]) == (first["role"], first["label"], first["parent"])
            ]
            if ties:
                status = "ambiguous"
        return {"status": status, "results": results}
