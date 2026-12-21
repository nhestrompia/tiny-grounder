"""Bounded deterministic destination search and view-control execution."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from grounder.records import Page
from grounder_tool.server.adapter import AdapterError, SurfaceAdapter
from grounder_tool.server.destination_match import choose_path_match, discover_paths, nearest_path_matches
from grounder_tool.server.errors import ServerError
from grounder_tool.server.filtering import (
    active_filter_match,
    active_filter_result_effect,
    available_control_values,
    collection_filter_evidence,
    collection_result_effect,
    control_action,
    control_is_active,
    control_match_score,
    discover_filter_controls,
    display_facet_value,
    filterish_collection,
    find_apply_control,
    matching_filter_controls,
)
from grounder_tool.server.navigation_model import (
    MAX_AMBIGUITY_CANDIDATES,
    MAX_OPEN_HOPS,
    Arrival,
    Destination,
    EdgeRanker,
    FilterRequest,
    RankedEdge,
    RulesEdgeRanker,
    classify_menu_path,
    SortRequest,
    ViewRequest,
    route_matches,
    verify_destination,
)
from grounder_tool.server.refs import SurfaceState, fingerprint_page, ref_for_element
from grounder_tool.server.relevance_oracle import RelevanceOracle
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.semantic import (
    NavigationEdge,
    canonical_label,
    edge_public,
    navigation_collection,
    navigation_edges,
    observable_navigation_edges,
    semantic_collection_names,
)
from grounder_tool.server.waits import wait_until

ExtractForState = Callable[[SurfaceState], Page]
AdapterForState = Callable[[SurfaceState], SurfaceAdapter]
OPEN_DEADLINE_SECONDS = 12.0
POST_DISPATCH_TIMEOUT_SECONDS = 6.0


def _collection_field_label(collection: Any, field: str) -> str | None:
    """Return the exact row column matching a requested filter field, if one exists."""
    requested = canonical_label(field)
    if not requested:
        return None
    choices: list[tuple[str, str]] = []
    for column in collection.columns or []:
        label = str(column.get("label") or column.get("id") or "")
        if label:
            choices.append((canonical_label(label), label))
    for row in collection.rows[:5]:
        for cell in row.cells:
            label = str(cell.column or "")
            if label:
                choices.append((canonical_label(label), label))
    return next((label for canonical, label in choices if canonical == requested), None)


def read_rows_filter_alternative(
    state: SurfaceState,
    page: Page,
    filter_request: FilterRequest,
    destination: Destination | None = None,
) -> dict[str, Any] | None:
    """Copyable row-query fallback for a filter that visible controls cannot express."""
    names = semantic_collection_names(page)
    data_collections = [
        item for item in page.collections
        if not navigation_collection(item) and item.kind in {"cards", "grid", "table", "key_value"}
    ]
    compatible = [
        (item, _collection_field_label(item, filter_request.field))
        for item in data_collections
    ]
    compatible = [(item, field) for item, field in compatible if field]
    if not compatible:
        return None
    collection = None
    column = None
    if destination is not None:
        target = destination.canonical_final
        exact = [
            (item, field) for item, field in compatible
            if target and target in {canonical_label(names.get(item.id, "")), canonical_label(item.label)}
        ]
        if exact:
            collection, column = exact[0]
        else:
            partial = next(((item, field) for item, field in compatible if target and target in canonical_label(names.get(item.id, item.label))), None)
            if partial:
                collection, column = partial
    if collection is None:
        collection, column = compatible[0]
    arguments: dict[str, Any] = {
        "surface": state.id,
        "collection": names.get(collection.id, collection.label),
        "where": [{"column": column, "op": filter_request.operator, "value": filter_request.value}],
        "limit": 20,
    }
    return {
        "tool": "read_rows",
        "arguments": arguments,
        "note": "the destination was reached, but this filter is not available through visible controls; query the arrived collection rows instead",
    }


def _numbers(text: str) -> list[float]:
    return [float(item.replace(",", "")) for item in re.findall(r"(?<![\w.])\d[\d,]*(?:\.\d+)?(?![\w.])", str(text or ""))]


def _requested_bounds(operator: str, value: Any) -> tuple[float | None, float | None]:
    values = value if isinstance(value, (list, tuple)) else [value]
    numbers = []
    for item in values:
        try:
            numbers.append(float(str(item).replace(",", "").strip()))
        except (TypeError, ValueError):
            return None, None
    if operator == "between" and len(numbers) == 2:
        return min(numbers), max(numbers)
    if not numbers:
        return None, None
    bound = numbers[0]
    if operator in {"lt", "le"}:
        return None, bound
    if operator in {"gt", "ge"}:
        return bound, None
    return None, None


def _range_bounds(text: str) -> tuple[float | None, float | None] | None:
    """Parse a visible range label or range-valued URL query (`40-50`, `$40 and above`)."""
    value = str(text or "").casefold()
    numbers = _numbers(value)
    if not numbers:
        return None
    lower: float | None = None
    upper: float | None = None
    if len(numbers) >= 2:
        lower, upper = min(numbers[:2]), max(numbers[:2])
    elif any(word in value for word in ("above", "over", "up", "more")) or re.search(r"(?:^|=)\s*\d(?:[\d,]*(?:\.\d+)?)?\s*-\s*$", value):
        lower = numbers[0]
    elif any(word in value for word in ("below", "under", "less")) or re.search(r"(?:^|=)\s*-\s*\d", value):
        upper = numbers[0]
    else:
        lower = upper = numbers[0]
    return lower, upper


def _same_range(left: tuple[float | None, float | None], right: tuple[float | None, float | None]) -> bool:
    epsilon = 1e-9
    return all(
        (a is None and b is None) or (a is not None and b is not None and abs(a - b) <= epsilon)
        for a, b in zip(left, right)
    )


def _range_matches(operator: str, requested: tuple[float | None, float | None], actual: tuple[float | None, float | None]) -> bool:
    lo, hi = requested
    alo, ahi = actual
    epsilon = 1e-9
    if operator == "between":
        return lo is not None and hi is not None and alo is not None and ahi is not None and alo >= lo - epsilon and ahi <= hi + epsilon
    if operator in {"lt", "le"}:
        return hi is not None and ahi is not None and ahi <= hi + epsilon
    if operator in {"gt", "ge"}:
        return lo is not None and alo is not None and alo >= lo - epsilon
    return False


def _decimal_places(text: str) -> int:
    """Infer the precision unit visible in range labels (for example cents in `$0.00`)."""
    places = 0
    for match in re.finditer(r"\d(?:[\d,]*)(?:\.(\d+))?", str(text or "")):
        places = max(places, len(match.group(1) or ""))
    return min(places, 8)


def _input_decimal_places(value: float) -> int:
    """Precision explicitly present in a numeric request, ignoring binary/float trailing zeroes."""
    text = f"{float(value):.8f}".rstrip("0").rstrip(".")
    return len(text.partition(".")[2])


def _range_parameter_syntax(edges: list[Any], key: str) -> tuple[float, bool]:
    """Infer endpoint precision and whether the URL upper endpoint is exclusive.

    This is inferred rather than hard-coded: a visible label `$0.00-$99.99` whose href is
    `range=0-100` proves a cent precision and an exclusive encoded upper endpoint. A label and href
    that both end at 20 prove no such transformation. The result lets strict operators retain exact
    semantics instead of silently rounding a user boundary.
    """
    precision = 0
    upper_deltas: list[float] = []
    for edge in edges:
        precision = max(precision, _decimal_places(edge.label))
        query = dict(parse_qsl(urlparse(edge.href).query, keep_blank_values=True))
        label_bounds = _range_bounds(edge.label)
        url_bounds = _range_bounds(query.get(key, ""))
        if label_bounds and url_bounds and label_bounds[1] is not None and url_bounds[1] is not None:
            delta = url_bounds[1] - label_bounds[1]
            if delta > 0:
                upper_deltas.append(delta)
    step = 10 ** (-precision) if precision else 1.0
    exclusive_upper = bool(upper_deltas)
    if upper_deltas:
        step = min(step, round(min(upper_deltas), 8)) or step
    return step, exclusive_upper


def _exact_url_bounds(
    operator: str,
    bounds: tuple[float | None, float | None],
    edges: list[Any],
    key: str,
) -> tuple[float | None, float | None]:
    """Translate strict/inclusive requested bounds into the observed range URL endpoint convention."""
    step, exclusive_upper = _range_parameter_syntax(edges, key)
    lo, hi = bounds
    requested_precision = max(
        _input_decimal_places(lo) if lo is not None else 0,
        _input_decimal_places(hi) if hi is not None else 0,
    )
    if requested_precision:
        step = min(step, 10 ** (-requested_precision))
    url_lo, url_hi = lo, hi
    if operator == "gt" and lo is not None:
        url_lo = lo + step
    if operator == "lt" and hi is not None and not exclusive_upper:
        url_hi = hi - step
    if operator in {"le", "between"} and hi is not None and exclusive_upper:
        url_hi = hi + step
    return url_lo, url_hi


def _facet_matches_exactly(
    operator: str,
    requested: tuple[float | None, float | None],
    actual: tuple[float | None, float | None],
    available: list[tuple[float | None, float | None]],
) -> bool:
    """Whether a visible range facet denotes the same bounded set, rather than merely overlapping it."""
    lo, hi = requested
    alo, ahi = actual
    epsilon = 1e-9
    if operator == "between":
        return (
            lo is not None and hi is not None and alo is not None and ahi is not None
            and abs(alo - lo) <= epsilon and abs(ahi - hi) <= epsilon
        )
    if operator in {"lt", "le"}:
        minimum_lowers = [item[0] for item in available if item[0] is not None]
        lower_is_catalog_start = alo is None or bool(minimum_lowers and alo == min(minimum_lowers))
        return hi is not None and ahi is not None and abs(ahi - hi) <= epsilon and lower_is_catalog_start
    if operator in {"gt", "ge"}:
        maximum_uppers = [item[1] for item in available if item[1] is not None]
        upper_is_catalog_end = ahi is None or bool(maximum_uppers and ahi == max(maximum_uppers))
        return lo is not None and alo is not None and abs(alo - lo) <= epsilon and upper_is_catalog_end
    return False


def _range_url(page_url: str, key: str, operator: str, bounds: tuple[float | None, float | None]) -> str:
    lo, hi = bounds
    if operator == "between":
        raw = f"{lo:g}-{hi:g}"
    elif operator in {"lt", "le"}:
        raw = f"{lo:g}-{hi:g}" if lo is not None else f"-{hi:g}"
    else:
        raw = f"{lo:g}-"
    parsed = urlparse(page_url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query[key] = raw
    return urlunparse(parsed._replace(query=urlencode(query)))


def _value_within_requested_range(operator: str, bounds: tuple[float | None, float | None], value: float) -> bool:
    lo, hi = bounds
    epsilon = 1e-9
    if operator == "between":
        return lo is not None and hi is not None and lo - epsilon <= value <= hi + epsilon
    if operator == "lt":
        return hi is not None and value < hi - epsilon
    if operator == "le":
        return hi is not None and value <= hi + epsilon
    if operator == "gt":
        return lo is not None and value > lo + epsilon
    if operator == "ge":
        return lo is not None and value >= lo - epsilon
    return False


def _range_row_evidence(page: Page, field: str, operator: str, bounds: tuple[float | None, float | None]) -> dict[str, Any]:
    """Independent visible-row check for a numeric range filter on the best matching collection column."""
    best: dict[str, Any] | None = None
    for collection in page.collections:
        if filterish_collection(collection):
            continue
        labels = {str(spec.get("id", "")): str(spec.get("label", spec.get("id", ""))) for spec in collection.columns}
        wanted = {
            column for column, label in labels.items()
            if canonical_label(column) == field or canonical_label(label) == field
        }
        if not wanted and labels:
            wanted = {
                column for column, label in labels.items()
                if field and (field in canonical_label(column) or field in canonical_label(label))
            }
        values: list[float] = []
        if wanted:
            for row in collection.rows:
                for cell in row.cells:
                    if cell.column not in wanted:
                        continue
                    if isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool):
                        values.append(float(cell.value))
                    else:
                        numbers = _numbers(cell.text)
                        values.extend(numbers[:1])
        evidence = {
            "collection": collection.id,
            "collection_label": collection.label,
            "rows_checked": len(values),
            "rows_outside": sum(not _value_within_requested_range(operator, bounds, value) for value in values),
            "min": min(values) if values else None,
            "max": max(values) if values else None,
        }
        if best is None or evidence["rows_checked"] > best["rows_checked"]:
            best = evidence
    if best is None:
        return {"rows_checked": 0, "rows_outside": 0, "ok": False, "reason": "no collection visible"}
    empty_confirmed = any(
        not collection.rows and (collection.coverage or {}).get("total") == 0 and str((collection.coverage or {}).get("state", "")) == "empty"
        for collection in page.collections
    )
    best["ok"] = bool(best["rows_checked"] and best["rows_outside"] == 0) or empty_confirmed
    if not best["ok"] and not best["rows_checked"]:
        best["reason"] = "no numeric visible rows matched the filter field"
    elif not best["ok"]:
        best["reason"] = "visible rows fall outside the requested range"
    return best


def _range_collection_edges(page: Page, state: SurfaceState, field: str) -> list[NavigationEdge]:
    """Visible range links extracted as rows of a same-named facet collection (layered/filter navigation)."""
    edges: list[NavigationEdge] = []
    elements = {element.id: element for element in page.elements}
    for collection in page.collections:
        if field not in canonical_label(collection.label):
            continue
        for row in collection.rows:
            for element_id in row.actions:
                element = elements.get(element_id)
                if element is None or not element.node_id or not element.enabled:
                    continue
                probe = f"{element.text} {urlparse(element.href).query}"
                if _range_bounds(probe) is None:
                    continue
                edges.append(NavigationEdge(
                    element_id=element.id,
                    node_id=element.node_id,
                    label=element.text,
                    canonical=canonical_label(element.text),
                    role=element.role,
                    tag=element.tag.casefold(),
                    parent_path=(collection.label,),
                    href=element.href,
                    selected=element.selected,
                    expanded=element.expanded,
                    kind="link" if element.href else element.role,
                    ref=ref_for_element(state, element),
                ))
    return edges


def _range_key(edges: list[NavigationEdge], field: str) -> str:
    slug = field.replace(" ", "_")
    demonstrated: list[str] = []
    for edge in edges:
        for key, value in parse_qsl(urlparse(edge.href).query, keep_blank_values=True):
            if _range_bounds(value) is not None and key not in demonstrated:
                demonstrated.append(key)
            if _range_bounds(value) is not None and (key.casefold() in {slug, field.replace(" ", "-"), field} or field in key.casefold()):
                return key
    # A field-scoped facet href itself is the evidence that its range-valued query key encodes
    # that field, even when the key is opaque. Without such an href, never invent a key.
    return demonstrated[0] if len(demonstrated) == 1 else ""


def _href_query_state_present(current_url: str, href: str) -> bool:
    """Whether the current route already contains every query pair demonstrated by a facet href."""
    current = urlparse(current_url)
    wanted = urlparse(href)
    if not current_url or not href or (current.path.rstrip("/") or "/") != (wanted.path.rstrip("/") or "/"):
        return False
    current_pairs = parse_qsl(current.query, keep_blank_values=True)
    wanted_pairs = parse_qsl(wanted.query, keep_blank_values=True)
    return bool(wanted_pairs) and all(pair in current_pairs for pair in wanted_pairs)


@dataclass
class NavigationStep:
    edge: dict[str, Any]
    action: str
    outcome: str
    latency_ms: float = 0.0
    exploratory: bool = False


@dataclass
class NavigationResult:
    status: str
    page: Page
    arrival: Arrival
    steps: list[NavigationStep] = field(default_factory=list)
    side_effects: list[str] = field(default_factory=list)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    view_observations: list[dict[str, Any]] = field(default_factory=list)
    suggested_action: dict[str, Any] | None = None
    interpreted_as: list[dict[str, Any]] = field(default_factory=list)
    matched_path: tuple[str, ...] | None = None


@dataclass
class NavigationWalk:
    """Mutable state for one bounded destination search."""

    deadline: float
    page: Page
    steps: list[NavigationStep] = field(default_factory=list)
    side_effects: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    semantic_arrival: Arrival | None = None
    active_scope: str = ""
    attempted: set[str] = field(default_factory=set)
    visited_counts: dict[str, int] = field(default_factory=dict)
    visited_attempted_sizes: dict[str, int] = field(default_factory=dict)
    last_edge: NavigationEdge | None = None
    discovered_edges: dict[tuple[str, str, str], NavigationEdge] = field(default_factory=dict)
    interpreted_as: list[dict[str, Any]] = field(default_factory=list)
    matched_path: tuple[str, ...] | None = None
    match_candidates: list[Any] = field(default_factory=list)


def edges_signature(edges: list[NavigationEdge]) -> str:
    return "|".join(
        f"{edge.canonical}:{edge.kind}:{edge.expanded}:{edge.selected}:{edge.href}" for edge in edges[:80]
    )


def state_signature(page: Page, edges: list[NavigationEdge]) -> str:
    edge_bits = edges_signature(edges)
    collections = "|".join(
        f"{c.id}:{c.coverage.get('state', 'loaded')}:{len(c.rows)}:{c.sort}:{c.filter}" for c in page.collections
    )
    return f"{page.url}\n{page.title}\n{edge_bits}\n{collections}"


def _path_query(url: str) -> str:
    parsed = urlparse(url)
    return (parsed.path.rstrip("/") or "/") + ("?" + parsed.query if parsed.query else "")


def _href_navigates_away(href: str, current_url: str) -> bool:
    if not href:
        return False
    resolved = urljoin(current_url, href)
    if urlparse(resolved).scheme == "javascript":
        return False
    current = urlparse(current_url)
    target = urlparse(resolved)
    current_route = (current.scheme, current.netloc, current.path.rstrip("/") or "/", current.query)
    target_route = (target.scheme, target.netloc, target.path.rstrip("/") or "/", target.query)
    return target_route != current_route


def _probably_native_menu_path(destination: Destination, page: Page) -> bool:
    """Whether an invisible desktop path is plausibly a menu-bar path rather than an outline path."""
    if destination.kind == "menu":
        return True
    first = canonical_label(destination.path[0]) if destination.path else ""
    title = canonical_label((page.title or "").split("::")[-1])
    standard = {"file", "edit", "view", "go", "window", "help", "navigate", "navigation", "history", "fixture"}
    return first in standard or bool(title and first == title)


@lru_cache(maxsize=4096)
def _href_path_segments(href: str) -> tuple[str, ...]:
    path = urlparse(href or "").path.strip("/")
    return tuple(re.sub(r"\.html?$", "", part, flags=re.I) for part in path.split("/") if part)


class DestinationNavigator:
    """A small, fail-closed local search executor shared by web, AX and UIA."""

    def __init__(
        self,
        *,
        extract: ExtractForState,
        adapter_for: AdapterForState,
        safety_policy: SafetyPolicy,
        allowed_schemes: set[str],
        ranker: EdgeRanker | None = None,
        dispatch_action: Callable[[SurfaceState, dict[str, Any], str | None], dict[str, Any]] | None = None,
    ) -> None:
        self.extract = extract
        self.adapter_for = adapter_for
        self.safety_policy = safety_policy
        self.allowed_schemes = set(allowed_schemes)
        self.ranker = ranker or RulesEdgeRanker()
        self.dispatch_action = dispatch_action or self._dispatch_action

    def _dispatch_action(self, state: SurfaceState, action: dict[str, Any], node_id: str | None) -> dict[str, Any]:
        state.image_revision = None
        state.image_frame = None
        state.mutations += 1
        return self.adapter_for(state).dispatch(state.id, action, node_id)

    def _eligible_edge(self, state: SurfaceState, edge: NavigationEdge) -> bool:
        if edge.href:
            scheme = urlparse(edge.href).scheme
            if scheme and scheme not in self.allowed_schemes:
                return False
        surface_kind = "web" if state.adapter == "web" else "desktop"
        rule = self.safety_policy.match(edge.label, surface_kind=surface_kind)
        if rule is None:
            return True
        # `order` is an imperative purchase verb in checkout controls, but a noun in immutable
        # admin/report navigation (`Order Count`, `Order History`). Those report nouns are places,
        # not dispatchable data mutations; every other safety match remains blocked.
        words = edge.canonical.split()
        report_noun = len(words) > 1 and words[0] == "order" and words[1] in {"count", "history", "report", "reports", "status"}
        return bool(rule.pattern == "order" and report_noun and edge.kind in {"link", "menu", "tab", "tree"})

    @staticmethod
    def _edge_key(edge: NavigationEdge) -> str:
        return f"{edge.kind}|{edge.canonical}|{edge.href}"

    def _action_for_edge(self, edge: NavigationEdge, *, final: bool, adapter: SurfaceAdapter) -> dict[str, Any]:
        if not final and adapter.capabilities.get("hover") and edge.kind == "menu":
            return {"op": "hover", "ref": edge.ref}
        if edge.expanded is False and adapter.capabilities.get("expand") and (not final or edge.kind == "tree"):
            return {"op": "expand", "ref": edge.ref, "expanded": True}
        if final and edge.kind in {"tab", "tree", "option"} and adapter.capabilities.get("select"):
            return {"op": "select", "ref": edge.ref}
        return {"op": "click", "ref": edge.ref}

    def _dispatch_edge(self, state: SurfaceState, edge: NavigationEdge, *, final: bool, action_override: dict[str, Any] | None = None) -> str:
        adapter = self.adapter_for(state)
        action = action_override or self._action_for_edge(edge, final=final, adapter=adapter)
        op = str(action["op"])
        if not adapter.capabilities.get(op):
            raise ServerError("unsupported", f"adapter {adapter.name} does not implement {op} for navigation")
        resolution = adapter.resolve(state.id, edge.node_id)
        if resolution is None or resolution.get("enabled") is False:
            raise ServerError("stale_ref", f"navigation edge {edge.label!r} is no longer enabled")
        if resolution.get("modal_owner") is False:
            raise ServerError("unsupported", f"navigation edge {edge.label!r} is outside the active modal owner")
        self.dispatch_action(state, action, edge.node_id)
        return op

    def _settled_page(self, state: SurfaceState, before_signature: str, *, require_content: bool = False) -> Page:
        latest = self.extract(state)
        started = time.monotonic()
        last_signature = state_signature(latest, navigation_edges(latest, state))
        adapter = self.adapter_for(state)
        adapter_settled = bool(getattr(adapter, "settled_after_dispatch", False))
        adapter_content_ready = getattr(adapter, "navigation_content_ready", None)

        def content_ready(page: Page, elapsed: float) -> bool:
            if callable(adapter_content_ready):
                return bool(adapter_content_ready(page, elapsed))
            populated_collection = any(collection.rows or collection.coverage.get("state") not in {"", "empty"} for collection in page.collections)
            return not require_content or bool(page.title and populated_collection) or elapsed >= 5.0

        def loading(page: Page) -> bool:
            return any(c.coverage.get("state") == "loading" for c in page.collections)

        if adapter_settled and not loading(latest) and content_ready(latest, 0.0):
            return latest

        def settled_or_changed() -> Page | None:
            nonlocal latest, last_signature
            elapsed = time.monotonic() - started
            if not adapter_settled and elapsed < 0.25:
                return None
            latest = self.extract(state)
            edges = navigation_edges(latest, state)
            signature = state_signature(latest, edges)
            if loading(latest):
                last_signature = signature
                return None
            changed = signature != before_signature
            if not changed:
                return latest if adapter_settled or elapsed >= 0.25 else None
            ready = content_ready(latest, elapsed)
            stable = adapter_settled or (signature == last_signature and elapsed >= 0.25)
            last_signature = signature
            return latest if ready and stable else None

        return wait_until(settled_or_changed, POST_DISPATCH_TIMEOUT_SECONDS, interval=0.1) or latest

    @staticmethod
    def _same_target_equivalent(group: list[RankedEdge]) -> bool:
        if len(group) < 2:
            return True
        first = group[0].edge
        for item in group[1:]:
            edge = item.edge
            same_route = bool(first.href and edge.href == first.href)
            tab_mirror = (
                {first.kind, edge.kind} != {first.kind}
                and {first.kind, edge.kind} <= {"tab", "link", "menu"}
                and first.parent_path == edge.parent_path
            )
            if not (same_route or tab_mirror):
                return False
        return True

    def _choose_edge(
        self,
        target: str,
        edges: list[NavigationEdge],
        path: tuple[str, ...],
        attempted: set[str],
        oracle: RelevanceOracle | None = None,
        revision: tuple[str, int] | None = None,
    ) -> tuple[RankedEdge | None, list[RankedEdge], list[RankedEdge]]:
        rank_kwargs = {"revision": revision} if type(self.ranker) is RulesEdgeRanker else {}
        unattempted = [item for item in self.ranker.rank(target, edges, path, **rank_kwargs) if self._edge_key(item.edge) not in attempted]
        suggestions = [item for item in unattempted if not item.dispatchable][:MAX_AMBIGUITY_CANDIDATES]
        ranked = [item for item in unattempted if item.dispatchable]
        if not ranked:
            return None, [], suggestions
        preferred = [item for item in ranked if oracle and oracle.edge(item.edge)]
        eligible = preferred or ranked
        best_score = eligible[0].score
        tied = [item for item in eligible if item.score == best_score]
        if len(tied) > 1 and not self._same_target_equivalent(tied):
            return None, tied[:MAX_AMBIGUITY_CANDIDATES], suggestions
        return eligible[0], [], suggestions

    @staticmethod
    def _discovery_key(edge: NavigationEdge) -> tuple[str, str, str]:
        return edge.kind, edge.canonical, edge.href

    def _record_discovered_edges(self, walk: NavigationWalk, edges: list[NavigationEdge]) -> None:
        for edge in edges:
            if edge.kind in {"menu", "tree", "tab"} or edge.href:
                walk.discovered_edges.setdefault(self._discovery_key(edge), edge)

    def _interpret_discovered_destination(self, destination: Destination, walk: NavigationWalk) -> Destination:
        entries = discover_paths(walk.discovered_edges.values())
        match, candidates = choose_path_match(destination.path, entries)
        walk.match_candidates = candidates[:MAX_AMBIGUITY_CANDIDATES]
        if match is None:
            return destination
        requested_canonical = tuple(canonical_label(part) for part in destination.path)
        matched_canonical = tuple(canonical_label(part) for part in match.path)
        if matched_canonical == requested_canonical:
            return destination
        if walk.matched_path != match.path:
            walk.interpreted_as.append({
                "field": "destination",
                "given": " > ".join(destination.path),
                "interpreted_as": " > ".join(match.path),
                "reason": f"unique {match.matched_by} match in the discovered navigation tree",
            })
            walk.matched_path = match.path
        return Destination(match.path, destination.kind, destination.raw)

    def _hidden_guide_edge(
        self,
        destination: Destination,
        page: Page,
        edges: list[NavigationEdge],
        state: SurfaceState,
    ) -> NavigationEdge | None:
        """Choose the deepest visible ancestor of a matching hidden-menu path.

        Hidden entries are evidence only. They never become dispatch targets; they tell the walk which
        visible menu trigger can reveal the next hierarchy level, avoiding breadth-first exploration of
        unrelated menus.
        """
        entries = discover_paths(observable_navigation_edges(page, state))
        match, _candidates = choose_path_match(destination.path, entries)
        if match is None:
            return None
        visible_by_canonical: dict[str, list[NavigationEdge]] = {}
        for edge in edges:
            visible_by_canonical.setdefault(edge.canonical, []).append(edge)
        for part in reversed(match.path[:-1]):
            visible = visible_by_canonical.get(canonical_label(part)) or []
            if visible:
                return visible[0]
        return None

    def _exploration_edges(self, edges: list[NavigationEdge], attempted: set[str], page: Page, destination: Destination) -> list[NavigationEdge]:
        """Visible structural parents eligible for reversible discovery, shallow and relevant first."""
        out = []
        current_place = canonical_label((page.title or "").split("/")[0].split("|")[0])
        for position, edge in enumerate(edges):
            if self._edge_key(edge) in attempted:
                continue
            if edge.canonical and edge.canonical == current_place:
                continue
            if edge.expanded is False or edge.kind in {"menu", "tab", "tree"}:
                out.append((position, edge))
            elif edge.kind == "link" and edge.label.isupper() and len(edge.canonical.split()) <= 4:
                # Magento-style admin top-level menus are links whose flyout is only exposed after activation.
                out.append((position, edge))
        wanted_tokens = set().union(*(canonical_label(part).split() for part in destination.path)) if destination.path else set()

        def order(pair: tuple[int, NavigationEdge]) -> tuple[int, int, int]:
            position, edge = pair
            overlap = bool(wanted_tokens & set(edge.canonical.split()))
            depth = len([part for part in urlparse(edge.href).path.split("/") if part])
            return (0 if overlap else 1, depth, position)

        return [edge for _position, edge in sorted(out, key=order)]

    @staticmethod
    def _href_has_parent(edge: NavigationEdge, parent_prefixes: frozenset[tuple[str, ...]]) -> bool:
        child = _href_path_segments(edge.href)
        return any(prefix and len(prefix) < len(child) and child[: len(prefix)] == prefix for prefix in parent_prefixes)

    def _target_segment(self, destination: Destination, edges: list[NavigationEdge]) -> str:
        # Prefer the deepest currently visible matching path component. For a scoped leaf, an identical
        # label under the wrong parent is not a match: `Archive > Receipts` must not consume Inbox Receipts.
        for index in range(len(destination.path) - 1, -1, -1):
            segment = destination.path[index]
            canonical = canonical_label(segment)
            if index == len(destination.path) - 1 and len(destination.path) > 1:
                parent = canonical_label(destination.path[-2])
                parent_visible = any(edge.canonical == parent for edge in edges)
                parent_prefixes = frozenset(
                    _href_path_segments(edge.href)
                    for edge in edges
                    if edge.canonical == parent and edge.href
                )
                if any(
                    edge.canonical == canonical and (
                        parent in {canonical_label(part) for part in edge.parent_path}
                        or (not edge.parent_path and parent_visible)
                        or self._href_has_parent(edge, parent_prefixes)
                    )
                    for edge in edges
                ):
                    return segment
                continue
            if any(edge.canonical == canonical for edge in edges):
                return segment
        return destination.path[0]

    def _dispatch_menu_fallback(self, state: SurfaceState, destination: Destination) -> tuple[bool, str]:
        adapter = self.adapter_for(state)
        if not adapter.capabilities.get("menu") or destination.kind not in {"menu", "auto"}:
            return False, "native menu fallback is unavailable"
        if len(destination.path) < 2 or state.adapter == "web":
            return False, "not an explicit native menu path"
        classification = classify_menu_path(destination.path)
        if classification != "navigation":
            return False, (
                f"menu path is {classification}, not verified navigation; "
                "use act({'op':'menu','path':[...]}) so SafetyPolicy governs the command"
            )
        try:
            self.dispatch_action(state, {"op": "menu", "path": list(destination.path)}, None)
        except AdapterError as exc:
            return False, exc.detail
        return True, "navigation-classified menu path dispatched"

    def _semantic_model_arrival(
        self,
        page: Page,
        destination: Destination,
        edge: NavigationEdge,
        ranked: RankedEdge,
        after_edges: list[NavigationEdge],
    ) -> Arrival | None:
        """Verify a nonliteral model match only when leaf state evidence is independently visible.

        The Ettin ranker supplies semantic equivalence; it never supplies arrival by itself. This
        verifier requires a leaf edge (no visible children scoped beneath it) plus either exact
        visible-edge route equality on web or selected state in the settled native hierarchy.
        """
        if not ranked.reason.startswith("ettin") or edge.canonical == destination.canonical_final:
            return None
        lexical_anchor = bool(set(destination.canonical_final.split()) & set(edge.canonical.split()))
        if ranked.score < 0 and not lexical_anchor:
            return None
        edge_key = canonical_label(edge.label)
        has_visible_child = any(
            edge_key and edge_key in {canonical_label(part) for part in other.parent_path}
            for other in after_edges
            if other.node_id != edge.node_id
        )
        if has_visible_child or edge.expanded is True:
            return None
        settled = next((item for item in after_edges if item.node_id == edge.node_id), None)
        route_verified = bool(edge.href and route_matches(page.url, edge.href))
        selection_verified = bool(settled and settled.selected is True)
        if not (route_verified or selection_verified):
            return None
        base = verify_destination(page, destination, after_edges, edge)
        evidence = "model semantic match plus " + ("visible-edge route" if route_verified else "settled selection")
        return Arrival(True, True, evidence, base.observed)

    # Native menu-bar destinations are invisible in the window snapshot. When no path segment matches any
    # visible edge on a desktop surface, dispatch the explicit menu path first rather than wandering the
    # window's tree/outline exploration space.
    def _menu_first_applies(
        self,
        state: SurfaceState,
        destination: Destination,
        page: Page,
        initial_edges: list[NavigationEdge],
    ) -> bool:
        segment_canonicals = {canonical_label(segment) for segment in destination.path}
        return (
            len(destination.path) > 1
            and state.adapter != "web"
            and destination.kind in {"menu", "auto"}
            and bool(self.adapter_for(state).capabilities.get("menu"))
            and not any(edge.canonical in segment_canonicals for edge in initial_edges)
            and _probably_native_menu_path(destination, page)
        )

    def _initial_menu_step(
        self,
        state: SurfaceState,
        destination: Destination,
        walk: NavigationWalk,
        initial_edges: list[NavigationEdge],
    ) -> NavigationResult | None:
        if not self._menu_first_applies(state, destination, walk.page, initial_edges):
            return None
        classification = classify_menu_path(destination.path)
        if classification != "navigation":
            detail = (
                f"menu path is {classification}, not verified navigation; "
                "use act({'op':'menu','path':[...]}) so SafetyPolicy governs the command"
            )
            arrival = verify_destination(walk.page, destination, initial_edges, None)
            return NavigationResult("unsupported", walk.page, arrival, walk.steps, walk.side_effects, walk.candidates, [detail])
        before_fp = fingerprint_page(walk.page)
        dispatched, detail = self._dispatch_menu_fallback(state, destination)
        if not dispatched:
            walk.failures.append(detail)
            return None
        before_signature = state_signature(walk.page, navigation_edges(walk.page, state))
        walk.page = self._settled_page(state, before_signature)
        changed = fingerprint_page(walk.page) != before_fp
        walk.steps.append(NavigationStep(
            {"label": " > ".join(destination.path), "kind": "menu"}, "menu", "changed" if changed else "no visible change",
        ))
        # A changed window is never arrival evidence for a menu destination. Continue through
        # verify_destination(); if no destination identity marker appears, the result stays
        # partial/unsupported rather than claiming success.
        if not changed:
            walk.failures.append("navigation-classified menu dispatch produced no observable change")
        return None

    @staticmethod
    def _ranking_edges(edges: list[NavigationEdge], active_scope: str) -> list[NavigationEdge]:
        if not active_scope:
            return edges
        scoped = [
            edge for edge in edges
            if active_scope in {canonical_label(part) for part in edge.parent_path}
        ]
        return scoped or edges

    def _record_hop_effects(
        self,
        destination: Destination,
        walk: NavigationWalk,
        edge: NavigationEdge,
        chosen: RankedEdge | None,
        before_url: str,
        before_title: str,
        changed: bool,
        after_edges: list[NavigationEdge],
    ) -> None:
        walk.last_edge = edge if changed else None
        edge_key = canonical_label(edge.label)
        if any(edge_key in {canonical_label(part) for part in other.parent_path} for other in after_edges if other.node_id != edge.node_id):
            walk.active_scope = edge_key
        if chosen is not None:
            walk.semantic_arrival = self._semantic_model_arrival(walk.page, destination, edge, chosen, after_edges)
        if walk.semantic_arrival is not None:
            return
        if walk.page.url != before_url:
            walk.side_effects.append(f"url changed to {walk.page.url}")
        if walk.page.title != before_title:
            walk.side_effects.append(f"title changed to {walk.page.title}")

    def _execute_hop(
        self,
        state: SurfaceState,
        destination: Destination,
        walk: NavigationWalk,
        edge: NavigationEdge,
        final: bool,
        chosen: RankedEdge | None,
        signature: str,
        hop_started: float,
    ) -> None:
        before_url = walk.page.url
        before_title = walk.page.title
        before_edges = [item for item in navigation_edges(walk.page, state) if self._eligible_edge(state, item)]
        before_edge_signature = edges_signature(before_edges)
        try:
            op = self._dispatch_edge(state, edge, final=final)
        except (AdapterError, ServerError) as exc:
            detail = exc.detail if hasattr(exc, "detail") else str(exc)
            walk.failures.append(f"{edge.label}: {detail}")
            return
        walk.page = self._settled_page(state, signature, require_content=bool(op in {"click", "select"} and _href_navigates_away(edge.href, before_url)))
        after_edges = [edge for edge in navigation_edges(walk.page, state) if self._eligible_edge(state, edge)]
        self._record_discovered_edges(walk, after_edges)
        changed = state_signature(walk.page, after_edges) != signature
        outcome = "changed" if changed else "no visible change"
        walk.steps.append(NavigationStep(edge_public(edge), op, outcome, round((time.perf_counter() - hop_started) * 1000, 3), exploratory=chosen is None))
        self._record_hop_effects(destination, walk, edge, chosen, before_url, before_title, changed, after_edges)

        # Some click-driven menus use a link as their parent trigger. Trying hover first preserves
        # hover-menu hierarchy, but a no-op hover must not strand paths that previously clicked the
        # visible parent. Fall back to the same visible edge rather than guessing a URL.
        if op == "hover" and edges_signature(after_edges) == before_edge_signature and self.adapter_for(state).capabilities.get("click"):
            click_started = time.perf_counter()
            before_click_url = walk.page.url
            before_click_title = walk.page.title
            click_signature = state_signature(walk.page, after_edges)
            try:
                click_op = self._dispatch_edge(state, edge, final=final, action_override={"op": "click", "ref": edge.ref})
            except (AdapterError, ServerError) as exc:
                detail = exc.detail if hasattr(exc, "detail") else str(exc)
                walk.failures.append(f"{edge.label}: {detail}")
                return
            walk.page = self._settled_page(state, click_signature, require_content=bool(_href_navigates_away(edge.href, before_click_url)))
            click_edges = [edge for edge in navigation_edges(walk.page, state) if self._eligible_edge(state, edge)]
            self._record_discovered_edges(walk, click_edges)
            click_changed = state_signature(walk.page, click_edges) != click_signature
            walk.steps.append(NavigationStep(
                edge_public(edge), click_op, "changed" if click_changed else "no visible change",
                round((time.perf_counter() - click_started) * 1000, 3), exploratory=chosen is None,
            ))
            self._record_hop_effects(destination, walk, edge, chosen, before_click_url, before_click_title, click_changed, click_edges)

    @staticmethod
    def _loop_count(walk: NavigationWalk, signature: str) -> int:
        attempted_size = len(walk.attempted)
        if walk.visited_attempted_sizes.get(signature) == attempted_size:
            count = walk.visited_counts.get(signature, 0) + 1
        else:
            count = 1
            walk.visited_attempted_sizes[signature] = attempted_size
        walk.visited_counts[signature] = count
        return count

    def _ambiguous_result(self, walk: NavigationWalk, arrival: Arrival, ambiguous: list[RankedEdge]) -> NavigationResult:
        path_candidates = self._path_candidates(walk.match_candidates)
        merged = []
        for candidate in path_candidates:
            edge = next(
                (item.edge for item in ambiguous if item.edge.label == candidate["label"] and item.edge.href == candidate.get("href", "")),
                None,
            )
            merged.append({**(edge_public(edge) if edge is not None else {"label": candidate["label"]}), **candidate})
        walk.candidates = merged or [edge_public(item.edge) for item in ambiguous]
        walk.failures.append("ambiguous destination candidates")
        return NavigationResult(
            "ambiguous", walk.page, arrival, walk.steps, walk.side_effects, walk.candidates, walk.failures,
            interpreted_as=walk.interpreted_as, matched_path=walk.matched_path,
        )

    def _walk_hops(self, state: SurfaceState, destination: Destination, walk: NavigationWalk) -> NavigationResult | None:
        while len(walk.steps) < MAX_OPEN_HOPS and time.monotonic() < walk.deadline:
            edges = [edge for edge in navigation_edges(walk.page, state) if self._eligible_edge(state, edge)]
            self._record_discovered_edges(walk, edges)
            effective_destination = self._interpret_discovered_destination(destination, walk)
            signature = state_signature(walk.page, edges)
            arrival = verify_destination(walk.page, effective_destination, edges, walk.last_edge)
            if arrival.arrived:
                break
            if self._loop_count(walk, signature) >= 4:
                walk.failures.append("loop protection stopped after repeated visits to one navigation state")
                break
            hop_started = time.perf_counter()
            ranking_edges = self._ranking_edges(edges, walk.active_scope)
            target = self._target_segment(effective_destination, ranking_edges)
            final_target = effective_destination.final if canonical_label(target) == effective_destination.canonical_final else target
            revision = (state.id, state.revision) if type(self.ranker) is RulesEdgeRanker else None
            oracle = state.relevance_oracle.for_page(walk.page) if state.relevance_oracle else None
            chosen, ambiguous, suggestions = self._choose_edge(
                final_target, ranking_edges, effective_destination.path, walk.attempted, oracle, revision=revision,
            )
            if ambiguous:
                return self._ambiguous_result(walk, arrival, ambiguous)
            if chosen is None:
                guided = self._hidden_guide_edge(effective_destination, walk.page, edges, state)
                exploration = [guided] if guided is not None and self._edge_key(guided) not in walk.attempted else []
                if not exploration:
                    exploration = self._exploration_edges(edges, walk.attempted, walk.page, effective_destination)
                if oracle:
                    query = " ".join(effective_destination.path)
                    exploration.sort(key=lambda edge: not oracle.edge(edge, query=query))
                if not exploration:
                    visible_matches = [edge for edge in edges if canonical_label(effective_destination.final) in edge.canonical]
                    candidate_edges = visible_matches or [item.edge for item in suggestions]
                    walk.candidates = [edge_public(edge) for edge in candidate_edges[:MAX_AMBIGUITY_CANDIDATES]]
                    walk.failures.append("no visible safe navigation edge reaches the destination")
                    break
                edge = exploration[0]
                final = False
            else:
                edge = chosen.edge
                final = canonical_label(edge.canonical) == effective_destination.canonical_final
            walk.attempted.add(self._edge_key(edge))
            self._execute_hop(state, effective_destination, walk, edge, final, chosen, signature, hop_started)
            if walk.semantic_arrival is not None:
                break
        return None

    @staticmethod
    def _path_candidates(matches: list[Any]) -> list[dict[str, Any]]:
        return [
            {
                "path": list(match.path),
                "openable": " > ".join(match.path),
                "label": match.edge.label,
                **({"href": match.edge.href} if match.edge.href else {}),
                "score": match.score,
                "matched_by": match.matched_by,
            }
            for match in matches[:MAX_AMBIGUITY_CANDIDATES]
        ]

    def _walk_result(self, destination: Destination, walk: NavigationWalk, edges: list[NavigationEdge]) -> NavigationResult:
        effective_destination = self._interpret_discovered_destination(destination, walk)
        arrival = walk.semantic_arrival or verify_destination(walk.page, effective_destination, edges, walk.last_edge)
        status = "arrived" if arrival.arrived else "partial" if arrival.partial or walk.steps else "unsupported"
        path_candidates = self._path_candidates(walk.match_candidates)
        if path_candidates and not arrival.arrived:
            walk.candidates = [*path_candidates, *walk.candidates][:MAX_AMBIGUITY_CANDIDATES]
        if not walk.candidates and not arrival.arrived:
            entries = discover_paths(walk.discovered_edges.values())
            nearest = nearest_path_matches(destination.path, entries)
            walk.candidates = self._path_candidates(nearest)
        return NavigationResult(
            status, walk.page, arrival, walk.steps, walk.side_effects, walk.candidates, walk.failures,
            interpreted_as=walk.interpreted_as, matched_path=walk.matched_path,
        )


    # Explicit native menu paths are menu-bar destinations even though menu-bar children are not present
    # in the window snapshot. The fallback is bounded, but a mere fingerprint change is not arrival;
    # verification still has to find the requested window/view/pane identity in the settled state.
    def _menu_fallback_result(
        self,
        state: SurfaceState,
        destination: Destination,
        result: NavigationResult,
        walk: NavigationWalk,
    ) -> NavigationResult:
        if result.arrival.arrived or len(destination.path) <= 1 or result.steps or not _probably_native_menu_path(destination, result.page):
            return result
        dispatched, detail = self._dispatch_menu_fallback(state, destination)
        if not dispatched:
            result.failures.append(detail)
            result.status = "unsupported"
            return result
        before_fp = fingerprint_page(result.page)
        result.page = self._settled_page(state, state_signature(result.page, navigation_edges(result.page, state)))
        changed = fingerprint_page(result.page) != before_fp
        result.steps.append(NavigationStep({"label": " > ".join(destination.path), "kind": "menu"}, "menu", "changed" if changed else "no visible change"))
        edges = navigation_edges(result.page, state)
        result.arrival = verify_destination(result.page, destination, edges, walk.last_edge)
        result.status = "arrived" if result.arrival.arrived else "partial" if changed else "unsupported"
        return result

    def navigate(self, state: SurfaceState, destination: Destination, view: ViewRequest) -> NavigationResult:
        walk = NavigationWalk(time.monotonic() + OPEN_DEADLINE_SECONDS, self.extract(state))
        initial_edges = [edge for edge in navigation_edges(walk.page, state) if self._eligible_edge(state, edge)]
        menu_result = self._initial_menu_step(state, destination, walk, initial_edges)
        if menu_result is not None:
            return menu_result
        hop_result = self._walk_hops(state, destination, walk)
        if hop_result is not None:
            return hop_result
        edges = navigation_edges(walk.page, state)
        result = self._walk_result(destination, walk, edges)
        result = self._menu_fallback_result(state, destination, result, walk)
        if view.sort or view.filters:
            result = self.apply_view(state, result, view, walk.deadline, destination)
        return result

    # ---- visible view controls -----------------------------------------------------

    def _select_controls(self, page: Page, state: SurfaceState) -> list[tuple[Any, dict[str, Any]]]:
        controls = []
        adapter = self.adapter_for(state)
        for element in page.elements:
            if element.role != "combobox" or not element.node_id or not element.enabled:
                continue
            resolution = adapter.resolve(state.id, element.node_id) or {}
            controls.append((element, resolution))
        return controls

    @staticmethod
    def _control_label(element: Any) -> str:
        return canonical_label(f"{element.text} {element.context}")

    def _apply_sort(self, state: SurfaceState, page: Page, sort: SortRequest) -> tuple[Page, dict[str, Any]]:
        adapter = self.adapter_for(state)
        field = canonical_label(sort.field)
        observations: dict[str, Any] = {"field": sort.field, "direction": sort.direction, "satisfied": False, "actions": []}
        select = None
        resolution: dict[str, Any] = {}
        for element, candidate in self._select_controls(page, state):
            if "sort" in self._control_label(element):
                select, resolution = element, candidate
                break
        if select is None:
            observations["error"] = "no visible sort select control"
            return page, observations
        options = resolution.get("options") or []
        option = next((item for item in options if canonical_label(item.get("label", "")) == field), None)
        if option is None:
            observations["error"] = f"sort field {sort.field!r} is not an available visible option"
            observations["available_values"] = [item.get("label") for item in options[:12]]
            return page, observations
        selected = resolution.get("selected_option") or resolution.get("value")
        if canonical_label(str(selected or "")) != field and canonical_label(str(option.get("label") or "")) != canonical_label(str(selected or "")):
            action = {"op": "select_option", "values": [str(option.get("label") or option.get("value"))]}
            if not adapter.capabilities.get("select_option"):
                observations["error"] = f"adapter {adapter.name} cannot select a sort field"
                return page, observations
            self.dispatch_action(state, action, select.node_id)
            observations["actions"].append(f"selected sort field {option.get('label')}")
            page = self._settled_page(state, state_signature(page, navigation_edges(page, state)))

        edges = navigation_edges(page, state)
        direction_edge = next((edge for edge in edges if "direction" in edge.canonical), None)
        current_direction = ""
        if direction_edge:
            if "set descending direction" in direction_edge.canonical:
                current_direction = "asc"
            elif "set ascending direction" in direction_edge.canonical:
                current_direction = "desc"
        if direction_edge and current_direction and current_direction != sort.direction:
            self._dispatch_edge(state, direction_edge, final=True)
            observations["actions"].append(f"changed sort direction to {sort.direction}")
            page = self._settled_page(state, state_signature(page, navigation_edges(page, state)))
            edges = navigation_edges(page, state)
            direction_edge = next((edge for edge in edges if "direction" in edge.canonical), direction_edge)
        elif not direction_edge:
            observations["error"] = "no visible sort-direction control"
            return page, observations

        # Deterministic verification: control readback plus the direction control's inverse-action label.
        # Sort selection may reload the document, so never verify through the pre-dispatch node id.
        fresh_controls = self._select_controls(page, state)
        fresh = next(((element, candidate) for element, candidate in fresh_controls if "sort" in self._control_label(element)), None)
        if fresh is not None:
            select, select_resolution = fresh
        else:
            select_resolution = adapter.resolve(state.id, select.node_id) if select.node_id else None
        fresh_options = (select_resolution or {}).get("options") or options
        selected_label = canonical_label(str((select_resolution or {}).get("selected_option") or (select_resolution or {}).get("value") or ""))
        field_ok = selected_label == field or any(canonical_label(item.get("label", "")) == selected_label and canonical_label(item.get("label", "")) == field for item in fresh_options)
        inverse = "set ascending direction" if sort.direction == "desc" else "set descending direction"
        direction_ok = direction_edge is not None and inverse in direction_edge.canonical
        collection_ok = any(field in canonical_label(collection.sort) and sort.direction[:4] in canonical_label(collection.sort) for collection in page.collections)
        observations.update({
            "observed_field": (select_resolution or {}).get("selected_option") or (select_resolution or {}).get("value"),
            "observed_direction_control": direction_edge.label if direction_edge else "",
            "satisfied": bool(field_ok and (direction_ok or collection_ok)),
        })
        if not observations["satisfied"] and "error" not in observations:
            observations["error"] = "sort control state did not verify"
        return page, observations

    @staticmethod
    def _filter_observation(filter_request: FilterRequest) -> dict[str, Any]:
        return {
            "field": filter_request.field,
            "operator": filter_request.operator,
            "value": filter_request.value,
            "satisfied": False,
            "actions": [],
        }

    def _range_edges(
        self,
        state: SurfaceState,
        page: Page,
        edges: list[NavigationEdge],
        field: str,
    ) -> tuple[list[NavigationEdge], list[tuple[NavigationEdge, tuple[float | None, float | None]]], str]:
        field_edges = [
            edge for edge in edges
            if field and (field in canonical_label(" ".join(edge.parent_path)) or edge.canonical.startswith(field))
        ]
        field_edges.extend(_range_collection_edges(page, state, field))
        seen_nodes = {edge.node_id for edge in field_edges}
        for control in discover_filter_controls(page, state):
            if control.mechanism != "facet_control" or control.node_id in seen_nodes:
                continue
            if not (_range_bounds(control.label) is not None and (field in canonical_label(control.field_label) or canonical_label(control.label).startswith(field))):
                continue
            field_edges.append(NavigationEdge(
                element_id=control.element.id,
                node_id=control.node_id,
                label=control.label,
                canonical=canonical_label(control.label),
                role=control.element.role,
                tag=control.element.tag.casefold(),
                parent_path=(control.field_label,) if control.field_label else (),
                href=control.href,
                selected=control.selected,
                kind="link" if control.element.role == "link" else control.element.role,
                ref=control.ref,
            ))
            seen_nodes.add(control.node_id)
        ranged = [(edge, _range_bounds(f"{edge.label} {urlparse(edge.href).query}")) for edge in field_edges]
        ranged = [(edge, actual) for edge, actual in ranged if actual is not None]
        return field_edges, ranged, _range_key(field_edges, field)

    def _select_range_facet(
        self,
        state: SurfaceState,
        page: Page,
        edge: NavigationEdge,
        key: str,
        operator: str,
        bounds: tuple[float | None, float | None],
        filter_request: FilterRequest,
        observation: dict[str, Any],
    ) -> tuple[Page, dict[str, Any]]:
        before = page
        edge_query = dict(parse_qsl(urlparse(edge.href).query, keep_blank_values=True))
        edge_wire_bounds = _range_bounds(edge_query.get(key, ""))
        already_active = edge.selected is True or bool(active_filter_match(page, filter_request))
        if not already_active:
            self._dispatch_edge(state, edge, final=True)
            observation["actions"].append(f"selected range facet {edge.label}")
            page = self._settled_page(state, state_signature(before, navigation_edges(before, state)))
            page = self._await_range_filter_evidence(state, page, edge, key, operator, bounds, filter_request)
        edges = navigation_edges(page, state)
        query = dict(parse_qsl(urlparse(page.url).query, keep_blank_values=True))
        actual_wire_bounds = _range_bounds(query.get(key, "")) if key else None
        selected = any(item.canonical == edge.canonical and item.selected is True for item in edges)
        route_ok = bool(
            edge_wire_bounds is not None and actual_wire_bounds is not None
            and _same_range(edge_wire_bounds, actual_wire_bounds)
        )
        filter_text = " ".join(collection.filter for collection in page.collections)
        text_range = _range_bounds(filter_text)
        active_entry = active_filter_match(page, filter_request)
        row_evidence = _range_row_evidence(page, canonical_label(filter_request.field), operator, bounds)
        collection_evidence = collection_filter_evidence(before, page, filter_request)
        mechanism_ok = bool(selected or route_ok or active_entry or (text_range is not None and _range_matches(operator, bounds, text_range)))
        row_contradicted = bool(row_evidence.get("rows_checked") and row_evidence.get("rows_outside"))
        rows_ok = bool(
            row_evidence.get("ok") or collection_evidence.get("consistent")
            or (collection_evidence.get("changed") and not row_contradicted)
        )
        combined_evidence = {
            **collection_evidence,
            "contradicted": bool(collection_evidence.get("contradicted") or row_contradicted),
            "rows": row_evidence,
        }
        observation["observed"] = {"range": edge.label, "url": page.url, "rows": row_evidence}
        observation["satisfied"] = bool(
            (already_active and active_filter_result_effect(active_entry, combined_evidence)) or (mechanism_ok and rows_ok)
        )
        observation["outcome"] = "applied" if observation["satisfied"] else (
            "ambiguous" if observation["actions"] or already_active or mechanism_ok else "not_applied"
        )
        observation["evidence"] = {
            "mechanism": "facet_control",
            "already_active": already_active,
            "active_filter": active_entry,
            "collection": combined_evidence,
            "url": page.url,
            "control": {"ref": edge.ref, "label": edge.label, "selected": selected},
        }
        if not observation["satisfied"]:
            if not mechanism_ok:
                observation["error"] = "range filter state did not verify"
            else:
                observation["error"] = f"range control was activated but visible rows did not verify the bound: {row_evidence.get('reason', 'no row evidence')}"
        return page, observation

    def _await_range_filter_evidence(
        self,
        state: SurfaceState,
        page: Page,
        edge: NavigationEdge,
        key: str,
        operator: str,
        bounds: tuple[float | None, float | None],
        filter_request: FilterRequest,
        timeout: float = 1.4,
    ) -> Page:
        """Give asynchronous range facets a bounded chance to finish row re-rendering."""
        deadline = time.monotonic() + timeout
        latest = page
        while time.monotonic() < deadline:
            rows = _range_row_evidence(latest, canonical_label(filter_request.field), operator, bounds)
            if rows.get("ok"):
                edges = navigation_edges(latest, state)
                query = dict(parse_qsl(urlparse(latest.url).query, keep_blank_values=True))
                actual = _range_bounds(query.get(key, "")) if key else None
                selected = any(item.canonical == edge.canonical and item.selected is True for item in edges)
                filter_text = " ".join(collection.filter for collection in latest.collections)
                text_range = _range_bounds(filter_text)
                mechanism = bool(
                    selected or active_filter_match(latest, filter_request)
                    or (actual is not None and _range_matches(operator, bounds, actual))
                    or (text_range is not None and _range_matches(operator, bounds, text_range))
                )
                if mechanism:
                    return latest
            time.sleep(0.1)
            latest = self.extract(state)
        return latest

    def _open_range_parameter(
        self,
        state: SurfaceState,
        page: Page,
        key: str,
        operator: str,
        bounds: tuple[float | None, float | None],
        ranged: list[tuple[NavigationEdge, tuple[float | None, float | None]]],
        field_edges: list[NavigationEdge],
        field: str,
        filter_request: FilterRequest,
        observation: dict[str, Any],
    ) -> tuple[Page, dict[str, Any]]:
        url_bounds = bounds
        if operator in {"lt", "le"}:
            lower_values = [actual[0] for _edge, actual in ranged if actual[0] is not None]
            if lower_values and min(lower_values) == 0:
                url_bounds = (0.0, bounds[1])
        exact_bounds = _exact_url_bounds(operator, url_bounds, field_edges, key)
        current_query = dict(parse_qsl(urlparse(page.url).query, keep_blank_values=True))
        current_bounds = _range_bounds(current_query.get(key, ""))
        if operator in {"lt", "le"} and current_bounds and current_bounds[0] is not None:
            exact_bounds = (current_bounds[0], exact_bounds[1])
        target_url = _range_url(page.url, key, operator, exact_bounds)
        before = page
        self.adapter_for(state).open(target_url, "current")
        observation["actions"].append(f"opened range parameter {key}")
        page = self._settled_page(state, state_signature(page, navigation_edges(page, state)), require_content=True)
        observation = self._verify_range_parameter(before, page, key, operator, bounds, exact_bounds, field, observation, filter_request)
        if not observation.get("satisfied"):
            observation["available_values"] = [edge.label for edge in field_edges][:8]
        return page, observation

    @staticmethod
    def _verify_range_parameter(
        before: Page,
        page: Page,
        key: str,
        operator: str,
        bounds: tuple[float | None, float | None],
        exact_bounds: tuple[float | None, float | None],
        field: str,
        observation: dict[str, Any],
        filter_request: FilterRequest,
    ) -> dict[str, Any]:
        query = dict(parse_qsl(urlparse(page.url).query, keep_blank_values=True))
        actual = _range_bounds(query.get(key, ""))
        row_evidence = _range_row_evidence(page, field, operator, bounds)
        observation["observed"] = {"parameter": key, "value": query.get(key, ""), "url": page.url, "rows": row_evidence}
        if exact_bounds != bounds:
            observation["observed"]["requested_bounds"] = list(bounds)
            observation["observed"]["url_bounds"] = list(exact_bounds)
        route_ok = bool(actual is not None and _range_matches(operator, exact_bounds, actual))
        collection_evidence = collection_filter_evidence(before, page, filter_request)
        row_contradicted = bool(row_evidence.get("rows_checked") and row_evidence.get("rows_outside"))
        rows_ok = bool(
            row_evidence.get("ok") or collection_evidence.get("consistent")
            or (collection_evidence.get("changed") and not row_contradicted)
        )
        active_entry = active_filter_match(page, filter_request)
        combined_evidence = {
            **collection_evidence,
            "contradicted": bool(collection_evidence.get("contradicted") or row_contradicted),
            "rows_ok": rows_ok,
            "rows": row_evidence,
        }
        observation["satisfied"] = bool(route_ok and rows_ok)
        observation["outcome"] = "applied" if observation["satisfied"] else ("ambiguous" if route_ok else "not_applied")
        observation["evidence"] = {
            "mechanism": "url_parameter",
            "already_active": False,
            "active_filter": active_entry,
            "collection": combined_evidence,
            "url": page.url,
        }
        if not observation["satisfied"]:
            if not route_ok:
                observation["error"] = "range URL parameter did not verify"
            else:
                observation["error"] = f"range URL parameter was present but visible rows did not verify the bound: {row_evidence.get('reason', 'no row evidence')}"
        return observation

    def _apply_range_filter(
        self,
        state: SurfaceState,
        page: Page,
        filter_request: FilterRequest,
        operator: str,
        edges: list[NavigationEdge],
        observation: dict[str, Any],
    ) -> tuple[Page, dict[str, Any]]:
        field = canonical_label(filter_request.field)
        bounds = _requested_bounds(operator, filter_request.value)
        if bounds == (None, None):
            observation["error"] = f"numeric range filter {filter_request.field!r} needs a numeric value"
            return page, observation
        field_edges, ranged, key = self._range_edges(state, page, edges, field)
        active_entry = active_filter_match(page, filter_request)
        if active_entry:
            # An active range label is state, not an invitation to click its control again. Row
            # contradiction vetoes confirmation; absent row columns do not invalidate the site's label.
            row_evidence = _range_row_evidence(page, field, operator, bounds)
            collection_evidence = collection_filter_evidence(page, page, filter_request)
            row_contradicted = bool(row_evidence.get("rows_checked") and row_evidence.get("rows_outside"))
            combined_evidence = {
                **collection_evidence,
                "contradicted": bool(collection_evidence.get("contradicted") or row_contradicted),
                "rows": row_evidence,
            }
            verified = active_filter_result_effect(active_entry, combined_evidence)
            observation["observed"] = {"active_filter": active_entry, "url": page.url, "rows": row_evidence}
            observation["satisfied"] = verified
            observation["outcome"] = "applied" if verified else "ambiguous"
            observation["evidence"] = {
                "mechanism": "active_filter",
                "already_active": True,
                "active_filter": active_entry,
                "collection": combined_evidence,
                "url": page.url,
            }
            if not verified:
                observation["error"] = f"active range filter was present but visible rows contradicted the bound: {row_evidence.get('reason', 'row evidence inconsistent')}"
            return page, observation
        if key:
            current_query = dict(parse_qsl(urlparse(page.url).query, keep_blank_values=True))
            current_bounds = _range_bounds(current_query.get(key, ""))
            current_rows = _range_row_evidence(page, field, operator, bounds)
            if current_bounds is not None and _range_matches(operator, bounds, current_bounds) and current_rows.get("ok"):
                observation["observed"] = {"parameter": key, "value": current_query.get(key, ""), "url": page.url, "rows": current_rows}
                observation["satisfied"] = True
                observation["outcome"] = "applied"
                observation["evidence"] = {
                    "mechanism": "url_parameter",
                    "already_active": True,
                    "active_filter": active_filter_match(page, filter_request),
                    "collection": {"consistent": True, "rows": current_rows},
                    "url": page.url,
                }
                return page, observation
        available_ranges = [actual for _edge, actual in ranged]
        matches = [(edge, actual) for edge, actual in ranged if _facet_matches_exactly(operator, bounds, actual, available_ranges)]
        if matches:
            edge, _actual = matches[0]
            return self._select_range_facet(state, page, edge, key, operator, bounds, filter_request, observation)
        if ranged and key and state.adapter == "web":
            return self._open_range_parameter(state, page, key, operator, bounds, ranged, field_edges, field, filter_request, observation)
        observation["error"] = f"no visible range facet or range URL parameter for {filter_request.field!r}"
        observation["available_values"] = [edge.label for edge in field_edges][:8] or [edge.label for edge in edges if _range_bounds(edge.label) is not None][:8]
        return page, observation

    def _control_resolution(self, state: SurfaceState, control: Any) -> dict[str, Any]:
        if not control.node_id:
            return {}
        try:
            return self.adapter_for(state).resolve(state.id, control.node_id) or {}
        except (AdapterError, ServerError):
            return {}

    @staticmethod
    def _control_readback(control: Any, resolution: dict[str, Any]) -> dict[str, Any]:
        readback = {
            "ref": control.ref,
            "label": control.label,
            "mechanism": control.mechanism,
        }
        for key in ("checked", "selected", "value", "selected_option", "href"):
            value = resolution.get(key, getattr(control, key, None))
            if value is not None and value != "":
                readback[key] = value
        return readback

    def _filter_control_allowed(self, state: SurfaceState, label: str) -> bool:
        surface_kind = "web" if state.adapter == "web" else "desktop"
        return self.safety_policy.match(label, surface_kind=surface_kind) is None

    def _dispatch_filter_control(self, state: SurfaceState, control: Any, action: dict[str, Any], observation: dict[str, Any]) -> None:
        adapter = self.adapter_for(state)
        op = str(action["op"])
        if not adapter.capabilities.get(op):
            raise ServerError("unsupported", f"adapter {adapter.name} does not implement {op} for filtering")
        if not self._filter_control_allowed(state, f"{control.field_label} {control.label}"):
            raise ServerError("unsupported", f"filter control {control.label!r} is blocked by the safety policy")
        resolution = adapter.resolve(state.id, control.node_id)
        if resolution is None or resolution.get("enabled") is False:
            raise ServerError("stale_ref", f"filter control {control.label!r} is no longer enabled")
        self.dispatch_action(state, action, control.node_id)
        observation["actions"].append(f"{op} {control.label}")

    def _control_filter_confirmed(self, state: SurfaceState, page: Page, control: Any | None, filter_request: FilterRequest) -> bool:
        if control is None:
            return False
        resolution = self._control_resolution(state, control)
        if control_is_active(control, resolution):
            return True
        if control.mechanism == "select":
            selected = canonical_label(str(resolution.get("selected_option") or resolution.get("value") or ""))
            return bool(selected and selected == canonical_label(str(filter_request.value)))
        if control.mechanism == "text_input":
            return str(filter_request.value).casefold() in str(resolution.get("value", "")).casefold()
        return False

    def _await_filter_evidence(
        self,
        state: SurfaceState,
        page: Page,
        filter_request: FilterRequest,
        timeout: float = 1.4,
        *,
        initial: Page | None = None,
    ) -> Page:
        """Poll bounded evidence because SPA filter fetches often begin after input quiescence.

        Dispatch settling intentionally has a small mutation budget. Filter verification needs one
        extra domain-specific chance: stop as soon as active-filter state or a confirmed control plus
        consistent rows appears, otherwise return the freshest extraction after the bounded window.
        """
        deadline = time.monotonic() + timeout
        latest = initial or page
        while time.monotonic() < deadline:
            controls = discover_filter_controls(latest, state)
            matches = matching_filter_controls(controls, filter_request)
            if not matches:
                matches = [
                    control for control in controls
                    if control.mechanism in {"select", "text_input"} and control_match_score(control, filter_request.field)
                ]
            control = matches[0] if matches else None
            mechanism_seen = bool(
                active_filter_match(latest, filter_request)
                or (control is not None and self._control_filter_confirmed(state, latest, control, filter_request))
            )
            if mechanism_seen:
                evidence = collection_filter_evidence(page, latest, filter_request)
                if collection_result_effect(evidence):
                    return latest
            time.sleep(0.1)
            latest = self.extract(state)
        return latest

    def _verify_equality_filter(
        self,
        before: Page,
        after: Page,
        filter_request: FilterRequest,
        control: Any | None,
        resolution: dict[str, Any],
        mechanism: str,
        observation: dict[str, Any],
        *,
        dispatched: bool,
        already_active: bool,
    ) -> dict[str, Any]:
        active_entry = active_filter_match(after, filter_request)
        collection = collection_filter_evidence(before, after, filter_request)
        control_state = self._control_readback(control, resolution) if control is not None else {}
        control_confirmed = bool(
            control is not None and (
                control_is_active(control, resolution)
                or (control.mechanism == "select" and control_match_score(control, filter_request.field, filter_request.value) and (
                    resolution.get("selected_option") or resolution.get("value")
                ))
                or (control.mechanism == "text_input" and str(filter_request.value).casefold() in str(resolution.get("value", "")).casefold())
            )
        )
        if control.mechanism == "select":
            selected = canonical_label(str(resolution.get("selected_option") or resolution.get("value") or ""))
            control_confirmed = bool(selected and selected == canonical_label(str(filter_request.value)))
        route_ok = bool(
            control is not None and control.href
            and (route_matches(after.url, control.href) or _href_query_state_present(after.url, control.href))
        )
        evidence = {
            "mechanism": mechanism,
            "already_active": already_active,
            "active_filter": active_entry,
            "control": control_state,
            "collection": collection,
            "url": after.url,
            "url_filter_parameter": route_ok,
        }
        observation["evidence"] = evidence
        observation["observed"] = {
            "active_filter": active_entry,
            "control": control_state,
            "collection": collection,
            "url": after.url,
            "url_filter_parameter": route_ok,
        }
        collection_effect = collection_result_effect(collection)
        # A pre-existing active-filter label is strong evidence unless visible rows contradict it;
        # there is no transition to observe for an already-active filter. Newly changed control/URL
        # state is weaker and needs non-contradictory collection consistency or change.
        mechanism_evidence = bool(active_entry or control_confirmed or route_ok)
        applied = bool(
            (already_active and active_filter_result_effect(active_entry, collection))
            or (mechanism_evidence and collection_effect)
        )
        observation["satisfied"] = applied
        observation["outcome"] = "applied" if applied else (
            "ambiguous" if dispatched or already_active or mechanism_evidence else "not_applied"
        )
        if not applied:
            reasons = []
            if not mechanism_evidence:
                reasons.append("no active-filter state, control readback, or demonstrated URL confirmed the requested value")
            if not collection_effect:
                reasons.append(collection.get("reason") or "collection rows/total did not change or verify consistently")
            observation["error"] = "; ".join(reasons)
        return observation

    @staticmethod
    def _same_filter_target(left: Any, right: Any) -> bool:
        return (
            canonical_label(display_facet_value(left.value_label)) == canonical_label(display_facet_value(right.value_label))
            and (not left.href or not right.href or left.href == right.href)
        )

    def _choose_filter_control(self, matches: list[Any], observation: dict[str, Any]) -> Any | None:
        if not matches:
            return None
        best_score = control_match_score(matches[0], observation["field"], observation["value"])
        best = [control for control in matches if control_match_score(control, observation["field"], observation["value"]) == best_score]
        first = best[0]
        distinct = [control for control in best if not self._same_filter_target(first, control)]
        if distinct:
            observation["error"] = "multiple equally plausible filter controls matched the requested value"
            observation["candidates"] = [
                {"ref": control.ref, "label": control.label, "field": control.field_label, "mechanism": control.mechanism}
                for control in best[:5]
            ]
            observation["outcome"] = "ambiguous"
            return None
        return first

    def _resolve_select_value(
        self,
        state: SurfaceState,
        control: Any,
        filter_request: FilterRequest,
        observation: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        resolution = self._control_resolution(state, control)
        options = resolution.get("options") or []
        wanted = canonical_label(str(filter_request.value))
        exact = [
            item for item in options
            if canonical_label(display_facet_value(str(item.get("label") or item.get("value") or ""))) == wanted
        ]
        choices = exact
        if len(choices) > 1:
            observation["error"] = "multiple select options matched the requested value"
            observation["available_values"] = [str(item.get("label") or item.get("value") or "") for item in choices[:8]]
            observation["outcome"] = "ambiguous"
            return None, resolution
        if not choices:
            observation["error"] = f"filter value {filter_request.value!r} is not an available option for {filter_request.field!r}"
            observation["available_values"] = [str(item.get("label") or item.get("value") or "") for item in options[:8] if item.get("label") or item.get("value")]
            observation["outcome"] = "not_applied"
            return None, resolution
        return choices[0], resolution

    def _apply_select_filter(
        self,
        state: SurfaceState,
        page: Page,
        filter_request: FilterRequest,
        control: Any,
        observation: dict[str, Any],
    ) -> tuple[Page, dict[str, Any]]:
        before = page
        adapter = self.adapter_for(state)
        option, resolution = self._resolve_select_value(state, control, filter_request, observation)
        if option is None:
            return page, observation
        selected_label = str(option.get("label") or option.get("value") or "")
        selected_now = canonical_label(str(resolution.get("selected_option") or resolution.get("value") or ""))
        already_active = bool(
            selected_now == canonical_label(selected_label)
            or active_filter_match(page, filter_request)
        )
        dispatched = False
        if not already_active:
            if not adapter.capabilities.get("select_option"):
                observation["error"] = f"adapter {adapter.name} cannot select a dropdown filter option"
                observation["outcome"] = "not_applied"
                return page, observation
            action = {"op": "select_option", "values": [str(option.get("value") or option.get("label"))]}
            self._dispatch_filter_control(state, control, action, observation)
            dispatched = True
            page = self._settled_page(state, state_signature(before, navigation_edges(before, state)))
            page = self._await_filter_evidence(state, before, filter_request, initial=page)
        controls = discover_filter_controls(page, state)
        fresh = next((item for item in controls if item.mechanism == "select" and control_match_score(item, filter_request.field)), control)
        fresh_resolution = self._control_resolution(state, fresh)
        return page, self._verify_equality_filter(
            before, page, filter_request, fresh, fresh_resolution, "select", observation,
            dispatched=dispatched, already_active=already_active,
        )

    def _apply_text_filter(
        self,
        state: SurfaceState,
        page: Page,
        filter_request: FilterRequest,
        control: Any,
        observation: dict[str, Any],
    ) -> tuple[Page, dict[str, Any]]:
        before = page
        adapter = self.adapter_for(state)
        if not adapter.capabilities.get("type"):
            observation["error"] = f"adapter {adapter.name} cannot type into a text filter"
            observation["outcome"] = "not_applied"
            return page, observation
        resolution = self._control_resolution(state, control)
        existing = str(resolution.get("value") or control.element.value or "")
        already_active = bool(
            str(filter_request.value).casefold() == existing.casefold()
            and active_filter_match(page, filter_request)
        )
        dispatched = False
        if not already_active:
            action = {"op": "type", "ref": control.ref, "text": str(filter_request.value), "replace": True, "submit": False}
            self._dispatch_filter_control(state, control, action, observation)
            dispatched = True
            page = self._settled_page(state, state_signature(before, navigation_edges(before, state)))
            active_now = active_filter_match(page, filter_request)
            collection_now = collection_filter_evidence(before, page, filter_request)
            if not active_now and not (collection_now.get("changed") and collection_now.get("consistent")):
                apply_control = find_apply_control(page, state, filter_request.field)
                if apply_control is not None and adapter.capabilities.get("click"):
                    self._dispatch_filter_control(state, apply_control, {"op": "click", "ref": apply_control.ref}, observation)
                    intermediate = page
                    page = self._settled_page(state, state_signature(intermediate, navigation_edges(intermediate, state)))
                    page = self._await_filter_evidence(state, before, filter_request, initial=page)
        controls = discover_filter_controls(page, state)
        fresh = next((item for item in controls if item.mechanism == "text_input" and control_match_score(item, filter_request.field)), control)
        fresh_resolution = self._control_resolution(state, fresh)
        return page, self._verify_equality_filter(
            before, page, filter_request, fresh, fresh_resolution, "text_input", observation,
            dispatched=dispatched, already_active=already_active,
        )

    def _apply_equality_filter(
        self,
        state: SurfaceState,
        page: Page,
        filter_request: FilterRequest,
        edges: list[NavigationEdge],
        observation: dict[str, Any],
    ) -> tuple[Page, dict[str, Any]]:
        before = page
        active_entry = active_filter_match(page, filter_request)
        if active_entry:
            # Active filters often disappear from the available-facet list after application. The
            # active row itself is loop-prevention evidence even when no control can be re-resolved.
            collection = collection_filter_evidence(page, page, filter_request)
            verified = active_filter_result_effect(active_entry, collection)
            observation["observed"] = {"active_filter": active_entry, "collection": collection, "url": page.url}
            observation["satisfied"] = verified
            observation["outcome"] = "applied" if verified else "ambiguous"
            observation["evidence"] = {
                "mechanism": "active_filter",
                "already_active": True,
                "active_filter": active_entry,
                "collection": collection,
                "url": page.url,
            }
            if not verified:
                observation["error"] = collection.get("reason") or "active filter was present but visible rows did not verify consistently"
            return page, observation
        controls = discover_filter_controls(page, state)
        select_matches = [control for control in controls if control.mechanism == "select" and control_match_score(control, filter_request.field)]
        text_matches = [control for control in controls if control.mechanism == "text_input" and control_match_score(control, filter_request.field)]
        exact_matches = matching_filter_controls(controls, filter_request)
        control = self._choose_filter_control(exact_matches, observation)
        if control is None and exact_matches and observation.get("outcome") == "ambiguous":
            observation["satisfied"] = False
            return page, observation
        # Desktop adapters often cannot mutate a combo box directly, but their expanded/visible
        # option elements are ordinary selectable controls. Prefer those exact controls when present;
        # use native select_option only when no separate option control exists.
        if control is None and select_matches:
            return self._apply_select_filter(state, page, filter_request, select_matches[0], observation)
        if control is None and text_matches:
            return self._apply_text_filter(state, page, filter_request, text_matches[0], observation)
        if control is None:
            observation["error"] = f"no visible filter control for {filter_request.field!r}={filter_request.value!r}"
            observation["available_values"] = available_control_values(controls, filter_request.field)
            observation["outcome"] = "not_applied"
            return page, observation

        adapter = self.adapter_for(state)
        resolution = self._control_resolution(state, control)
        route_already_active = bool(control.href and _href_query_state_present(page.url, control.href))
        already_active = bool(active_filter_match(page, filter_request) or control_is_active(control, resolution) or route_already_active)
        dispatched = False
        if not already_active:
            action = control_action(control, adapter.capabilities)
            if action is None:
                observation["error"] = f"adapter {adapter.name} cannot operate the visible {control.mechanism} filter control"
                observation["outcome"] = "not_applied"
                return page, observation
            self._dispatch_filter_control(state, control, action, observation)
            dispatched = True
            page = self._settled_page(state, state_signature(before, navigation_edges(before, state)))
            page = self._await_filter_evidence(state, before, filter_request, initial=page)

        refreshed_controls = discover_filter_controls(page, state)
        refreshed = next(
            (
                item for item in matching_filter_controls(refreshed_controls, filter_request)
                if item.mechanism == control.mechanism or item.mechanism in {"checkbox", "facet_control"}
            ),
            control,
        )
        fresh_resolution = self._control_resolution(state, refreshed)
        mechanism = "checkbox" if refreshed.mechanism == "checkbox" else "facet_control"
        observation = self._verify_equality_filter(
            before, page, filter_request, refreshed, fresh_resolution, mechanism, observation,
            dispatched=dispatched, already_active=already_active,
        )
        if not observation.get("satisfied") and "available_values" not in observation:
            observation["available_values"] = available_control_values(refreshed_controls, filter_request.field)
        return page, observation

    def _apply_filter(self, state: SurfaceState, page: Page, filter_request: FilterRequest) -> tuple[Page, dict[str, Any]]:
        observation = self._filter_observation(filter_request)
        operator = str(filter_request.operator)
        try:
            edges = navigation_edges(page, state)
            if operator in {"lt", "le", "gt", "ge", "between"}:
                return self._apply_range_filter(state, page, filter_request, operator, edges, observation)
            if operator not in {"eq", "=", "=="}:
                observation["error"] = "only equality facets and numeric ranges can be applied through visible safe controls"
                observation["outcome"] = "not_applied"
                return page, observation
            return self._apply_equality_filter(state, page, filter_request, edges, observation)
        except (AdapterError, ServerError) as exc:
            detail = exc.detail if hasattr(exc, "detail") else str(exc)
            observation["error"] = detail
            observation["outcome"] = "ambiguous" if observation.get("actions") else "not_applied"
            observation["evidence"] = {"mechanism": "control", "error": detail}
            return page, observation

    def _apply_view_requests(
        self,
        state: SurfaceState,
        result: NavigationResult,
        view: ViewRequest,
        deadline: float,
        destination: Destination | None,
    ) -> tuple[Page, list[dict[str, Any]], list[str], dict[str, Any] | None]:
        page = result.page
        observations = list(result.view_observations)
        failures = list(result.failures)
        suggested_action = result.suggested_action
        try:
            if view.sort and time.monotonic() < deadline and len(result.steps) < MAX_OPEN_HOPS + 2:
                page, observation = self._apply_sort(state, page, view.sort)
                observations.append({"type": "sort", **observation})
                if not observation.get("satisfied"):
                    failures.append(f"sort: {observation.get('error', 'unsupported')}")
            seen_filters: dict[tuple[str, str, str], dict[str, Any]] = {}
            for filter_request in view.filters:
                if time.monotonic() >= deadline:
                    failures.append("open deadline expired before all view settings were applied")
                    break
                value_key = json.dumps(filter_request.value, sort_keys=True, default=str)
                filter_key = (canonical_label(filter_request.field), str(filter_request.operator), value_key)
                prior = seen_filters.get(filter_key)
                if prior is not None:
                    # Duplicate requests must never toggle or stack the same control twice. Keep the
                    # receipt explicit and preserve the first attempt's verified outcome.
                    observation = self._filter_observation(filter_request)
                    observation.update({
                        "satisfied": bool(prior.get("satisfied")),
                        "outcome": prior.get("outcome") or ("applied" if prior.get("satisfied") else "not_applied"),
                        "evidence": {"already_active": True, "duplicate_of_first_request": True},
                        "error": "duplicate filter request skipped" if not prior.get("satisfied") else "",
                    })
                    if not observation["error"]:
                        observation.pop("error")
                else:
                    page, observation = self._apply_filter(state, page, filter_request)
                    seen_filters[filter_key] = observation
                observations.append({"type": "filter", **observation})
                if not observation.get("satisfied"):
                    failures.append(f"filter {filter_request.field}: {observation.get('error', 'unsupported')}")
                    if suggested_action is None:
                        if result.arrival.arrived:
                            suggested_action = read_rows_filter_alternative(state, page, filter_request, destination)
        except (AdapterError, ServerError) as exc:
            failures.append(exc.detail if hasattr(exc, "detail") else str(exc))
        return page, observations, failures, suggested_action

    def apply_view(
        self,
        state: SurfaceState,
        result: NavigationResult,
        view: ViewRequest,
        deadline: float,
        destination: Destination | None = None,
    ) -> NavigationResult:
        page, observations, failures, suggested_action = self._apply_view_requests(
            state, result, view, deadline, destination,
        )
        # Destination arrival is verified before view mutation. Sort/filter controls may change query
        # parameters or reload rows; they must not silently weaken that independent navigation evidence.
        arrival = result.arrival
        satisfied = [bool(item.get("satisfied")) for item in observations]
        if observations and all(satisfied) and result.status == "arrived":
            status = "arrived"
        elif result.status == "arrived" or any(satisfied):
            # Reaching the destination is independent evidence; a failed view control degrades the
            # receipt to partial rather than erasing verified navigation.
            status = "partial"
        else:
            status = "unsupported" if view.sort or view.filters else result.status
        return NavigationResult(
            status, page, arrival, result.steps, result.side_effects, result.candidates, failures, observations,
            suggested_action=suggested_action,
            interpreted_as=result.interpreted_as,
            matched_path=result.matched_path,
        )
