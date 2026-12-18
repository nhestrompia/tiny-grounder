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


COMPRESSED_SURFACE_NODE_RE = re.compile(r"^u(?P<hwnd>\d+):r(?P<revision>\d+):(?P<node>h[0-9a-f]+(?:-\d+)?)$")


def compress_ref(ref: str, *, keep_surface: bool = False) -> str:
    """Short presentation form. Node digests lose their redundant inner uia- prefix; surface-qualified
    refs compress uia-<hwnd> to u<hwnd>; surface-less refs stay r<revision>:<node>. Every transform is
    a mechanical rewrite reversed by expand_ref — the canonical internal form never changes."""
    match = REF_RE.match(ref)
    if not match:
        return ref
    node = match.group("node")
    short_node = node[4:] if re.fullmatch(r"uia-h[0-9a-f]+(?:-\d+)?", node) else node
    if keep_surface:
        surface = match.group("surface")
        surface_match = re.fullmatch(r"uia-(\d+)", surface)
        if surface_match and short_node != node:
            return f"u{surface_match.group(1)}:r{match.group('revision')}:{short_node}"
        return f"{surface}:r{match.group('revision')}:{short_node}"
    return f"r{match.group('revision')}:{short_node}"


def expand_ref(ref: str, surface_id: str) -> str:
    """Restore a compressed ref to its canonical form for one surface; canonical refs pass through."""
    compressed = COMPRESSED_SURFACE_NODE_RE.fullmatch(str(ref or ""))
    if compressed:
        return f"uia-{compressed.group('hwnd')}:r{compressed.group('revision')}:uia-{compressed.group('node')}"
    if COMPACT_REF_RE.match(ref) and not REF_RE.match(ref):
        node = COMPACT_REF_RE.match(ref).group("node")  # type: ignore[union-attr]
        short = re.fullmatch(r"h[0-9a-f]+(?:-\d+)?", node)
        # The h<hex> shorthand only exists for uia digest nodes; other adapters' canonical ids pass through.
        canonical_node = f"uia-{node}" if short and str(surface_id).startswith("uia-") else node
        revision = COMPACT_REF_RE.match(ref).group("revision")  # type: ignore[union-attr]
        return f"{surface_id}:r{revision}:{canonical_node}"
    return ref
MAX_REF_HISTORY = 2_000
MAX_RECOVERY_CANDIDATES = 3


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
    # Rolling worst full-extraction cost in milliseconds; surfaces with pathological trees (MMC
    # consoles materialize tens of thousands of nodes) report it so agents can price interaction
    # before grinding an attempt away against them.
    extraction_ms_worst: float = 0.0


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
    # Compression is a uia-only presentation contract, measured on the Windows bench: web snapshots,
    # receipts and refs stay byte-identical to the pre-round-8 shape the published WebArena results were
    # measured with, and ax keeps the canonical form the macOS fixture suite is written against.
    if state.adapter == "uia":
        if getattr(state, "multi_window", False):
            # Multi-window sessions need the surface in every ref, but not its full width:
            # u<hwnd>:r<rev>:h<digest> carries the same routing information in two thirds the chars.
            return compress_ref(ref, keep_surface=True)
        return compress_ref(ref)
    return ref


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


def commit_page(state: SurfaceState, page: Page) -> bool:
    """Commit one extracted page, allocating revisioned refs only when content changed."""
    fingerprint = fingerprint_page(page)
    changed = fingerprint != state.fingerprint
    if state.refs:
        _remember_refs(state, state.refs)
    if changed or not state.revision:
        state.revision += 1
        state.fingerprint = fingerprint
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
    ref_revision: int,
    candidates: list[Element],
    ranked: list[tuple[float, Element]],
    payloads: list[dict[str, Any]],
    recovery: Callable[[Element | None], dict[str, Any]],
) -> None:
    detail = (
        f"reference revision {ref_revision} is stale and its original target is ambiguous"
        if candidates or ranked else
        f"reference revision {ref_revision} is stale and its original target is gone"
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
    ref = expand_ref(ref, state.id)
    _surface, ref_revision, node = parse_ref(ref, state)
    element = state.refs.get(ref)
    if element is not None and ref_revision == state.revision:
        resolution = _validate_resolution(state, adapter, node, element, recovery)
        return element, resolution, node

    stale = element or state.ref_history.get(ref)
    if stale is None:
        detail = f"reference {ref!r} is not live at revision {state.revision} and its original identity is unknown"
        raise ServerError("stale_ref", detail, recovery(None))
    metadata = state.ref_identities.get(ref) or identity_metadata(None, stale)
    if strict:
        # Batch steps must never rebind to a lookalike: exactly one identity match at the original node id,
        # with stable row membership when the control belongs to a collection row.
        matches = identity_candidates(state.page, stale)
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
            raise ServerError(
                "stale_ref",
                "the batch reference no longer identifies the same unique element",
                {"action": "capture a fresh snapshot before continuing"},
            )
        candidates, fuzzy, ranked, candidate_payloads = matches, None, [], []
    else:
        candidates, fuzzy, ranked, candidate_payloads = _stale_rebind_candidates(state, adapter, stale, metadata)
    if len(candidates) != 1:
        _raise_stale_rebind_error(state, stale, ref_revision, candidates, ranked, candidate_payloads, recovery)

    element = candidates[0]
    node = element.node_id
    resolution = _validate_resolution(state, adapter, node, stale, recovery)
    resolution = dict(resolution)
    resolution["re_resolved"] = True
    resolution["identity_match"] = "exact_role_label_context" if fuzzy is None else "recorded_visible_identity"
    resolution["original_ref"] = ref
    return element, resolution, node
