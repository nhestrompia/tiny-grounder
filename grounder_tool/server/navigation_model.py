"""Destination parsing, edge ranking and deterministic arrival verification."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Protocol
from urllib.parse import urlparse

from grounder.records import Page
from grounder_tool.relevance import (
    RelevanceCandidate,
    RelevanceQuery,
    relevance_enabled,
    relevance_fusion_enabled,
    rerank_fusion,
    rerank_relevance,
)
from grounder_tool.server.errors import ServerError
from grounder_tool.server.inputs import normalize_operator
from grounder_tool.server.natural_input import interpret_filter_value, natural_filter_entries
from grounder_tool.server.semantic import (
    NAVIGATION_ROLES,
    NAVIGATION_TAGS,
    NavigationEdge,
    canonical_label,
    collection_ready,
    label_slug,
    semantic_collection_names,
)

MAX_OPEN_HOPS = 12
MAX_AMBIGUITY_CANDIDATES = 3

# Deterministic native-menu classification used by destination navigation.
# Rule: a menu item is navigation only when (a) its leaf is an explicit place/view noun
# (Back, Downloads, Sidebar, ...), or (b) it is a Show/Hide/Go to form whose object is a
# window, pane, panel, sidebar, toolbar, inspector, tab or view, or (c) it sits under a
# navigation menu (Go/View/Window/Navigate/History) and does not contain a command verb.
# Anything containing a data/app mutation verb is a command. Everything else is unknown.
# open() may dispatch only `navigation`; commands and unknown items must go through act()
# so the normal action SafetyPolicy and receipt pipeline apply.
NAVIGATION_MENU_PARENTS = {"go", "view", "window", "navigate", "navigation", "history"}
NAVIGATION_MENU_PLACES = {
    "back", "forward", "home", "downloads", "history", "bookmarks", "reading list",
    "sidebar", "inspector", "toolbar", "status bar", "tab bar", "path bar", "library",
}
NAVIGATION_MENU_OBJECTS = (
    "window", "pane", "panel", "sidebar", "toolbar", "inspector", "tab", "view",
    "status bar", "path bar", "library", "downloads", "bookmarks", "history",
)
COMMAND_MENU_WORDS = {
    "mark", "choose", "save", "delete", "close", "new", "duplicate", "move", "rename",
    "print", "share", "export", "import", "copy", "paste", "cut", "undo", "redo", "quit",
    "minimize", "zoom", "select", "edit", "create", "remove", "trash", "send", "reply",
    "compose", "open file", "open document", "open recent", "commit", "apply", "run",
}


def classify_menu_path(path: tuple[str, ...] | list[str]) -> str:
    """Classify a native menu path as `navigation`, `command` or `unknown`.

    The rule is deliberately conservative and lexical because menu items are commands in
    most desktop applications and their effects are not visible before dispatch. Only a
    narrow set of place/view forms is navigation; every mutation verb is a command, and
    every other form remains unknown rather than being guessed.
    """
    if len(path) < 2:
        return "unknown"
    leaf = canonical_label(path[-1])
    parent = canonical_label(path[-2])
    if not leaf:
        return "unknown"
    if any(word in leaf for word in COMMAND_MENU_WORDS):
        return "command"
    if leaf in NAVIGATION_MENU_PLACES:
        return "navigation"
    words = leaf.split()
    if words and words[0] in {"show", "hide", "toggle"} and any(obj in leaf for obj in NAVIGATION_MENU_OBJECTS):
        return "navigation"
    if words[:2] in (["go", "to"], ["open", "the"]) and any(obj in leaf for obj in NAVIGATION_MENU_OBJECTS):
        return "navigation"
    if words and words[0] == "go" and any(obj in leaf for obj in NAVIGATION_MENU_OBJECTS):
        return "navigation"
    if parent in NAVIGATION_MENU_PARENTS and any(obj in leaf for obj in NAVIGATION_MENU_OBJECTS):
        return "navigation"
    return "unknown"
DESTINATION_KINDS = {"auto", "category", "tab", "menu", "place", "collection", "window", "outline"}
SORT_DIRECTIONS = {"asc", "desc", "ascending", "descending"}
VIEW_OPERATORS = {"eq", "ne", "contains", "in", "gt", "lt", "ge", "le", "between"}


@dataclass(frozen=True)
class Destination:
    path: tuple[str, ...]
    kind: str = "auto"
    raw: Any = None

    @property
    def final(self) -> str:
        return self.path[-1] if self.path else ""

    @property
    def canonical_final(self) -> str:
        return canonical_label(self.final)


@dataclass(frozen=True)
class SortRequest:
    field: str
    direction: str


@dataclass(frozen=True)
class FilterRequest:
    field: str
    operator: str
    value: Any


@dataclass(frozen=True)
class ViewRequest:
    sort: SortRequest | None = None
    filters: tuple[FilterRequest, ...] = ()
    raw: dict[str, Any] = field(default_factory=dict)
    interpreted_as: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class RankedEdge:
    edge: NavigationEdge
    score: float
    reason: str
    dispatchable: bool = True


class EdgeRanker(Protocol):
    """Pluggable deterministic navigation-edge ordering interface.

    Implementations rank only edges the executor supplies; they cannot see hidden UI or dispatch actions.
    A future model ranker can implement this protocol without changing traversal, safety or verification.
    """

    def rank(self, target: str, edges: list[NavigationEdge], path: tuple[str, ...]) -> list[RankedEdge]: ...


class RulesEdgeRanker:
    """Default lexical/structural ranker used when no model edge ranker is configured."""

    kind_priority = {"tab": 0, "menu": 1, "tree": 2, "link": 3, "option": 4}

    def rank(
        self,
        target: str,
        edges: list[NavigationEdge],
        path: tuple[str, ...],
        *,
        revision: tuple[str, int] | None = None,
        use_relevance: bool = True,
    ) -> list[RankedEdge]:
        wanted = canonical_label(target)
        parent = canonical_label(path[-2]) if len(path) > 1 else ""
        query = RelevanceQuery(target)
        scores = query.score([(edge.label, ' '.join(edge.parent_path)) for edge in edges])
        ranked: list[tuple[tuple[float, int, bool, int], RankedEdge]] = []
        collect_model_keys = use_relevance and relevance_enabled()
        lexical_keys = []
        for order, (edge, relevance) in enumerate(zip(edges, scores)):
            tier = 3 if wanted and edge.canonical == wanted else relevance.tier
            if collect_model_keys:
                lexical_keys.append((-tier, -relevance.bm25, self.kind_priority.get(edge.kind, 8), edge.selected is not True, order))
            if not tier and not relevance.hits:
                continue
            scoped = bool(parent and parent in {canonical_label(part) for part in edge.parent_path})
            scaled = relevance.bm25 / (1 + relevance.bm25)
            if tier == 3:
                score, reason = 112.0 + 24.0 * scoped, 'exact label'
            elif tier == 2:
                score, reason = 64.0 + 20.0 * scaled + 24.0 * scoped, 'label phrase'
            elif tier == 1:
                score, reason = 32.0 + 14.0 * scaled + 12.0 * scoped, 'normalized label'
            else:
                score, reason = 25.0 * scaled + 5.0 * scoped, 'bm25 label' if relevance.label_hits else 'bm25 context'
            item = RankedEdge(edge, score, reason, bool(tier or relevance.label_hits))
            ranked.append(((-score, self.kind_priority.get(edge.kind, 8), edge.selected is not True, order), item))
        result = [item for _key, item in sorted(ranked, key=lambda pair: pair[0])]
        if not collect_model_keys:
            return result
        candidates = [RelevanceCandidate(edge.label, edge.kind, ' '.join(edge.parent_path)) for edge in edges]
        if relevance_fusion_enabled():
            # Fusion never reorders dispatchable edges and never makes model-only suggestions dispatchable.
            fused = rerank_fusion(target, candidates, revision=revision)
            if not fused:
                return result
            dispatchable = [item for item in result if item.dispatchable]
            dispatchable_ids = {id(item.edge) for item in dispatchable}
            promoted = [
                RankedEdge(edges[index], score, 'relevance model suggestion', dispatchable=False)
                for index, score in fused
                if score is not None and id(edges[index]) not in dispatchable_ids
            ]
            promoted_ids = {id(item.edge) for item in promoted}
            tail = [item for item in result if not item.dispatchable and id(item.edge) not in promoted_ids]
            return dispatchable + promoted + tail
        if any(item.dispatchable for item in result):
            return result
        order = [index for index, _key in sorted(enumerate(lexical_keys), key=lambda pair: pair[1])]
        accepted = rerank_relevance(target, candidates, order, confident=False, revision=revision)
        if not accepted:
            return result
        promoted_ids = {id(edges[index]) for index, _score in accepted}
        promoted = [
            RankedEdge(edges[index], score, 'relevance model suggestion', dispatchable=False)
            for index, score in accepted
        ]
        tail = [item for item in result if id(item.edge) not in promoted_ids]
        return promoted + tail


class TinyBertEdgeRanker:
    """Ettin/TinyBERT cross-encoder behind the EdgeRanker interface.

    Rule gate (frozen before evaluation): lexical rules are authoritative when the best
    rules score is at least 48 (a contains/prefix-strength match) and its margin over the
    next distinct candidate is at least 12. Otherwise every visible edge supplied by the
    executor is scored once with the local cross-encoder. Cross-encoder logits are used
    only as a relative ordering; their zero point is not calibrated, so no absolute logit
    threshold is imposed. Exact/scoped literal paths therefore stay deterministic, while
    weak-margin or nonliteral choices use local model evidence. Exact tied literal candidates
    remain ambiguous and are never model-overridden. Arrival remains separate:
    a nonliteral model choice can be claimed only when the settled leaf has independent
    route/selection evidence and a lexical anchor or nonnegative model evidence.
    """

    CONFIDENT_SCORE = 48.0
    CONFIDENT_MARGIN = 12.0
    MIN_MODEL_LOGIT = 0.0

    _model_cache: dict[tuple[str, str], Any] = {}

    def __init__(self, model_dir: str, *, device: str = "cpu", rules: RulesEdgeRanker | None = None) -> None:
        from grounder.baselines.tinybert import TinyBertRanker

        key = (str(model_dir), device)
        if key not in self._model_cache:
            self._model_cache[key] = TinyBertRanker(model_dir, device=device)
        self.model = self._model_cache[key]
        self.rules = rules or RulesEdgeRanker()
        self.model_calls = 0
        self.rule_short_circuits = 0

    @staticmethod
    def _query(target: str, path: tuple[str, ...]) -> str:
        prefix = " > ".join(path[:-1]) if len(path) > 1 else ""
        return f"navigate to {target}" + (f" | within {prefix}" if prefix else "")

    @staticmethod
    def _passage(edge: NavigationEdge) -> str:
        # Match the fine-tuning format (`role | text | context`) rather than adding navigation-specific
        # marker tokens the checkpoint never saw.
        return " | ".join([edge.kind, edge.label, " > ".join(edge.parent_path)])

    def rank(self, target: str, edges: list[NavigationEdge], path: tuple[str, ...]) -> list[RankedEdge]:
        ruled = (
            self.rules.rank(target, edges, path, use_relevance=False)
            if type(self.rules) is RulesEdgeRanker
            else self.rules.rank(target, edges, path)
        )
        if ruled:
            top = ruled[0].score
            second = ruled[1].score if len(ruled) > 1 else 0.0
            exact_tie = len(ruled) > 1 and ruled[1].score == top and ruled[0].edge.canonical == canonical_label(target) and ruled[1].edge.canonical == canonical_label(target)
            if exact_tie or (top >= self.CONFIDENT_SCORE and top - second >= self.CONFIDENT_MARGIN):
                self.rule_short_circuits += 1
                return ruled
        if not edges:
            return ruled
        import torch

        query = self._query(target, path)
        with torch.no_grad():
            logits = self.model.logits([query] * len(edges), [self._passage(edge) for edge in edges]).float().cpu().tolist()
        self.model_calls += 1
        modeled = [
            RankedEdge(edge, float(logit), "ettin-cross-encoder")
            for edge, logit in zip(edges, logits)
        ]
        modeled.sort(key=lambda item: (-item.score, item.edge.element_id))
        return modeled


def parse_path(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        parts = [part.strip() for part in value.replace("->", ">").split(">")]
    elif isinstance(value, (list, tuple)):
        parts = [str(part).strip() for part in value]
    else:
        raise ServerError("invalid_argument", "destination path must be a label, a > separated path or a list of labels")
    path = tuple(part for part in parts if part)
    if not path:
        raise ServerError("invalid_argument", "destination path is empty")
    return path


def parse_destination(destination: Any) -> Destination:
    """Parse the typed destination union without guessing hidden intent."""
    if isinstance(destination, str):
        return Destination(parse_path(destination), "auto", destination)
    if not isinstance(destination, dict):
        raise ServerError("invalid_argument", "destination must be a label/path string or a typed object")
    raw = destination
    if "place" in destination:
        place = destination.get("place")
        if not isinstance(place, dict):
            raise ServerError("invalid_argument", "destination.place must be an object with path and optional kind")
        path = parse_path(place.get("path") or place.get("label"))
        kind = str(place.get("kind") or "auto").casefold()
    elif "path" in destination or "label" in destination:
        path = parse_path(destination.get("path") or destination.get("label"))
        kind = str(destination.get("kind") or "auto").casefold()
    elif len(destination) == 1 and next(iter(destination)) in {"menu", "tab", "category", "collection", "outline", "window"}:
        kind, value = next(iter(destination.items()))
        path = parse_path(value)
    else:
        raise ServerError(
            "invalid_argument",
            "destination must be a label, {'place': {'path': [...], 'kind': 'category'}} or a one-key menu/tab/category object",
        )
    kind = "auto" if kind in {"", "place"} else kind
    if kind not in DESTINATION_KINDS:
        raise ServerError("invalid_argument", f"destination kind must be one of {sorted(DESTINATION_KINDS)}")
    return Destination(path, kind, raw)


def _one_spelling(item: dict[str, Any], keys: tuple[str, ...], *, context: str, canonicalize=lambda value: value) -> tuple[Any, bool]:
    present = [(key, item[key]) for key in keys if key in item and item[key] not in (None, "")]
    values = [canonicalize(value) for _key, value in present]
    if len({repr(value) for value in values}) > 1:
        raise ServerError(
            "invalid_argument",
            f"conflicting {context} values: " + " or ".join(f"{key}={value!r}" for key, value in present),
            {"valid_options": list(keys), "action": "pass one spelling or make both spellings denote the same value"},
        )
    return (present[0][1] if present else None), bool(present)


def _parse_sort(raw_sort: Any, notes: list[dict[str, Any]] | None = None) -> SortRequest | None:
    if raw_sort in (None, ""):
        return None
    if isinstance(raw_sort, str):
        field, direction = raw_sort, "asc"
    elif isinstance(raw_sort, dict):
        natural = [(key, value) for key, value in raw_sort.items() if key not in {"field", "column", "direction", "dir"}]
        if natural and "field" not in raw_sort and "column" not in raw_sort and len(raw_sort) == 1:
            field, direction = str(natural[0][0]), str(natural[0][1]).casefold()
            if notes is not None:
                notes.append({
                    "field": "view.sort",
                    "given": dict(raw_sort),
                    "interpreted_as": {"field": field, "direction": direction},
                    "reason": "natural field/direction sort object",
                })
        else:
            field = str(raw_sort.get("field") or raw_sort.get("column") or "").strip()
            direction = str(raw_sort.get("direction") or raw_sort.get("dir") or "asc").casefold()
    else:
        raise ServerError("invalid_argument", 'view.sort must be a field string or {"field":"Price","direction":"desc"}')
    if not field:
        raise ServerError("invalid_argument", "view.sort.field is required")
    if direction not in SORT_DIRECTIONS:
        raise ServerError("invalid_argument", "view.sort.direction must be asc or desc")
    return SortRequest(field, {"ascending": "asc", "descending": "desc"}.get(direction, direction))


def _expand_view_filters(raw_filters: Any, notes: list[dict[str, Any]]) -> list[tuple[dict[str, Any], int]]:
    if isinstance(raw_filters, dict):
        raw_filters = [raw_filters]
    if not isinstance(raw_filters, list):
        raise ServerError("invalid_argument", "view.filters must be a list of typed field/operator/value objects")
    expanded: list[tuple[dict[str, Any], int]] = []
    for source_index, item in enumerate(raw_filters):
        if not isinstance(item, dict):
            raise ServerError("invalid_argument", f"view.filters[{source_index}] must be an object")
        entries, natural = natural_filter_entries(item, context=f"view.filters[{source_index}]")
        if not natural:
            expanded.append((item, source_index))
            continue
        for entry in entries:
            typed = {"field": entry["field"], "value": entry["value"]}
            if entry["operator"] is not None:
                typed["operator"] = entry["operator"]
            expanded.append((typed, source_index))
            notes.append({
                "field": f"view.filters[{source_index}]",
                "given": entry["given"],
                "interpreted_as": dict(typed),
                "reason": "natural field/value filter object",
            })
    return expanded


def _parse_view_filter(item: dict[str, Any], index: int, notes: list[dict[str, Any]]) -> FilterRequest:
    field_value, _field_present = _one_spelling(item, ("field", "column"), context=f"view.filters[{index}].field")
    field = str(field_value or "").strip()
    raw_operator, explicit_operator = _one_spelling(
        item, ("operator", "op"), context=f"view.filters[{index}].operator", canonicalize=normalize_operator,
    )
    operator = str(normalize_operator(raw_operator or "eq"))
    if not field:
        raise ServerError("invalid_argument", f"view.filters[{index}].field is required")
    if operator not in VIEW_OPERATORS:
        raise ServerError(
            "invalid_argument",
            f"view.filters[{index}].operator is unsupported for visible view controls",
            {"valid_options": sorted(VIEW_OPERATORS), "corrected_operator": "eq"},
        )
    if "value" not in item:
        raise ServerError("invalid_argument", f"view.filters[{index}].value is required")
    operator, value, embedded_notes = interpret_filter_value(
        field=field,
        operator=operator,
        value=item["value"],
        explicit_operator=explicit_operator,
        context=f"view.filters[{index}].value",
    )
    notes.extend(embedded_notes)
    if operator == "between" and (not isinstance(value, (list, tuple)) or len(value) != 2):
        raise ServerError("invalid_argument", f"view.filters[{index}].value must be [min, max] for between")
    return FilterRequest(field, operator, value)


def parse_view(view: Any) -> ViewRequest:
    if view in (None, ""):
        return ViewRequest()
    if not isinstance(view, dict):
        raise ServerError("invalid_argument", "view must be an object with optional sort and filters")
    unknown = sorted(set(view) - {"sort", "filters", "filter"})
    if unknown:
        raise ServerError("invalid_argument", f"unexpected view key view.{unknown[0]}; supported keys: sort, filters")
    if "filters" in view and "filter" in view and view["filters"] != view["filter"]:
        raise ServerError(
            "invalid_argument",
            "conflicting view.filters and view.filter values; pass only one spelling",
            {"valid_options": ["filters", "filter"]},
        )
    notes: list[dict[str, Any]] = []
    sort_request = _parse_sort(view.get("sort"), notes)
    raw_filters = view.get("filters", view.get("filter", [])) or []
    expanded = _expand_view_filters(raw_filters, notes)
    filters = [
        _parse_view_filter(item, index, notes)
        for index, (item, _source_index) in enumerate(expanded)
    ]
    return ViewRequest(sort_request, tuple(filters), dict(view), tuple(notes))


def route_matches(current_url: str, href: str) -> bool:
    """Exact path+query route equality after normalizing origin and trailing slashes."""
    if not current_url or not href:
        return False
    current = urlparse(current_url)
    wanted = urlparse(href)
    current_path = current.path.rstrip("/") or "/"
    wanted_path = wanted.path.rstrip("/") or "/"
    return current_path == wanted_path and current.query == wanted.query


@dataclass(frozen=True)
class Arrival:
    arrived: bool
    partial: bool
    evidence: str
    observed: dict[str, Any]


def _url_token_sequence(url: str) -> list[str]:
    path = urlparse(url).path.casefold()
    return [token for token in re.split(r"[^a-z0-9]+", path) if token]


def _label_tokens(label: str) -> list[str]:
    return [token for token in re.split(r"[^a-z0-9]+", canonical_label(label)) if token]


def _ordered_subsequence(needed: list[str], present: list[str]) -> bool:
    position = 0
    for token in needed:
        try:
            position = present.index(token, position) + 1
        except ValueError:
            return False
    return bool(needed)


def _hierarchical_route_matches(url: str, path: tuple[str, ...]) -> bool:
    """Bare URL evidence must encode the immediate category hierarchy, not just a shared token.

    A leaf such as `shoes` is often one hyphenated token in its parent's slug
    (`clothing-shoes-jewelry`). That weak substring is not evidence that the child category
    was reached. Requiring the parent and leaf tokens in order still admits both nested
    (`/women/shoes`) and flat (`/women-shoes`) canonical routes.
    """
    labels = list(path[-2:]) if len(path) > 1 else list(path[-1:])
    needed = [token for label in labels for token in _label_tokens(label)]
    return _ordered_subsequence(needed, _url_token_sequence(url))


def verify_destination(page: Page, destination: Destination, edges: list[NavigationEdge], last_edge: NavigationEdge | None = None) -> Arrival:
    """Verify destination state using semantics independent of the edge ranking score."""
    target = destination.canonical_final
    if not target:
        return Arrival(False, False, "empty destination", {})
    matching_edges = [edge for edge in edges if edge.canonical == target]
    if len(destination.path) > 1:
        requested_parent = canonical_label(destination.path[-2])
        parent_visible = any(edge.canonical == requested_parent for edge in edges)
        scoped_matches = [
            edge for edge in matching_edges
            if requested_parent in {canonical_label(part) for part in edge.parent_path}
            or (not edge.parent_path and parent_visible)
        ]
        if scoped_matches:
            matching_edges = scoped_matches
        elif any(edge.selected is True for edge in matching_edges):
            # A selected same-named leaf under the wrong parent is evidence against arrival, never for it.
            matching_edges = []
    selected = [edge for edge in matching_edges if edge.selected is True]
    names = semantic_collection_names(page)
    matching_collections = [
        (collection, name) for collection in page.collections for name in [names[collection.id]]
        if canonical_label(name) == target or canonical_label(collection.label) == target
    ]
    title = canonical_label(page.title)
    breadcrumb = [edge.label for edge in edges if edge.selected is True]
    observed = {
        "title": page.title,
        "url": page.url,
        "selected": [edge.label for edge in edges if edge.selected is True][:5],
        "collections": [{"name": name, "state": collection.coverage.get("state", "loaded")} for collection, name in matching_collections[:3]],
    }

    if selected:
        return Arrival(True, True, f"selected {selected[0].kind} {selected[0].label!r}", observed)
    native_surface = urlparse(page.url).scheme in {"ax", "uia"}
    if native_surface and last_edge is not None and last_edge.canonical == target:
        # Desktop navigation often collapses or virtualises the selected item after activation, while
        # the window title remains the application name. A non-navigation destination label in the
        # settled window (a heading/breadcrumb) is the independent location marker. `last_edge` is
        # retained by the walk only when dispatch observably changed the window.
        location_label = any(
            element.in_viewport
            and canonical_label(element.text) == target
            and element.role not in NAVIGATION_ROLES
            and element.tag.casefold() not in NAVIGATION_TAGS
            for element in page.elements
        )
        if location_label:
            return Arrival(True, True, "native navigation activation plus destination location label", observed)
    expanded = [edge for edge in matching_edges if edge.kind == "tree" and edge.expanded is True]
    if expanded and destination.kind in {"auto", "outline", "collection", "category"}:
        return Arrival(True, True, f"expanded outline item {expanded[0].label!r}", observed)
    if matching_collections and any(collection_ready(collection) for collection, _name in matching_collections):
        return Arrival(True, True, f"ready collection {matching_collections[0][1]!r}", observed)
    if target and target in title and matching_collections:
        return Arrival(True, True, "title plus matching collection", observed)
    target_slug = label_slug(destination.final)
    edge_route_matches_target = bool(
        last_edge is not None
        and (last_edge.canonical == target or (target_slug and target_slug in urlparse(last_edge.href).path.casefold()))
    )
    if last_edge is not None and edge_route_matches_target and route_matches(page.url, last_edge.href):
        # The ranking score is not evidence: the URL must equal the href of a visible edge for the
        # requested destination, and either populated destination content or an exact title marker must be present.
        if page.collections:
            return Arrival(True, True, "visible-edge route plus populated destination", observed)
        if target and target in title:
            return Arrival(True, True, "visible-edge route plus destination title", observed)
    if target and target in title:
        return Arrival(False, True, "title matches but no independent destination marker", observed)
    parent_matched = len(destination.path) > 1 and canonical_label(destination.path[-2]) in title
    if parent_matched:
        return Arrival(False, True, f"parent {destination.path[-2]!r} is present; final destination is not verified", observed)
    if _hierarchical_route_matches(page.url, destination.path) and page.collections:
        return Arrival(True, True, "destination route plus populated content", observed)
    return Arrival(False, False, "destination marker not observed", observed)
