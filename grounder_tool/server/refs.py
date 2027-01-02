"""Revisioned reference parsing, freshness validation and stale recovery."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from grounder.records import Element, Page
from grounder_tool.server.adapter import DesktopAdapter, SurfaceAdapter
from grounder_tool.server.control_ops import control_descriptor
from grounder_tool.server.errors import ServerError
from grounder_tool.server.ref_identity import best_identity_candidate, identity_metadata
from grounder_tool.server.relevance_oracle import RelevanceOracle

REF_RE = re.compile(r"^(?P<surface>[^:\s]+):r(?P<revision>\d+):(?P<node>[^:\s]+)$")
COMPACT_REF_RE = re.compile(r"^r(?P<revision>\d+):(?P<node>[^:\s]+)$")
SHORT_UIA_REF_RE = re.compile(r"^u(?P<surface>[0-9a-z]{2}):(?P<node>[0-9a-z]{3})$")
_BASE36 = "0123456789abcdefghijklmnopqrstuvwxyz"
_SHORT_SURFACE_SPACE = 36**2
_SHORT_NODE_SPACE = 36**3
UIARefIdentity = tuple[str, str, str, str, str, str, tuple[Any, ...] | None]


def _base36(value: int, width: int) -> str:
    digits = []
    for _ in range(width):
        value, remainder = divmod(value, 36)
        digits.append(_BASE36[remainder])
    if value:
        raise ValueError(f"value does not fit in {width} base36 characters")
    return "".join(reversed(digits))


class UIARefRegistry:
    """Session-scoped fixed-width aliases for UIA surfaces and nodes."""

    def __init__(self) -> None:
        self._surface_alias_by_id: dict[str, str] = {}
        self._surface_id_by_alias: dict[str, str] = {}
        self._next_surface_alias = 0
        self._node_alias_by_surface_alias: dict[str, dict[tuple[str, tuple[Any, ...]], str]] = {}
        self._node_identity_by_surface_alias: dict[str, dict[str, tuple[str, UIARefIdentity]]] = {}
        self._next_node_alias_by_surface_alias: dict[str, int] = {}

    def register_surface(self, surface_id: str) -> str:
        if surface_id in self._surface_alias_by_id:
            return self._surface_alias_by_id[surface_id]
        if self._next_surface_alias >= _SHORT_SURFACE_SPACE:
            raise ServerError("resource_exhausted", "UIA short-ref surface alias space is exhausted")
        alias = _base36(self._next_surface_alias, 2)
        self._next_surface_alias += 1
        self._surface_alias_by_id[surface_id] = alias
        self._surface_id_by_alias[alias] = surface_id
        return alias

    def migrate_surface(self, old_id: str, new_id: str) -> None:
        alias = self._surface_alias_by_id.pop(old_id, None)
        if alias is None:
            self.register_surface(old_id)
            alias = self._surface_alias_by_id.pop(old_id)
        previous = self._surface_alias_by_id.get(new_id)
        # A replacement HWND can already have been seen during the same surface scan. Keep
        # both aliases resolvable, with the old alias as the migrated state's output alias.
        # Node maps are alias-scoped, so historical refs remain unambiguous.
        self._surface_alias_by_id[new_id] = alias
        self._surface_id_by_alias[alias] = new_id
        if previous is not None:
            self._surface_id_by_alias[previous] = new_id
            self._surface_alias_by_id.pop(old_id, None)

    def surface_for_ref(self, ref: str) -> str:
        match = SHORT_UIA_REF_RE.fullmatch(str(ref))
        if match is None:
            raise ServerError("invalid_ref", f"malformed UIA short reference {ref!r}")
        surface = self._surface_id_by_alias.get(match.group("surface"))
        if surface is None:
            raise ServerError("invalid_ref", f"unknown UIA surface alias in reference {ref!r}")
        return surface

    def _node_alias(self, surface_alias: str, node_id: str, identity: UIARefIdentity) -> str:
        aliases = self._node_alias_by_surface_alias.setdefault(surface_alias, {})
        key = (node_id, _stable_uia_identity(identity))
        if key in aliases:
            alias = aliases[key]
            # Textbox names are often their live value. Refresh the saved display identity while
            # keeping the alias so a ref used to rename an inline item follows its committed label.
            self._node_identity_by_surface_alias.setdefault(surface_alias, {})[alias] = (node_id, identity)
            return alias
        next_alias = self._next_node_alias_by_surface_alias.get(surface_alias, 0)
        if next_alias >= _SHORT_NODE_SPACE:
            raise ServerError("resource_exhausted", "UIA short-ref node alias space is exhausted")
        alias = _base36(next_alias, 3)
        self._next_node_alias_by_surface_alias[surface_alias] = next_alias + 1
        aliases[key] = alias
        self._node_identity_by_surface_alias.setdefault(surface_alias, {})[alias] = (node_id, identity)
        return alias

    def ref_for(self, surface_id: str, node_id: str, element: Element, page: Page | None = None) -> str:
        surface_alias = self.register_surface(surface_id)
        identity = _uia_identity_for_element(page, element)
        node_alias = self._node_alias(surface_alias, node_id, identity)
        ref = f"u{surface_alias}:{node_alias}"
        return ref

    def resolve(self, ref: str) -> tuple[str, str, UIARefIdentity | None]:
        match = SHORT_UIA_REF_RE.fullmatch(str(ref))
        if match is None:
            raise ServerError("invalid_ref", f"malformed UIA short reference {ref!r}")
        surface_id = self._surface_id_by_alias.get(match.group("surface"))
        if surface_id is None:
            raise ServerError("invalid_ref", f"unknown UIA surface alias in reference {ref!r}")
        identity_entry = self._node_identity_by_surface_alias.get(match.group("surface"), {}).get(match.group("node"))
        if identity_entry is None:
            raise ServerError("invalid_ref", f"unknown UIA node alias in reference {ref!r}")
        node_id, identity = identity_entry
        return surface_id, node_id, identity


def _uia_identity_for_element(page: Page | None, element: Element) -> UIARefIdentity:
    metadata = identity_metadata(page, element)
    row = metadata.get("row")
    row_identity = None
    if isinstance(row, dict):
        row_identity = tuple(row.get(key) for key in ("collection", "collection_label", "row_key", "row_text", "row"))
    return (
        element.role, element.text, element.context, element.href, element.tag, element.group, row_identity,
    )


def _stable_uia_identity(identity: UIARefIdentity) -> tuple[Any, ...]:
    role, label, context, _href, _tag, _group, row_identity = identity
    # Value-bearing controls often expose their current contents as their accessible name.
    # Keep one alias as that value changes; identity matching still checks their other fields.
    row = uia_identity_metadata(identity).get("row")
    if str(role).casefold() in VALUE_VISIBLE_ROLES or (
        row and row.get("row_key") and str(role).casefold() in {"listitem", "treeitem", "option", "row"}
    ):
        label = ""
    return (
        role,
        label,
        context,
        row.get("collection_label") if row else None,
        row.get("row_key") if row else None,
    )


def uia_identity_metadata(identity: UIARefIdentity) -> dict[str, Any]:
    role, label, context, href, tag, group, row_identity = identity
    metadata: dict[str, Any] = {
        "role": role, "label": label, "context": context, "href": href, "tag": tag, "group": group,
    }
    if row_identity is not None:
        metadata["row"] = dict(zip(("collection", "collection_label", "row_key", "row_text", "row"), row_identity))
    return metadata


def element_from_uia_identity(node_id: str, identity: UIARefIdentity) -> Element:
    role, label, context, href, tag, group, _row_identity = identity
    return Element(id=-1, node_id=node_id, role=role, text=label, context=context, href=href, tag=tag, group=group, source="uia")


def uia_identity_matches(identity: UIARefIdentity, page: Page | None, element: Element) -> bool:
    """Check stable control identity and row membership for a revision-free UIA alias."""
    stale = element_from_uia_identity(element.node_id, identity)
    if not same_element_identity(stale, element):
        return False
    saved_row = uia_identity_metadata(identity).get("row")
    current_row = identity_metadata(page, element).get("row")
    if saved_row is None or current_row is None:
        return saved_row is current_row
    if saved_row.get("collection_label") != current_row.get("collection_label"):
        return False
    if saved_row.get("row_key") or current_row.get("row_key"):
        return bool(saved_row.get("row_key")) and saved_row.get("row_key") == current_row.get("row_key")
    # Without a row key, label and collection identity normally suffice. Row text only
    # breaks ties when multiple same-label controls are present in that collection.
    peers = [
        candidate for candidate in (page.elements if page is not None else [])
        if same_element_identity(stale, candidate)
        and (candidate_row := identity_metadata(page, candidate).get("row")) is not None
        and candidate_row.get("collection_label") == current_row.get("collection_label")
    ]
    if len(peers) > 1 and (saved_row.get("row_text") or current_row.get("row_text")):
        return saved_row.get("row_text") == current_row.get("row_text")
    return True


def compress_ref(ref: str) -> str:
    """Short presentation form: the surface prefix is constant within a session, so refs are
    emitted as r<revision>:<node>. Resolution expands them back against the target surface.

    Note: a stronger compression (u<hwnd>/h<digest> without the uia- prefixes) was measured in
    round 20 and reverted: saving 4.6% of receipt text, it cost far more in agent confusion —
    haiku improvised malformed hybrid refs (bare nodes, canonical-surface+compressed-node mixes)
    because receipts display the canonical surface id alongside compressed refs. Uniformity of
    representation matters more than the character count."""
    match = REF_RE.match(ref)
    if not match:
        return ref
    return f"r{match.group('revision')}:{match.group('node')}"


def expand_ref(ref: str, surface_id: str) -> str:
    """Restore a compressed ref to its canonical form for one surface; canonical refs pass through."""
    if COMPACT_REF_RE.match(ref) and not REF_RE.match(ref):
        return f"{surface_id}:{ref}"
    return ref


MAX_REF_HISTORY = 2_000
MAX_RECOVERY_CANDIDATES = 3


@dataclass(frozen=True)
class AXDisabledTimeout:
    """Evidence for declining one redundant wait. Never used to authorize input."""

    action: dict[str, Any]
    strict_refs: bool
    revision: int
    fingerprint: str
    mutations: int
    expires_at: float


@dataclass
class SurfaceState:
    id: str
    adapter: str
    kind: str
    revision: int = 0
    # True while more than one top-level window of this adapter is open; uia refs stay
    # surface-qualified in that case so cross-window batches cannot silently misbind.
    multi_window: bool = False
    page: Page | None = None
    fingerprint: str = ""
    # UIA only: fingerprint of the page without popup/menu subtrees and focus. A menu or flyout
    # opening over the window does not bump the window's revision (see commit_page).
    base_fingerprint: str = ""
    refs: dict[str, Element] = field(default_factory=dict)
    # Exact historical ref -> extracted identity. Revisioned refs are never rewritten to a different node;
    # this catalog lets a stale ref prove that it still denotes the same visible entity before re-resolution.
    ref_history: dict[str, Element] = field(default_factory=dict)
    # Public ref -> stable visible identity (role/label/context/href plus row membership when known).
    ref_identities: dict[str, dict[str, Any]] = field(default_factory=dict)
    handles: dict[str, str] = field(default_factory=dict)
    # Structural collection identity observed under visible names, labels, handles and extractor ids.
    # Values intentionally exclude row payloads; they are reference schemas used only for fail-closed rediscovery.
    collection_history: dict[str, object] = field(default_factory=dict)
    # Schema-level source observations for collections seen earlier on this surface. Values are small
    # dicts (never rows), grouped per alias key so duplicate names remain visibly ambiguous.
    collection_sources: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    image_revision: int | None = None
    image_frame: dict[str, Any] | None = None
    relevance_oracle: RelevanceOracle | None = None
    content_dirty: bool = False
    navigation_generation: int | None = None
    network_generation: int | None = None
    input_generation: int | None = None
    explicit_open: dict[str, Any] | None = None
    interacted_since_open: bool = False
    # Monotonic count of dispatched mutations on this surface. The committed page is reusable for
    # read-only calls exactly while no dispatch has happened since it was committed; desktop
    # extraction is priced in seconds on large trees, so this is what keeps read-heavy sequences
    # (find, snapshot, read_rows without interleaved actions) from paying full tree walks per call.
    mutations: int = 0
    extracted_at_mutation: int = -1
    # Monotonic clock of the last dispatch and of the last committed extraction. AX reads only reuse a
    # committed page that was walked after asynchronous UI (a System Settings pane, a sheet) had time
    # to settle; see GrounderCore._extract.
    last_dispatch_at: float = 0.0
    extracted_at: float = 0.0
    # Rolling worst full-extraction cost in milliseconds; surfaces with pathological trees (MMC
    # consoles materialize tens of thousands of nodes) report it so agents can price interaction
    # before grinding an attempt away against them.
    extraction_ms_worst: float = 0.0
    uia_ref_registry: UIARefRegistry | None = field(default=None, repr=False)
    # Adapter walk that supplied the committed AX page. Direct commits have no walk evidence.
    ax_walk_generation: int = 0
    ax_disabled_timeout: AXDisabledTimeout | None = field(default=None, repr=False)


def make_ref(surface: str, revision: int, node_id: str) -> str:
    return f"{surface}:r{revision}:{node_id}"


def _remember_identity(state: SurfaceState, ref: str, element: Element) -> None:
    state.ref_identities[ref] = identity_metadata(state.page, element)
    while len(state.ref_identities) > MAX_REF_HISTORY:
        state.ref_identities.pop(next(iter(state.ref_identities)), None)


def ref_for_element(state: SurfaceState, element: Element | None) -> str:
    if element is None or not element.node_id:
        return ""
    ref = make_ref(state.id, state.revision, element.node_id)
    _remember_identity(state, ref, element)
    state.ref_history.setdefault(ref, element)
    if state.adapter == "uia":
        registry = state.uia_ref_registry
        if registry is None:
            registry = state.uia_ref_registry = UIARefRegistry()
        return registry.ref_for(state.id, element.node_id, element, state.page)
    return ref


def normalize_uia_refs(value: Any, state: SurfaceState) -> Any:
    """Normalize every legacy UIA ref in a serialized result to the one public short form."""
    def normalize(item: Any) -> Any:
        if isinstance(item, str):
            if SHORT_UIA_REF_RE.fullmatch(item):
                return item
            if not (REF_RE.fullmatch(item) or COMPACT_REF_RE.fullmatch(item)):
                return item
            try:
                surface, revision, node = parse_ref(item, state)
            except ServerError:
                return item
            if surface != state.id:
                return item
            canonical = make_ref(surface, revision, node)
            element = state.refs.get(make_ref(state.id, state.revision, node)) or state.ref_history.get(canonical)
            return ref_for_element(state, element) if element is not None else item
        if isinstance(item, list):
            return [normalize(child) for child in item]
        if isinstance(item, tuple):
            return [normalize(child) for child in item]
        if isinstance(item, dict):
            return {key: normalize(child) for key, child in item.items()}
        return item

    if state.adapter != "uia":
        return value
    return normalize(value)


def _canonical_node(node: str, surface_id: str) -> str:
    """h<hex> is the compressed presentation of uia digest nodes; canonical internal form keeps the
    uia- prefix. Only uia surfaces mint digest nodes, so other adapters' ids pass through unchanged."""
    if str(surface_id).startswith("uia-") and re.fullmatch(r"h[0-9a-f]+(?:-\d+)?", str(node)):
        return f"uia-{node}"
    return node


def parse_ref(ref: str, state: SurfaceState | None = None) -> tuple[str, int, str]:
    text = str(ref or "")
    match = REF_RE.fullmatch(text)
    if not match:
        compact = COMPACT_REF_RE.fullmatch(text)
        if compact and state is not None:
            return state.id, int(compact.group("revision")), _canonical_node(compact.group("node"), state.id)
        raise ServerError("invalid_ref", f"malformed reference {ref!r}")
    surface = match.group("surface")
    revision = int(match.group("revision"))
    node = match.group("node")
    if state is not None and surface != state.id:
        raise ServerError("wrong_surface", f"reference {ref!r} belongs to {surface}, not {state.id}")
    return surface, revision, _canonical_node(node, surface)


def fingerprint_page(page: Page) -> str:
    payload = page.to_dict()
    hidden_navigation = getattr(page, "hidden_navigation", None)
    if hidden_navigation:
        payload["hidden_navigation"] = hidden_navigation
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _remember_refs(state: SurfaceState, refs: dict[str, Element]) -> None:
    for ref, element in refs.items():
        state.ref_history[ref] = element
        _remember_identity(state, ref, element)
    while len(state.ref_history) > MAX_REF_HISTORY:
        state.ref_history.pop(next(iter(state.ref_history)), None)


POPUP_CONTEXT_SEGMENTS = frozenset({"popup", "context"})


def uia_popup_element(element: Element) -> bool:
    """Whether an extracted element belongs to an open popup/menu subtree grafted into a window page."""
    segments = [part.strip().casefold() for part in str(element.context or "").split(" · ")]
    if any(part in POPUP_CONTEXT_SEGMENTS for part in segments):
        return True
    return str(element.text or "").strip().casefold() in POPUP_CONTEXT_SEGMENTS and element.role in {
        "menu", "other", "group", "window", "pane", "unknown",
    }


def base_fingerprint_page(page: Page) -> str:
    """Fingerprint of the window content underneath any open popup.

    Popup subtrees and focus are excluded, and elements are compared by identity and state rather than
    by positional index, because an inserted popup shifts the indices of everything after it.
    """
    payload = page.to_dict()
    payload["elements"] = [
        [element.role, element.text, element.context, element.tag, element.href, element.node_id, element.value,
         element.checked, element.selected, element.expanded, element.enabled, element.group]
        for element in page.elements
        if not uia_popup_element(element)
    ]

    def without_element_indices(value: Any) -> Any:
        # Row actions and cell element links are positional element indices.
        if isinstance(value, dict):
            return {key: without_element_indices(item) for key, item in value.items() if key not in {"actions", "ref", "element", "element_id"}}
        if isinstance(value, list):
            return [without_element_indices(item) for item in value]
        return value

    payload["collections"] = without_element_indices(payload.get("collections") or [])
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def commit_page(state: SurfaceState, page: Page) -> bool:
    """Commit one extracted page, allocating revisioned refs only when content changed.

    On UIA windows a change confined to an open popup/menu subtree (or to focus moving into it) keeps
    the window's revision: the popup is transient chrome over unchanged content.
    """
    fingerprint = fingerprint_page(page)
    changed = fingerprint != state.fingerprint
    if state.refs:
        _remember_refs(state, state.refs)
    bump = changed or not state.revision
    if changed and state.adapter == "uia":
        previous_base = state.base_fingerprint or (base_fingerprint_page(state.page) if state.page is not None else "")
        current_base = base_fingerprint_page(page)
        state.base_fingerprint = current_base
        if state.revision and previous_base and previous_base == current_base:
            bump = False
            state.fingerprint = fingerprint
    if bump:
        state.revision += 1
        state.fingerprint = fingerprint
    state.ax_walk_generation = 0
    state.page = page
    refs: dict[str, Element] = {}
    for element in page.elements:
        if element.node_id:
            ref = make_ref(state.id, state.revision, element.node_id)
            refs[ref] = element
            _remember_identity(state, ref, element)
    state.refs = refs
    return changed


def ensure_fresh_revision(state: SurfaceState, adapter: SurfaceAdapter) -> Page:
    if state.page is None or not state.fingerprint:
        page = adapter.extract(state.id)
        commit_page(state, page)
        return page
    candidate = adapter.extract(state.id)
    if fingerprint_page(candidate) != state.fingerprint:
        commit_page(state, candidate)
        raise ServerError(
            "stale_revision",
            "the surface changed since the supplied revision was captured",
            {"action": "re-observe or find the target and use the fresh revision", "revision": state.revision},
        )
    return candidate


def _candidate_payloads(state: SurfaceState, elements: list[Element], capabilities: dict[str, bool] | None = None) -> list[dict[str, Any]]:
    payloads = []
    for element in elements[:MAX_RECOVERY_CANDIDATES]:
        ref = ref_for_element(state, element)
        payload = control_descriptor(element, ref, capabilities=capabilities)
        payload["act_call"] = {"tool": "act", "arguments": {"action": {"op": "click", "ref": ref}}}
        payloads.append(payload)
    return payloads


def _stale_control_payload(state: SurfaceState, element: Element) -> dict[str, Any]:
    ref = ref_for_element(state, element)
    return {
        "ref": ref,
        "role": element.role,
        "label": element.text,
        "parent": element.context,
        "act_call": {"tool": "act", "arguments": {"action": {"op": "click", "ref": ref}}},
    }


def _stale_alternatives(state: SurfaceState, page: Page, stale: Element | None) -> list[dict[str, Any]]:
    if stale is not None:
        exactish = [
            element for element in page.elements
            if element.role == stale.role and (element.text == stale.text or element.context == stale.context)
        ]
        if exactish:
            return [_stale_control_payload(state, element) for element in exactish[:MAX_RECOVERY_CANDIDATES]]
    actionable_roles = {"button", "link", "textbox", "searchbox", "combobox", "checkbox", "radio", "option", "tab", "menuitem"}
    controls = [element for element in page.elements if element.node_id and element.role in actionable_roles]
    return [_stale_control_payload(state, element) for element in controls[:MAX_RECOVERY_CANDIDATES]]


def stale_recovery(
    state: SurfaceState,
    *,
    extract: Callable[[], Page],
    short_view: Callable[[SurfaceState, Page, int], tuple[str, int]],
    stale: Element | None = None,
) -> dict[str, Any]:
    try:
        page = extract()
        text, _tokens = short_view(state, page, 100)
        alternatives = _stale_alternatives(state, page, stale)
        return {"action": "use a fresh ref only after checking the target identity", "view": text, "alternatives": alternatives}
    except Exception:
        return {"action": "re-observe or find the target and use a fresh ref"}


def check_revision(state: SurfaceState, revision: int, recovery: Callable[[], dict[str, Any]]) -> None:
    if isinstance(revision, bool) or not isinstance(revision, int):
        raise ServerError("invalid_argument", "revision must be the integer revision returned by observe/find")
    if revision != state.revision:
        raise ServerError(
            "stale_revision",
            f"revision {revision} is stale; current revision is {state.revision}",
            recovery(),
        )


VALUE_VISIBLE_ROLES = {"textbox", "searchbox", "combobox", "spinbutton"}


def same_element_identity(stale: Element, current: Element) -> bool:
    """Strict visible-entity identity used before a stale ref may be rebound.

    Dynamic state (checked/selected/value/expanded) is deliberately excluded: it is the result of interaction.
    Identity is the stable entity description — role, label, semantic context, tag and route. In editable
    controls the visible text is often the value itself, so context/tag identity must survive a successful edit;
    ambiguous same-context editables still fail closed because they produce multiple matches. A group label is
    enforced whenever either extraction exposes one, which separates same-labelled size/color/radio options.
    """
    if (stale.role, stale.context, stale.tag, stale.href) != (current.role, current.context, current.tag, current.href):
        return False
    if stale.role not in VALUE_VISIBLE_ROLES and stale.text != current.text:
        return False
    if stale.role in VALUE_VISIBLE_ROLES and stale.text and current.text:
        # Editable text is excluded from strict identity because interaction changes it, but the kind of
        # content is still identity evidence: a one-line filename field never rebinds to a multi-line
        # document body. Without this guard a dead save-panel ref can rebind into the document editor and
        # a replace-type rewrites the whole document instead of failing stale.
        stale_lines = "\n" in stale.text or "\r" in stale.text
        current_lines = "\n" in current.text or "\r" in current.text
        if stale_lines != current_lines:
            return False
        shorter, longer = sorted((len(stale.text), len(current.text)))
        if shorter < 40 and longer > max(120, shorter * 4):
            return False
    if stale.group or current.group:
        return stale.group == current.group
    return True


def identity_candidates(page: Page | None, stale: Element) -> list[Element]:
    if page is None:
        return []
    matches = [element for element in page.elements if element.node_id and same_element_identity(stale, element)]
    unique: dict[str, Element] = {}
    for element in matches:
        unique.setdefault(element.node_id, element)
    return list(unique.values())


def _recovery_with_candidates(
    recovery: Callable[[Element | None], dict[str, Any]],
    stale: Element | None,
    candidates: list[dict[str, Any]],
) -> dict[str, Any]:
    base = recovery(stale)
    if isinstance(base, dict):
        out = dict(base)
    else:
        out = {"detail": base}
    out["candidates"] = candidates
    return out


def _validate_resolution(
    state: SurfaceState,
    adapter: SurfaceAdapter,
    node: str,
    stale: Element,
    recovery: Callable[[Element | None], dict[str, Any]],
) -> dict[str, Any]:
    resolution = (
        adapter.resolve_page(state.page, node)
        if isinstance(adapter, DesktopAdapter) and state.page is not None
        else adapter.resolve(state.id, node)
    )
    if resolution is None:
        raise ServerError("stale_ref", "the backing node no longer exists", recovery(stale))
    if not resolution.get("enabled", False):
        raise ServerError("disabled", "the target is disabled", {"action": "choose an enabled control"})
    if not resolution.get("modal_owner", True):
        raise ServerError(
            "modal_blocked",
            "a modal dialog owns input and does not contain this target",
            {
                "dispatched": False,
                "action": "inspect the dialog with a fresh snapshot; use a control inside it, wait for it to close, or report the action blocked instead of retrying the same ref",
            },
        )
    return resolution


def _stale_rebind_candidates(
    state: SurfaceState,
    adapter: SurfaceAdapter,
    stale: Element,
    metadata: dict[str, Any],
) -> tuple[list[Element], Element | None, list[tuple[float, Element]], list[dict[str, Any]]]:
    candidates = identity_candidates(state.page, stale)
    fuzzy, ranked = best_identity_candidate(state.page, stale, metadata)
    if len(candidates) != 1 and fuzzy is not None:
        candidates = [fuzzy]
    candidate_pool = candidates or [element for _score, element in ranked]
    payloads = _candidate_payloads(state, candidate_pool, getattr(adapter, "capabilities", None))
    return candidates, fuzzy, ranked, payloads


def _raise_stale_rebind_error(
    state: SurfaceState,
    stale: Element,
    ref_revision: int | None,
    candidates: list[Element],
    ranked: list[tuple[float, Element]],
    payloads: list[dict[str, Any]],
    recovery: Callable[[Element | None], dict[str, Any]],
) -> None:
    status = "ambiguous" if candidates or ranked else "gone"
    detail = (
        f"the short reference identity is {status}"
        if ref_revision is None else
        f"reference revision {ref_revision} is stale and its original target is {status}"
    )
    raise ServerError(
        "stale_revision",
        f"{detail}; current revision is {state.revision}",
        _recovery_with_candidates(recovery, stale, payloads),
    )


def _strict_row_identity_match(old_row: dict[str, Any] | None, new_row: dict[str, Any] | None) -> bool:
    """Stable row membership for strict batch re-resolution.

    Compares collection identity and the stable row key, falling back to row text only when the key is
    empty and to the row index only when both key and text are absent — positions shift under sorting,
    so an index is evidence of last resort, never a primary key.
    """
    if not old_row and not new_row:
        return True
    if not old_row or not new_row:
        return False
    if old_row.get("collection") != new_row.get("collection"):
        return False
    if old_row.get("collection_label") != new_row.get("collection_label"):
        return False
    if old_row.get("row_key") or new_row.get("row_key"):
        return old_row.get("row_key") == new_row.get("row_key")
    if old_row.get("row_text") or new_row.get("row_text"):
        return old_row.get("row_text") == new_row.get("row_text")
    return old_row.get("row") == new_row.get("row")


def validate_ref(
    state: SurfaceState,
    adapter: SurfaceAdapter,
    ref: str,
    recovery: Callable[[Element | None], dict[str, Any]],
    *,
    strict: bool = False,
) -> tuple[Element, dict[str, Any], str]:
    """Validate a live ref, safely rebinding an old revision only to the same unambiguous entity.

    Rebinding is not fuzzy matching: the old extracted identity must have been seen by this server, and the
    current page must contain exactly one element with the same role, label, context, tag, href and exposed
    group. Zero matches means gone; multiple matches means ambiguous. Both cases fail with fresh candidate refs.
    """
    short_ref = SHORT_UIA_REF_RE.fullmatch(str(ref)) is not None
    short_identity: UIARefIdentity | None = None
    if short_ref:
        registry = state.uia_ref_registry
        if state.adapter != "uia" or registry is None:
            raise ServerError("invalid_ref", f"UIA short reference {ref!r} cannot be resolved on this surface")
        ref_surface, node, short_identity = registry.resolve(str(ref))
        if ref_surface != state.id:
            raise ServerError("wrong_surface", f"reference {ref!r} belongs to {ref_surface}, not {state.id}")
        ref = str(ref)
        ref_revision = state.revision
        current_ref = make_ref(state.id, state.revision, node)
        element = state.refs.get(current_ref)
        if element is not None and short_identity is not None and uia_identity_matches(short_identity, state.page, element):
            resolution = _validate_resolution(state, adapter, node, element, recovery)
            return element, resolution, node
        stale = element_from_uia_identity(node, short_identity) if short_identity is not None else None
    else:
        ref = expand_ref(ref, state.id)
        _surface, ref_revision, node = parse_ref(ref, state)
        element = state.refs.get(ref)
        if element is not None and ref_revision == state.revision:
            resolution = _validate_resolution(state, adapter, node, element, recovery)
            return element, resolution, node
        stale = element or state.ref_history.get(ref)
    if stale is None and str(node).startswith("uia-h") and state.page is not None:
        digest_matches = [item for item in state.page.elements if item.node_id == node]
        if len(digest_matches) == 1:
            # Content-digest node ids are deterministic identity proofs by design: control type, name
            # and the nearest ancestor chain. Exactly one match on the live page is the same strength
            # of evidence the ref catalog would carry — this is the path cross-surface rebinding takes
            # after window recreation, where the catalog by construction has no record.
            stale = digest_matches[0]
    if stale is None:
        detail = f"reference {ref!r} is not live at revision {state.revision} and its original identity is unknown"
        recovery_data = recovery(None)
        if short_ref:
            recovery_data = dict(recovery_data or {})
            recovery_data["next_call"] = {"tool": "snapshot", "arguments": {"surface": state.id}}
        raise ServerError("stale_ref", detail, recovery_data)
    metadata = (
        uia_identity_metadata(short_identity)
        if short_ref and short_identity is not None
        else state.ref_identities.get(ref) or identity_metadata(None, stale)
    )
    if strict:
        # Batch steps must never rebind to a lookalike: exactly one identity match at the original node id,
        # with stable row membership when the control belongs to a collection row.
        matches = identity_candidates(state.page, stale)
        if len(matches) > 1 and stale.role in VALUE_VISIBLE_ROLES and stale.text:
            # Editable identity ignores visible text because an edit can rewrite it, which makes two
            # same-context fields (Email address, Full name) match each other. An unchanged exact label
            # that singles out one of them is stronger evidence, so a form batch can continue past its
            # first edit; if the label does not narrow to one, the step still fails closed.
            exact = [element for element in matches if element.text == stale.text]
            if len(exact) == 1:
                matches = exact
        if len(matches) != 1 and isinstance(adapter, DesktopAdapter) and state.page is not None:
            # Native sibling/context text often includes the very display value that the previous click
            # changed (Calculator is the clearest case). The same traversal node with the same role,
            # label, tag and group is still one visible control; do not force a screenshot/re-snapshot
            # merely because surrounding state text updated.
            matches = [
                element for element in state.page.elements
                if element.node_id == node
                and (element.role, element.text, element.tag, element.href) == (stale.role, stale.text, stale.tag, stale.href)
                and not ((stale.group or element.group) and stale.group != element.group)
            ]
        if len(matches) == 1:
            fresh_metadata = identity_metadata(state.page, matches[0])
            # Identity-proven node ids (uia-h<digest>, covering both OS runtime ids and the
            # path-independent content digests) prove element identity across extractions on their own.
            # Everything else — positional web ids, automation-id and path fallbacks — can collide with
            # a lookalike after a content shift, so those keep the row-membership corroboration; on
            # desktop, where native node ids are traversal positions that shift when one display row is
            # inserted, exact unique visible identity is stronger than the positional shell and a
            # non-exact match is acceptable when the row identity corroborates it.
            runtime_proven = str(node).startswith("uia-h")
            node_matches = matches[0].node_id == node or isinstance(adapter, DesktopAdapter)
            strict_ok = (matches[0].node_id == node and runtime_proven) or (
                node_matches and _strict_row_identity_match(metadata.get("row"), fresh_metadata.get("row"))
            )
        else:
            strict_ok = False
        if not strict_ok and len(matches) == 0 and isinstance(adapter, DesktopAdapter):
            # Zero content matches on a freshly extracted page is often a transient rebuild state, not a
            # destroyed control: Qt/Chromium panels re-render asynchronously after category switches and
            # window recreation, and an extraction that lands mid-rebuild sees an empty or partial tree.
            # Settle once inside a tight budget and re-extract before declaring the ref dead — strictly
            # cheaper than the failure path, which costs the agent a full find/snapshot roundtrip.
            import time as _settle_time
            _settle_time.sleep(0.25)
            try:
                recandidate = adapter.extract(state.id)
            except Exception:
                recandidate = None
            if recandidate is not None:
                commit_page(state, recandidate)
                matches = identity_candidates(state.page, stale)
                if len(matches) == 1:
                    fresh_metadata = identity_metadata(state.page, matches[0])
                    runtime_proven = str(node).startswith("uia-h")
                    node_matches = matches[0].node_id == node or isinstance(adapter, DesktopAdapter)
                    strict_ok = (matches[0].node_id == node and runtime_proven) or (
                        node_matches and _strict_row_identity_match(metadata.get("row"), fresh_metadata.get("row"))
                    )
        if not strict_ok:
            if state.adapter == "ax":
                recovery_data = {"action": "capture a fresh snapshot before continuing", "dispatched": False}
            else:
                recovery_data = recovery(stale)
            if short_ref:
                recovery_data = dict(recovery_data or {})
                recovery_data["next_call"] = {"tool": "snapshot", "arguments": {"surface": state.id}}
            raise ServerError(
                "stale_ref",
                "the batch reference no longer identifies the same unique element",
                recovery_data or {"action": "capture a fresh snapshot before continuing"},
            )
        candidates, fuzzy, ranked, candidate_payloads = matches, None, [], []
    else:
        try:
            candidates, fuzzy, ranked, candidate_payloads = _stale_rebind_candidates(state, adapter, stale, metadata)
            if short_ref and short_identity is not None:
                candidates = [
                    candidate for candidate in candidates
                    if uia_identity_matches(short_identity, state.page, candidate)
                ]
                if len(candidates) == 1:
                    fuzzy, ranked = None, []
                    candidate_payloads = _candidate_payloads(state, candidates, getattr(adapter, "capabilities", None))
        except ServerError as exc:
            if not short_ref:
                raise
            recovery_data = dict(exc.recovery) if isinstance(exc.recovery, dict) else {}
            recovery_data["next_call"] = {"tool": "snapshot", "arguments": {"surface": state.id}}
            raise ServerError("stale_ref", exc.detail, recovery_data) from exc
    if len(candidates) != 1:
        try:
            _raise_stale_rebind_error(
                state, stale, None if short_ref else ref_revision, candidates, ranked, candidate_payloads, recovery,
            )
        except ServerError as exc:
            if not short_ref:
                raise
            recovery_data = dict(exc.recovery) if isinstance(exc.recovery, dict) else {}
            recovery_data["next_call"] = {"tool": "snapshot", "arguments": {"surface": state.id}}
            raise ServerError("stale_ref", exc.detail, recovery_data) from exc

    element = candidates[0]
    node = element.node_id
    resolution = _validate_resolution(state, adapter, node, stale, recovery)
    resolution = dict(resolution)
    resolution["re_resolved"] = True
    resolution["identity_match"] = "exact_role_label_context" if fuzzy is None else "recorded_visible_identity"
    resolution["original_ref"] = ref
    if short_ref and resolution["identity_match"] != "exact_role_label_context":
        recovery_data = recovery(element)
        recovery_data = dict(recovery_data or {})
        recovery_data["next_call"] = {"tool": "snapshot", "arguments": {"surface": state.id}}
        raise ServerError("stale_ref", f"reference {ref!r} no longer resolves by exact identity", recovery_data)
    return element, resolution, node
