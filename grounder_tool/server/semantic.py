"""Semantic names, navigation edges and compact snapshot structure shared by all adapters."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from typing import Any, Iterable
from urllib.parse import parse_qsl, unquote, urlparse

from grounder.records import Collection, Element, Page, Row
from grounder_tool.server.refs import SurfaceState, ref_for_element
from grounder_tool.views import _cell_text, est_tokens

COUNT_SUFFIX_RE = re.compile(r"(?:\s+\d[\d,]*(?:\.\d+)?\s+(?:items?|reviews?|results?|records?))+$", re.I)
PAREN_COUNT_SUFFIX_RE = re.compile(r"\s*\(\d[\d,]*\)\s*$")
GENERIC_COLLECTION_LABELS = {"", "table", "grid", "cards", "list", "items", "results"}
NAVIGATION_TAGS = {
    "treeitem", "axrow", "axdisclosuretriangle", "axmenuitem", "axmenubaritem", "menuitem",
}
NAVIGATION_ROLES = {"link", "tab", "menuitem", "option"}
DATA_ACTION_WORDS = {
    "add to cart", "add to wish list", "add to compare", "compare", "wishlist", "buy now",
    "edit", "delete", "view", "next", "previous", "page",
}
TREE_COLLECTION_WORDS = {"tree", "outline", "sidebar", "folder", "folders", "category", "categories", "places"}


def canonical_label(text: str) -> str:
    """Case/punctuation-normalised label with visible counts removed for destination matching."""
    value = " ".join(str(text or "").split()).strip()
    value = PAREN_COUNT_SUFFIX_RE.sub("", value)
    value = COUNT_SUFFIX_RE.sub("", value)
    value = re.sub(r"^\s*\d[\d,]*\s+(reviews?)\s*$", r"\1", value, flags=re.I)
    value = re.sub(r"\s*\b\d[\d,]*\s+reviews?\b\s*$", "", value, flags=re.I)
    value = re.sub(r"[^a-z0-9]+", " ", value.casefold())
    return " ".join(value.split())


def label_slug(text: str) -> str:
    return canonical_label(text).replace(" ", "-")


def _quoted_parts(text: str) -> list[str]:
    return [
        canonical_label(match)
        for match in re.findall(r"(?<!\w)['\u2018\u201c\"]([^'\u2018\u2019\u201c\u201d\"]+)['\u2019\u201d\"](?!\w)", str(text or ""))
        if canonical_label(match)
    ]


def _composite_head(text: str) -> str:
    parts = re.split(r"\s+/\s+", str(text or ""), maxsplit=1)
    return canonical_label(parts[0]) if len(parts) == 2 else ""


def _head_words(head: str) -> set[str]:
    return {word for word in head.split() if not word.isdigit()}


def collection_title_contradiction(requested: str, candidate_title: str, candidate_label: str = "") -> bool:
    """Whether a composite collection request positively names a different collection.

    Generic suffixes such as the final `/ Products` part are deliberately forgiving. A quoted query
    or the heading before the composite slash is not: when both request and candidate carry one and
    they differ, matching the shared suffix would silently read the wrong collection.
    """
    requested = str(requested or "")
    candidate_texts = [str(candidate_title or "")]
    if str(candidate_label or "") and str(candidate_label) != str(candidate_title):
        candidate_texts.append(str(candidate_label))
    requested_quotes = _quoted_parts(requested)
    requested_head = _composite_head(requested)
    for candidate in candidate_texts:
        candidate_quotes = _quoted_parts(candidate)
        if requested_quotes and candidate_quotes and requested_quotes[0] != candidate_quotes[0]:
            return True
        candidate_head = _composite_head(candidate)
        wanted, have = (_head_words(head) for head in (requested_head, candidate_head))
        if wanted and have and not (wanted <= have or have <= wanted):
            return True
    return False


def context_path(context: str) -> tuple[str, ...]:
    """Best-effort native/semantic ancestor path encoded in an element context."""
    parts = []
    for raw in re.split(r"\s*[·>/]\s*", str(context or "")):
        part = " ".join(raw.split()).strip()
        if part and canonical_label(part) not in {canonical_label(existing) for existing in parts}:
            parts.append(part[:80])
    return tuple(parts[-4:])


def element_ref(state: SurfaceState, element: Element | None) -> str:
    return ref_for_element(state, element)


def collection_element_ids(collection: Collection) -> set[int]:
    ids: set[int] = set()
    for row in collection.rows:
        ids.update(row.actions)
        ids.update(cell.ref for cell in row.cells if cell.ref is not None)
    return ids


def all_collection_element_ids(page: Page) -> set[int]:
    ids: set[int] = set()
    for collection in page.collections:
        ids.update(collection_element_ids(collection))
    return ids


def _meaningful_label(label: str) -> bool:
    return canonical_label(label) not in GENERIC_COLLECTION_LABELS


def _page_place_title(page: Page) -> str:
    title = re.split(r"\s+[|/–—-]\s+", page.title or "")[0].strip()
    return title or page.site or "Surface"


def semantic_collection_names(page: Page) -> dict[str, str]:
    """Stable display names in source order, independent of goal ordering.

    Extractor labels are preferred because they are nearest headings/ARIA labels. Product-card collections
    additionally carry their parent place, producing names such as `Beauty & Personal Care / Products`.
    Exact collisions receive a deterministic positional kind disambiguator rather than depending on the
    caller's goal.
    """
    raw: list[str] = []
    for collection in page.collections:
        label = " ".join((collection.label or "").split())
        if not _meaningful_label(label):
            label = _page_place_title(page)
        fields = {str(c.get("id", "")).casefold() for c in collection.columns}
        if collection.kind == "cards" and "price" in fields and "product" not in canonical_label(label):
            label = f"{label} / Products"
        raw.append(label)
    counts = {canonical_label(name): sum(canonical_label(other) == canonical_label(name) for other in raw) for name in raw}
    seen: dict[str, int] = {}
    out: dict[str, str] = {}
    for collection, name in zip(page.collections, raw):
        key = canonical_label(name)
        if counts.get(key, 0) > 1:
            ordinal = seen.get(key, 0) + 1
            seen[key] = ordinal
            name = f"{name} · {collection.kind} {ordinal}"
        out[collection.id] = name
    return out


def collection_state(collection: Collection) -> str:
    state = str((collection.coverage or {}).get("state") or "")
    if state in {"loading", "empty", "loaded"}:
        return state
    if not collection.rows and (collection.coverage or {}).get("total") == 0:
        return "empty"
    return "loaded"


def collection_ready(collection: Collection) -> bool:
    return collection_state(collection) in {"loaded", "empty"}


@dataclass(frozen=True)
class NavigationEdge:
    """One visible, semantically scoped navigation edge."""

    element_id: int
    node_id: str
    label: str
    canonical: str
    role: str
    tag: str
    parent_path: tuple[str, ...]
    href: str = ""
    selected: bool | None = None
    expanded: bool | None = None
    kind: str = "link"
    ref: str = ""
    hidden: bool = False

    @property
    def expandable(self) -> bool:
        return self.expanded is not None or self.tag in {"axdisclosuretriangle", "treeitem"}


NAVIGATION_TRIGGER_LABELS = {
    "menu", "navigation", "nav", "sidebar",
    "open menu", "close menu", "show menu", "hide menu", "toggle menu",
    "open navigation", "close navigation", "show navigation", "hide navigation", "toggle navigation",
    "open nav", "close nav", "show nav", "hide nav", "toggle nav",
    "open sidebar", "close sidebar", "show sidebar", "hide sidebar", "toggle sidebar",
}


def is_navigation_trigger_label(label: str) -> bool:
    """Whether a button label explicitly describes opening or closing navigation chrome."""
    return canonical_label(label) in NAVIGATION_TRIGGER_LABELS


def _native_desktop_surface(page: Page) -> bool:
    return str(page.url or "").split(":", 1)[0] == "uia"


def _navigation_kind(element: Element, native_surface: bool = False) -> str:
    tag = element.tag.casefold()
    if element.role == "tab" or tag == "tabitem":
        return "tab"
    if element.role == "menuitem" or "menu" in tag or (native_surface and is_navigation_trigger_label(element.text)):
        return "menu"
    if tag in {"treeitem", "axrow", "axdisclosuretriangle"} or element.expanded is not None:
        return "tree"
    if element.role == "link":
        return "link"
    return element.role or "control"


def is_navigation_element(element: Element, collection_member_ids: set[int], native_surface: bool = False) -> bool:
    in_page_anchor = bool(element.href and "#" in element.href)
    if element.id in collection_member_ids and not (in_page_anchor or element.role == "tab"):
        return False
    if not element.in_viewport or not element.enabled:
        return False
    if not element.text or not element.node_id:
        return False
    label = canonical_label(element.text)
    if not label or label in DATA_ACTION_WORDS:
        return False
    if label.startswith("page ") or label in {"next", "previous", "prev"}:
        return False
    tag = element.tag.casefold()
    if element.role in NAVIGATION_ROLES or tag in NAVIGATION_TAGS:
        return True
    # Expand/collapse buttons and explicit native navigation-trigger buttons are navigation structure even
    # when the adapter classes them as ordinary buttons.
    return element.role == "button" and (
        element.expanded is not None or (native_surface and is_navigation_trigger_label(element.text))
    )


def navigation_edges(page: Page, state: SurfaceState | None = None) -> list[NavigationEdge]:
    # Rows in hierarchical outlines/sidebars are navigation even though they also appear in collections.
    # Members of data populations (products, orders, reviews) remain excluded so data actions never crowd out chrome.
    navigation_collections = {collection.id for collection in page.collections if navigation_collection(collection)}
    members = {
        element_id
        for collection in page.collections if collection.id not in navigation_collections
        for element_id in collection_element_ids(collection)
    }
    by_element_id = {element.id: element for element in page.elements}
    disclosure_backing_ids: set[int] = set()
    for collection in page.collections:
        if collection.id not in navigation_collections:
            continue
        for row in collection.rows:
            non_disclosure = [
                item for item in row.actions
                if item in by_element_id and by_element_id[item].tag.casefold() != "axdisclosuretriangle"
            ]
            if non_disclosure:
                disclosure_backing_ids.update(
                    item for item in row.actions
                    if item in by_element_id and by_element_id[item].tag.casefold() == "axdisclosuretriangle"
                )
    edges: list[NavigationEdge] = []
    native_surface = _native_desktop_surface(page)
    # macOS element contexts start with the window title, and Finder/System Settings retitle the window
    # after every navigation ("Recents", "Keyboard"). That title is the container, not a hop: keeping it
    # as a parent makes find suggest open("Recents > Desktop"), a path whose first hop does not exist.
    window_title = canonical_label(page.title) if str(page.url or "").startswith("ax:") else ""
    for element in page.elements:
        if element.id in disclosure_backing_ids or not is_navigation_element(element, members, native_surface):
            continue
        path = context_path(element.context)
        if window_title and path and canonical_label(path[0]) == window_title:
            path = path[1:]
        ref = element_ref(state, element) if state is not None else ""
        edges.append(NavigationEdge(
            element_id=element.id,
            node_id=element.node_id,
            label=element.text,
            canonical=canonical_label(element.text),
            role=element.role,
            tag=element.tag.casefold(),
            parent_path=path,
            href=element.href,
            selected=element.selected,
            expanded=element.expanded,
            kind=_navigation_kind(element, native_surface),
            ref=ref,
        ))
    # Native outlines often expose the backing AXRow/UIA tree item with an empty accessibility label while
    # the collection row carries the visible text. Synthesize edges for those rows; this is still restricted
    # to hierarchical navigation collections, never data populations.
    by_id = {element.id: element for element in page.elements}
    existing_nodes = {edge.node_id for edge in edges}
    for collection in page.collections:
        if collection.id not in navigation_collections:
            continue
        rows_by_key = {row.key: row for row in collection.rows}
        for row in collection.rows:
            label = next((cell.text for cell in row.cells if cell.text), "")
            if not label:
                continue
            backing = next(
                (by_id[item] for item in row.actions if item in by_id and by_id[item].tag.casefold() != "axdisclosuretriangle"),
                None,
            ) or next((by_id[item] for item in row.actions if item in by_id), None)
            if backing is None or not backing.node_id or backing.node_id in existing_nodes:
                continue
            parents = [collection.label] if collection.label else []
            parent_key = row.parent_key
            seen = set()
            lineage = []
            while parent_key and parent_key not in seen:
                seen.add(parent_key)
                parent = rows_by_key.get(parent_key)
                if parent is None:
                    break
                parent_label = next((cell.text for cell in parent.cells if cell.text), "")
                if parent_label:
                    lineage.append(parent_label)
                parent_key = parent.parent_key
            parents.extend(reversed(lineage))
            ref = element_ref(state, backing) if state is not None else ""
            # AX rows report expanded=False even when they are leaves. Only treat a row as expandable when
            # a disclosure triangle (or another backing element exposing expansion state) is present;
            # otherwise expanded stays None so the navigator selects rather than expands the leaf.
            row_elements = [by_id[item] for item in row.actions if item in by_id]
            expandable = any(
                item.tag.casefold() == "axdisclosuretriangle" or (item is not backing and item.expanded is not None)
                for item in row_elements
            )
            expanded = None
            if expandable:
                expanded = row.expanded if row.expanded is not None else backing.expanded
            edges.append(NavigationEdge(
                element_id=backing.id,
                node_id=backing.node_id,
                label=label,
                canonical=canonical_label(label),
                role=backing.role,
                tag=backing.tag.casefold(),
                parent_path=tuple(part for part in parents if part),
                href=backing.href,
                selected=row.selected if row.selected is not None else backing.selected,
                expanded=expanded,
                kind="tree",
                ref=ref,
            ))
            existing_nodes.add(backing.node_id)

    hidden_parents = {
        canonical_label(part)
        for entry in (getattr(page, "hidden_navigation", []) or [])[:400]
        if isinstance(entry, dict) and isinstance(entry.get("path"), list)
        for part in entry["path"][:-1]
    }
    for index, edge in enumerate(edges):
        if edge.kind == "link" and edge.canonical in hidden_parents:
            edges[index] = replace(edge, kind="menu")
    return edges


def hidden_navigation_edges(page: Page) -> list[NavigationEdge]:
    """Synthetic hidden menu edges exposed for observation; they are intentionally not dispatchable."""
    raw_entries = getattr(page, "hidden_navigation", []) or []
    edges: list[NavigationEdge] = []
    for index, entry in enumerate(raw_entries[:400]):
        if not isinstance(entry, dict):
            continue
        label = " ".join(str(entry.get("label") or "").split())[:80]
        if not label:
            continue
        raw_path = entry.get("path") if isinstance(entry.get("path"), list) else []
        path = [" ".join(str(part or "").split())[:80] for part in raw_path]
        path = [part for part in path if part]
        if not path or canonical_label(path[-1]) != canonical_label(label):
            path.append(label)
        parent_path = tuple(dict.fromkeys(path[:-1]))[-4:]
        edges.append(NavigationEdge(
            element_id=-(index + 1),
            node_id="",
            label=label,
            canonical=canonical_label(label),
            role=str(entry.get("role") or "link"),
            tag=str(entry.get("tag") or ""),
            parent_path=parent_path,
            href=str(entry.get("href") or "")[:200],
            kind="menu",
            hidden=True,
        ))
    return edges


def observable_navigation_edges(page: Page, state: SurfaceState | None = None) -> list[NavigationEdge]:
    """Visible navigation plus hidden menu hierarchy for snapshot/find presentation.

    Hidden entries have no ref and no live node id: they are evidence and copyable open paths,
    never direct click targets. Visible edges win duplicates so a sidebar/top-nav mirror does not
    produce two copies of one destination.
    """
    visible = navigation_edges(page, state)
    visible_hrefs = {edge.href for edge in visible if edge.href}
    visible_keys = {
        (edge.canonical, edge.href, tuple(canonical_label(part) for part in edge.parent_path))
        for edge in visible
    }
    out = list(visible)
    for edge in hidden_navigation_edges(page):
        key = (edge.canonical, edge.href, tuple(canonical_label(part) for part in edge.parent_path))
        if (edge.href and edge.href in visible_hrefs) or key in visible_keys:
            continue
        out.append(edge)
    return out


def navigation_collection(collection: Collection) -> bool:
    """Whether a collection is structural navigation rather than a data population."""
    label = canonical_label(collection.label)
    hierarchical = any(row.depth not in (None, 0) or row.expanded is not None or row.unvisited for row in collection.rows)
    return hierarchical


@dataclass(frozen=True)
class CollectionSummary:
    id: str
    handle: str
    semantic_name: str
    kind: str
    state: str
    visible: int
    total: int | None
    complete: bool
    fields: tuple[dict[str, str], ...]
    sort: str = ""
    filter: str = ""
    sample_key: str = ""
    sample: tuple[dict[str, Any], ...] = ()
    sample_refs: tuple[str, ...] = ()
    read_rows_example: dict[str, Any] = field(default_factory=dict)


def collection_fields(collection: Collection) -> tuple[dict[str, str], ...]:
    specs: dict[str, dict[str, str]] = {}
    for spec in collection.columns:
        ident = str(spec.get("id", ""))
        if ident:
            specs.setdefault(ident, {"id": ident, "label": str(spec.get("label", ident))})
    for row in collection.rows:
        for cell in row.cells:
            specs.setdefault(cell.column, {"id": cell.column, "label": cell.column})
    return tuple(specs.values())


def collection_summary(collection: Collection, handle: str, semantic_name: str, page: Page, state: SurfaceState) -> CollectionSummary:
    coverage = collection.coverage or {}
    fields = collection_fields(collection)
    row = collection.rows[0] if collection.rows else None
    sample: list[dict[str, Any]] = []
    refs: list[str] = []
    if row is not None:
        by_id = {element.id: element for element in page.elements}
        for field in fields[:5]:
            cell = next((item for item in row.cells if item.column == field["id"]), None)
            if cell is None:
                continue
            entry: dict[str, Any] = {"id": field["id"], "label": field["label"], "text": _cell_text(cell)[:120]}
            if cell.value is not None:
                entry["value"] = cell.value
            if cell.unit:
                entry["unit"] = cell.unit
            if cell.ref is not None and cell.ref in by_id:
                ref = element_ref(state, by_id[cell.ref])
                if ref:
                    entry["ref"] = ref
                    refs.append(ref)
            sample.append(entry)
        for action_id in row.actions[:2]:
            element = by_id.get(action_id)
            ref = element_ref(state, element)
            if ref and ref not in refs:
                refs.append(ref)
    columns = [field["id"] for field in fields[:4]]
    example: dict[str, Any] = {"collection": semantic_name, "scope": "visible"}
    if columns:
        example["columns"] = columns
    return CollectionSummary(
        id=collection.id,
        handle=handle,
        semantic_name=semantic_name,
        kind=collection.kind,
        state=collection_state(collection),
        visible=len(collection.rows),
        total=coverage.get("total"),
        complete=bool(coverage.get("complete", True)),
        fields=fields,
        sort=collection.sort,
        filter=collection.filter,
        sample_key=row.key if row else "",
        sample=tuple(sample),
        sample_refs=tuple(refs),
        read_rows_example=example,
    )


def collection_summaries(page: Page, state: SurfaceState) -> tuple[CollectionSummary, ...]:
    names = semantic_collection_names(page)
    return tuple(
        collection_summary(collection, f"C{index}", names[collection.id], page, state)
        for index, collection in enumerate(page.collections, 1)
    )


def selected_navigation(edges: Iterable[NavigationEdge]) -> list[NavigationEdge]:
    return [edge for edge in edges if edge.selected is True]


def infer_breadcrumb(page: Page, edges: Iterable[NavigationEdge]) -> list[str]:
    """Conservative breadcrumb: selected structural items, never guessed page-title fragments."""
    selected = [edge.label for edge in edges if edge.selected is True and edge.kind in {"tab", "tree", "menu", "link"}]
    return list(dict.fromkeys(selected))[:6]


def edge_public(edge: NavigationEdge) -> dict[str, Any]:
    operations = [] if edge.hidden else (["select"] if edge.kind in {"tab", "tree", "option"} or edge.selected is not None else [])
    if not edge.hidden and edge.expanded is not None:
        operations.append("expand")
    if not edge.hidden:
        operations.append("click")
    example: dict[str, Any] = {}
    if operations:
        primary = operations[0]
        example = {"op": primary, "ref": edge.ref}
        if primary == "expand":
            example["expanded"] = not bool(edge.expanded)
    openable = " > ".join([*edge.parent_path, edge.label])
    return {
        "ref": edge.ref,
        "role": edge.role,
        "kind": edge.kind,
        "label": edge.label,
        "parent": " / ".join(edge.parent_path),
        **({"href": edge.href} if edge.href else {}),
        "openable": openable,
        **({"hidden": True} if edge.hidden else {}),
        **({"next_call": {"tool": "open", "arguments": {"destination": openable}}} if edge.hidden else {}),
        **({"selected": edge.selected} if edge.selected is not None else {}),
        **({"expanded": edge.expanded} if edge.expanded is not None else {}),
        "operations": operations,
        **({"example": example} if example else {}),
    }


def sample_text(sample: Iterable[dict[str, Any]]) -> str:
    parts = []
    for cell in sample:
        value = str(cell.get("text") or "")
        if len(value) > 54:
            value = value[:53].rstrip() + "…"
        parts.append(f"{cell.get('label') or cell.get('id')}={value}")
    return "; ".join(parts)


def payload_tokens(payload: Any) -> int:
    return est_tokens(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))


def resolve_collection_name(page: Page, wanted: str) -> tuple[Collection | None, list[dict[str, str]], str]:
    """Resolve an id, semantic name, label or unique kind; return collection, choices and status."""
    text = str(wanted or "").strip()
    names = semantic_collection_names(page)
    if not text:
        return None, [], "missing"
    folded = canonical_label(text)
    exact: list[Collection] = []
    lexical: list[Collection] = []
    for collection in page.collections:
        aliases = {canonical_label(collection.id), canonical_label(collection.label), canonical_label(names[collection.id])}
        if folded in aliases:
            exact.append(collection)
        elif folded and (folded in canonical_label(names[collection.id]) or folded in canonical_label(collection.label)):
            lexical.append(collection)
    if not exact and folded in {"table", "grid", "cards", "list"}:
        exact = [collection for collection in page.collections if collection.kind == folded]
    matches = exact or lexical
    unique = list({collection.id: collection for collection in matches}.values())
    if len(unique) == 1:
        return unique[0], [], "ok"
    choices = [
        {"id": collection.id, "name": names[collection.id], "label": collection.label, "kind": collection.kind}
        for collection in unique[:3]
    ]
    return None, choices, "ambiguous" if len(unique) > 1 else "unknown"


def _sort_direction_from_text(value: Any) -> str:
    text = canonical_label(str(value or ""))
    if not text:
        return ""
    if "descending" in text or re.search(r"(?:^| )desc(?:$| )", text) or "high to low" in text:
        return "desc"
    if "ascending" in text or re.search(r"(?:^| )asc(?:$| )", text) or "low to high" in text:
        return "asc"
    return ""


def _sort_field_from_selected(value: Any) -> str:
    text = canonical_label(str(value or ""))
    text = re.sub(r"\b(?:ascending|descending|asc|desc|low to high|high to low)\b", " ", text)
    return " ".join(text.split())


def view_control_state(page: Page, state: SurfaceState) -> dict[str, Any]:
    """Machine-readable sort/filter controls most useful immediately after a view change."""
    controls: list[dict[str, Any]] = []
    sort_field = None
    direction_control = None
    for element in page.elements:
        if element.enabled is False or not element.in_viewport:
            continue
        label = canonical_label(f"{element.text} {element.context}")
        ref = ref_for_element(state, element)
        if not ref or not label:
            continue
        if sort_field is None and element.role in {"combobox", "listbox"} and "sort" in label:
            sort_field = {"kind": "sort_field", "label": element.text, "ref": ref, **({"value": element.selected_option or element.value} if element.selected_option or element.value else {})}
        if direction_control is None and "direction" in label and any(word in label for word in ("ascending", "descending", "sort")):
            direction_control = {"kind": "sort_direction", "label": element.text, "ref": ref}
    active_filters: list[dict[str, Any]] = []
    for element in page.elements:
        if element.enabled is False or not element.in_viewport:
            continue
        if element.role not in {"checkbox", "radio", "switch"} or element.checked is not True or not element.context:
            continue
        ref = ref_for_element(state, element)
        label = " ".join(str(element.text or "").split())
        if not ref or not label:
            continue
        value = str(element.value or "")
        if value.casefold() in {"", "on", "off"}:
            value = label
        item = {"kind": "filter", "field": element.context, "label": label, "value": value, "active": True, "ref": ref}
        active_filters.append(item)
    if sort_field:
        controls.append(sort_field)
    if direction_control:
        controls.append(direction_control)
    controls.extend(active_filters[:3])
    current_sort = None
    for collection in page.collections:
        raw = str(collection.sort or "")
        match = re.match(r"^(.+?)(?::|\s+)(asc|desc|ascending|descending)$", raw, re.I)
        if match:
            current_sort = {
                "field": match.group(1).strip(),
                "direction": "desc" if match.group(2).lower().startswith("desc") else "asc",
            }
            break
    if current_sort is None and sort_field is not None:
        selected = str(sort_field.get("value") or "")
        selected_direction = _sort_direction_from_text(selected)
        selected_field = _sort_field_from_selected(selected)
        if selected_direction and selected_field:
            current_sort = {"field": selected_field, "direction": selected_direction}
    if current_sort is None and direction_control is not None:
        action_label = canonical_label(str(direction_control.get("label") or ""))
        inferred_direction = "desc" if "ascending" in action_label else "asc" if "descending" in action_label else ""
        inferred_field = str((sort_field or {}).get("value") or "")
        if inferred_direction and inferred_field:
            current_sort = {"field": inferred_field, "direction": inferred_direction}
    out: dict[str, Any] = {}
    if current_sort:
        out["sort"] = current_sort
    if active_filters:
        out["filters"] = active_filters[:3]
    if controls:
        out["controls"] = controls[:4]
    return out


def _route_path_parts(url: str) -> list[str]:
    parts = []
    for part in urlparse(url).path.split("/"):
        part = unquote(part).casefold()
        if part.endswith((".html", ".htm")):
            part = part.rsplit(".", 1)[0]
        if part:
            parts.append(part)
    return parts


def _query_pairs(url: str) -> list[tuple[str, str]]:
    return sorted((key.casefold(), value.casefold()) for key, value in parse_qsl(urlparse(url).query, keep_blank_values=True))


def _route_same(current_url: str, href: str) -> bool:
    if not current_url or not href:
        return False
    current = urlparse(current_url)
    wanted = urlparse(href)
    if _route_path_parts(current_url) != _route_path_parts(href):
        return False
    if not wanted.query:
        return not current.query
    return _query_pairs(current_url) == _query_pairs(href)


def _route_extends_or_refines(current_url: str, href: str) -> bool:
    current_parts = _route_path_parts(current_url)
    wanted_parts = _route_path_parts(href)
    if not wanted_parts or current_parts[:len(wanted_parts)] != wanted_parts:
        return False
    if len(current_parts) > len(wanted_parts):
        return True
    wanted_query = _query_pairs(href)
    current_query = _query_pairs(current_url)
    if not wanted_query:
        return bool(current_query)
    remaining = list(current_query)
    for pair in wanted_query:
        if pair not in remaining:
            return False
        remaining.remove(pair)
    return bool(remaining)


def _url_words(url: str) -> tuple[list[str], list[list[str]]]:
    parsed = urlparse(url)
    path_words = [token for token in re.split(r"[^a-z0-9]+", parsed.path.casefold()) if token not in {"", "html", "htm"}]
    query_values = [
        [token for token in re.split(r"[^a-z0-9]+", value.casefold()) if token]
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if value and key.casefold() in {"q", "query", "search", "searchterm", "keyword"}
    ]
    return path_words, query_values


def _terminal_sequence(words: list[str], wanted: list[str]) -> bool:
    return bool(wanted and len(words) >= len(wanted) and words[-len(wanted):] == wanted)


def _search_like_url(url: str) -> bool:
    parsed = urlparse(url)
    path = canonical_label(parsed.path)
    keys = {key.casefold() for key, _value in parse_qsl(parsed.query, keep_blank_values=True)}
    return "search" in path.split() or bool(keys & {"q", "query", "search", "searchterm", "keyword"})


def canonical_navigation_hint(page: Page, state: SurfaceState | None = None) -> dict[str, Any] | None:
    """Best-effort canonical nav alternative for a page reached through a non-canonical route.

    A hint is emitted only from an observed navigation edge whose label is independently
    present in the current heading, terminal URL tokens, query value, breadcrumb, or collection name.
    Ancestor routes and refined versions of the canonical route are deliberately not enough: `/a/b/c` does not make `/a` canonical, and `/a/b?filter=x` is a refinement of `/a/b`, not a detour.
    Because correct non-search destinations have nothing to correct, hints are emitted only for search-like URLs.
    """
    if not _search_like_url(page.url):
        return None
    edges = observable_navigation_edges(page, state)
    if not edges:
        return None
    headings = [page.title, *[element.text for element in page.elements if element.text and (element.tag.casefold() in {"h1", "h2"} or element.role == "heading")]]
    names = list(semantic_collection_names(page).values())
    breadcrumb = infer_breadcrumb(page, edges)
    path_words, query_values = _url_words(page.url)
    candidates: list[tuple[int, int, NavigationEdge]] = []
    for edge in edges:
        if not edge.href or _route_same(page.url, edge.href) or _route_extends_or_refines(page.url, edge.href) or _search_like_url(edge.href):
            continue
        label = canonical_label(edge.label)
        if not label or label in {"home", "index"}:
            continue
        breadcrumb_labels = [canonical_label(text) for text in breadcrumb]
        if label in breadcrumb_labels[:-1]:
            continue
        wanted = label.split()
        score = 0
        if any(canonical_label(text) == label for text in headings):
            score = max(score, 5)
        if breadcrumb_labels and breadcrumb_labels[-1] == label:
            score = max(score, 4)
        if _terminal_sequence(path_words, wanted) or any(_terminal_sequence(words, wanted) or sorted(words) == sorted(wanted) for words in query_values):
            score = max(score, 4)
        if len(wanted) > 1 and any(canonical_label(name) == label for name in names):
            score = max(score, 3)
        if not score:
            continue
        depth = len([part for part in urlparse(edge.href).path.split("/") if part])
        candidates.append((score, depth, edge))
    if not candidates:
        return None
    _score, _depth, edge = sorted(candidates, key=lambda item: (-item[0], -item[1], item[2].label))[0]
    openable = " > ".join([*edge.parent_path, edge.label])
    return {
        "label": edge.label,
        "href": edge.href,
        **({"ref": edge.ref} if edge.ref else {}),
        **({"openable": openable} if openable != edge.label else {}),
    }


REMOVE_CONTROL_TEXT_RE = re.compile(r"\b(?:remove|clear|delete|reset)\b|\bx\b|[×✕✖]", re.IGNORECASE)
REMOVE_CONTROL_HREF_RE = re.compile(
    r"(?:remove|clear|delete|reset)[-_/?=&]+(?:filter|facet|selection)|"
    r"(?:filter|facet|selection)[-_/?=&]+(?:remove|clear|delete|reset)|"
    r"(?:remove|clear|delete|reset)-?(?:filter|facet|selection)",
    re.IGNORECASE,
)


def _row_remove_controls(page: Page, row: Row) -> list[str]:
    elements = {element.id: element for element in page.elements}
    controls: list[str] = []
    for ref in row.actions:
        element = elements.get(ref)
        if element is None:
            continue
        text = " ".join(str(element.text or "").split())
        href = str(element.href or "")
        if REMOVE_CONTROL_TEXT_RE.search(text) or REMOVE_CONTROL_HREF_RE.search(href):
            if text not in controls:
                controls.append(text)
    return controls


def _strip_remove_control_text(value: str, controls: list[str]) -> str:
    value = " ".join(str(value or "").split())
    for control in controls:
        if control:
            value = value.replace(control, " ")
    value = re.sub(
        r"\s*(?:remove|clear|delete|reset)(?:\s+(?:this\s+)?(?:item|filter|selection))?\s*$",
        "",
        value,
        flags=re.IGNORECASE,
    )
    return re.sub(r"[\s×✕✖]+$", "", value).strip()


def active_view_state(page: Page) -> tuple[list[str], list[str]]:
    """Observed active filters/sort labels, in collection order, without inferring hidden state."""
    filters: list[str] = []
    sorts: list[str] = []
    for collection in page.collections:
        if collection.filter and collection.filter not in filters:
            filters.append(collection.filter)
        if collection.sort and collection.sort not in sorts:
            sorts.append(collection.sort)
        for row in collection.rows:
            cells = {str(cell.column).casefold(): str(cell.text or "") for cell in row.cells}
            label = cells.get("label") or cells.get("field") or cells.get("term") or cells.get("filter") or cells.get("name")
            value = cells.get("value") or cells.get("description") or cells.get("selection")
            controls = _row_remove_controls(page, row)
            if not label or not value or not controls:
                continue
            value = _strip_remove_control_text(value, controls)
            entry = f"{label}: {value}" if value else str(label)
            if entry not in filters:
                filters.append(entry)
    return filters, sorts
