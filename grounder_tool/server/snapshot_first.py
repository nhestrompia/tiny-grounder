"""Snapshot-first primary core operations mixed into GrounderCore."""

from __future__ import annotations

import json
import time

from typing import Any
from urllib.parse import parse_qsl, urljoin, urlparse

from grounder.records import Page
from grounder_tool.server.actions import REF_ACTION_KEYS
from grounder_tool.server.collection_identity import unique_collection_source
from grounder_tool.server.adapter import AdapterError, DesktopAdapter
from grounder_tool.server.destination_match import choose_path_match, discover_paths
from grounder_tool.server.desktop_file_panel import file_panel_next_call, windows_file_dialog_next_call
from grounder_tool.server.errors import ServerError
from grounder_tool.server.find_text import find_text_data, text_matches
from grounder_tool.server.inputs import collection_candidates, normalize_max_pages, normalize_read_rows_plan, resolve_collection_name
from grounder_tool.server.linked_reads import page_linked_read_hint, primary_listing_collection, rank_linked_hint, validate_linked_input
from grounder_tool.server.navigation import DestinationNavigator, NavigationResult
from grounder_tool.server.navigation_model import Arrival, Destination, classify_menu_path, parse_destination, parse_view
from grounder_tool.server.recovery import enrich_error_payload
from grounder_tool.server.form_receipt import receipt_form_controls
from grounder_tool.server.receipts import (
    bounded_receipt_labels,
    compact_act_receipt,
    compact_open_receipt,
    compact_desktop_error,
    enrich_desktop_act_receipt,
    enrich_desktop_open_receipt,
    receipt_headers,
    receipt_label,
)
from grounder_tool.server.refs import (
    COMPACT_REF_RE,
    REF_RE,
    SHORT_UIA_REF_RE,
    SurfaceState,
    compress_ref,
    expand_ref,
    fingerprint_page,
    identity_candidates,
    make_ref,
    normalize_uia_refs,
    parse_ref,
    validate_ref,
)
from grounder_tool.server.row_actions import action_needs_row_resolution, resolve_row_scoped_action
from grounder_tool.server.semantic import (
    NavigationEdge,
    active_view_state,
    canonical_label,
    infer_breadcrumb,
    navigation_collection,
    navigation_edges,
    observable_navigation_edges,
    semantic_collection_names,
)
from grounder_tool.server.snapshot import DEFAULT_SNAPSHOT_BUDGET, collection_row_previews, collection_snapshot, compact_post_state, snapshot_data
from grounder_tool.server.uia_serialization import compact_uia_act_receipt, compact_uia_data, compact_uia_read_rows

# Compact default projection for Windows UIA; see SnapshotOperationsMixin.snapshot. The budget is a
# cap, not a target: sparse windows stay small while dense windows avoid losing controls too early.
DEFAULT_UIA_SNAPSHOT_BUDGET = 600
_OBSERVATIONS = frozenset({"wait", "snapshot", "find", "screenshot", "ocr"})
# How long a web read_rows that found no matching collection re-reads the page for rows still loading.
LATE_COLLECTION_WAIT_SECONDS = 2.0
DEFAULT_DESKTOP_SNAPSHOT_BUDGET = 2400
DEFAULT_AX_SNAPSHOT_BUDGET = 1200
from grounder_tool.server.sql_collection import resolve_sql_collection
from grounder_tool.server.sql_translate import needs_sql_translation, translate_plan_to_sql
from grounder_tool.server.static_population import DEFAULT_POPULATION_TIME_BUDGET_SECONDS
from grounder_tool.server.traverse import DEFAULT_TRAVERSE_MAX_PAGES
from grounder_tool.server.waits import wait_until

MAX_OBSERVED_HREF_CHARS = 200  # matches MAX_HREF in grounder/extract/dom.js


def _compact_path_taken(result: NavigationResult, destination: Destination) -> list[dict[str, Any]]:
    """Keep causally useful hops and omit exploratory dead ends from the model-facing receipt."""
    wanted = {canonical_label(part) for part in destination.path}
    wanted.update(canonical_label(part) for part in (result.matched_path or ()))
    useful = [
        step for step in result.steps
        if canonical_label(step.edge.get("label", "")) in wanted
    ]
    if not useful:
        useful = [step for step in result.steps if not step.exploratory]
    return [
        {"edge": step.edge, "action": step.action, "outcome": step.outcome, "latency_ms": step.latency_ms}
        for step in useful
    ]


def _corrected_open_call(candidates: list[dict[str, Any]], *, uia: bool = False) -> dict[str, Any] | None:
    for candidate in candidates:
        path = candidate.get("path")
        if isinstance(path, list) and path:
            if uia and any(
                "context" in str(part).strip().casefold()
                or "popup" in str(part).strip().casefold()
                or str(part).strip().casefold() in {"menu", "menubar", "menu bar"}
                for part in path
            ):
                continue
            return {"tool": "open", "arguments": {"destination": " > ".join(str(part) for part in path)}}
    return None


def _add_open_recovery(
    data: dict[str, Any], result: NavigationResult, view_request: Any, destination: Destination, status: str,
    *, uia: bool = False,
) -> None:
    if result.candidates:
        data["candidates"] = result.candidates
        corrected = _corrected_open_call(result.candidates, uia=uia)
        if corrected is not None and status in {"partial", "unsupported"}:
            data["next_call"] = corrected
    if result.failures:
        data["failures"] = result.failures
    interpreted_as = [*view_request.interpreted_as, *result.interpreted_as]
    if interpreted_as:
        data["interpreted_as"] = interpreted_as
    if result.matched_path:
        data["matched_destination"] = {"path": list(result.matched_path), "kind": destination.kind}
    if result.suggested_action:
        data["suggested_action"] = result.suggested_action
        data["view_alternatives"] = [result.suggested_action]
        if status in {"partial", "pending"}:
            data["next_call"] = result.suggested_action


def _same_url(observed: str, requested: str) -> bool:
    if observed == requested:
        return True
    a, b = urlparse(observed), urlparse(requested)
    a_query = sorted(parse_qsl(a.query, keep_blank_values=True))
    b_query = sorted(parse_qsl(b.query, keep_blank_values=True))
    return (a.scheme, a.netloc, a.path.rstrip("/"), a_query) == (b.scheme, b.netloc, b.path.rstrip("/"), b_query)


def key_value_receipts(collections: list[Any], exclude_id: str = "") -> dict[str, Any]:
    def sort_key(collection: Any) -> int:
        return 1 if str(collection.label or "").endswith(" Totals") else 0

    out: dict[str, Any] = {}
    candidates = sorted(
        (item for item in collections if item.kind == "key_value" and item.id != exclude_id),
        key=sort_key,
    )
    for collection in candidates:
        if len(out) >= 3:
            break
        fields: dict[str, str] = {}
        for row in collection.rows[:5]:
            field = next((cell for cell in row.cells if cell.column == "field"), None)
            value = next((cell for cell in row.cells if cell.column == "value"), None)
            if field is None or value is None or not field.text or field.text in fields:
                continue
            fields[receipt_label(field.text, 48)] = receipt_label(value.text, 120)
        if fields:
            out[receipt_label(collection.label or collection.id, 48)] = fields
    return out


def _reload_requested(target: Any) -> bool:
    return isinstance(target, dict) and target.get("reload") is True


def _target_without_reload(target: Any) -> Any:
    if not isinstance(target, dict) or "reload" not in target:
        return target
    out = {key: value for key, value in target.items() if key != "reload"}
    return out if len(out) != 1 or "url" not in out else out["url"]



def _qualify_ax_find_calls(state: SurfaceState, page: Page, data: dict[str, Any]) -> None:
    """Keep disabled controls inspectable without inviting a ten-second click wait."""
    disabled = {
        make_ref(state.id, state.revision, e.node_id): e
        for e in page.elements if e.node_id and e.enabled is False
    }
    blocked = None
    for match in data["matches"]:
        element = disabled.get(match.get("ref"))
        if element is None:
            continue
        match["enabled"] = False
        call = match.get("call") or {}
        if call.get("tool") == "act":
            match.pop("call")
            if data.get("next_call") == call:
                data.pop("next_call")
                blocked = element

    # A weaker text match or a button in a different dialog is not a substitute.
    if blocked is None or blocked.role != "button" or blocked.text.casefold() != data["query"].casefold():
        return
    alternatives = [
        e for e in identity_candidates(page, blocked)
        if e.enabled and e.in_viewport and e.active_region == blocked.active_region
    ]
    if len(alternatives) == 1:
        ref = make_ref(state.id, state.revision, alternatives[0].node_id)
        for match in data["matches"]:
            if match.get("ref") == ref and match.get("type") == "control" and "call" in match:
                data["next_call"] = match["call"]
                break


def _any_full_match(matches: list[dict[str, Any]], text: str) -> bool:
    """Whether some find match carries the whole query text (its label, path or cells)."""
    wanted = canonical_label(text)
    if not wanted:
        return True
    for match in matches:
        parts = [str(match.get("text") or ""), " ".join(str(part) for part in match.get("path") or [])]
        parts.extend(str(cell.get("text") or "") for cell in match.get("cells") or [] if isinstance(cell, dict))
        if any(wanted in canonical_label(part) for part in parts):
            return True
    return False

class SnapshotOperationsMixin:
    """Primary five-tool API. These methods share storage, revision and traversal invariants with the core."""

    # ---- surface resolution ----------------------------------------------------------

    def _surface_choices(self) -> list[dict[str, Any]]:
        return [
            {"id": item.get("id"), "adapter": item.get("adapter"), "kind": item.get("kind"), "title": item.get("title"), "url": item.get("url")}
            for item in self._sync_surfaces()
        ]

    def _ambiguous_surface_recovery(self) -> dict[str, Any]:
        return {"surfaces": self._surface_choices()}

    def _resolve_surface(
        self,
        surface: str | None = None,
        *,
        read_only: bool = False,
        attach_frontmost: bool = False,
        platform: str | None = None,
        use_default_platform: bool = True,
        remember_selection: bool = True,
    ) -> SurfaceState:
        explicit_platform = self._validate_platform(platform)
        if explicit_platform is None and self._desktop_only():
            explicit_platform = "desktop"
        if explicit_platform is not None:
            self._require_platform_available(explicit_platform)
        listed_surfaces = self._sync_surfaces()
        # Auxiliary shell chrome (the Windows taskbar) stays addressable by id but is never an implicit
        # default unless it really holds foreground; otherwise its mere presence would make every
        # single-window desktop ambiguous. Adapters without auxiliary surfaces are unaffected.
        surfaces = [item for item in listed_surfaces if item.get("active") or not item.get("auxiliary")]

        def info_platform(info: dict[str, Any]) -> str:
            adapter = self.adapters.get(str(info.get("adapter") or ""))
            return self._adapter_platform(adapter) if adapter is not None else "web"

        def matching(platform_name: str) -> list[dict[str, Any]]:
            return [item for item in surfaces if info_platform(item) == platform_name]

        def attach_desktop_frontmost() -> SurfaceState | None:
            if not attach_frontmost:
                return None
            for adapter in self.adapters.values():
                open_frontmost = getattr(adapter, "open_frontmost", None)
                if isinstance(adapter, DesktopAdapter) and callable(open_frontmost):
                    return self._state(open_frontmost())
            return None

        def remember(state: SurfaceState) -> SurfaceState:
            # A preflight lookup must never supply a pin for an upcoming mutation.
            if remember_selection:
                self._last_resolved_surface_id = state.id
            return state

        def resolve_listed(sid: str) -> SurfaceState:
            # _sync_surfaces just registered every listed surface. Reuse that
            # inventory for this read only. Writes and aliases need fresh validation.
            if read_only and sid in self._last_live_surface_ids and sid in self.states:
                return self.states[sid]
            return self._state(sid)

        def choose_platform_surface(platform_name: str, *, attach_missing_desktop: bool = True) -> SurfaceState:
            candidates = matching(platform_name)
            active_candidates = [item for item in candidates if item.get("active")]
            if len(active_candidates) == 1:
                return remember(resolve_listed(str(active_candidates[0]["id"])))
            if len(candidates) == 1:
                return remember(resolve_listed(str(candidates[0]["id"])))
            if not candidates and platform_name == "desktop" and attach_missing_desktop:
                attached = attach_desktop_frontmost()
                if attached is not None:
                    return remember(attached)
            if not candidates:
                raise ServerError(
                    "unknown_surface",
                    f"no {platform_name} surface is open; call open with platform='{platform_name}' first",
                    {"surfaces": self._surface_choices(), "platform": platform_name},
                )
            if platform_name == "desktop":
                fallback = desktop_fallback(candidates, active_candidates)
                if fallback is not None:
                    return fallback
            raise ServerError(
                "ambiguous_surface",
                f"multiple {platform_name} surfaces are open; pass surface",
                {"surfaces": self._surface_choices(), "platform": platform_name},
            )

        def desktop_fallback(candidates: list[dict[str, Any]], active_candidates: list[dict[str, Any]]) -> SurfaceState | None:
            # Read-only calls may fall back to the z-topmost desktop window: enumeration is z-ordered
            # (EnumWindows), acting on a window raises it, and the foreground query can miss the interactive
            # session entirely. Misreading the wrong window costs the agent one glance at unfamiliar content;
            # mutations deliberately never take this path — a mistargeted click or keystroke corrupts state.
            if read_only and not active_candidates:
                for item in candidates:
                    if isinstance(self.adapters.get(str(item.get("adapter") or "")), DesktopAdapter):
                        return resolve_listed(str(item["id"]))
            # Mutations never guess z-order — except when the foreground query missed every enumerated
            # surface (a transient overlay stole foreground, or the cross-session query read zero). Then the
            # UIA surface the agent has been acting in is what it means; the pin expires with the surface.
            if not active_candidates:
                pinned = getattr(self, "_last_resolved_surface_id", "") or ""
                pinned_item = next((item for item in candidates if str(item.get("id")) == pinned), None)
                if pinned_item is not None and str(pinned_item.get("adapter") or "") == "uia":
                    try:
                        return resolve_listed(pinned)
                    except AdapterError as exc:
                        if exc.code not in {"unavailable", "surface_closed", "unknown_surface"}:
                            raise
                        # UIA enumeration can briefly retain a HWND after its window closed. Evict the
                        # dead cached state (or migrate it if the adapter certified a replacement).
                        self._evict_dead_uia_state(pinned)
            return None

        value = str(surface or "").strip()
        if value and value not in {"current", "active"}:
            if urlparse(value).scheme:
                matches = [item for item in surfaces if item.get("url") and _same_url(str(item["url"]), value)]
                if len(matches) == 1:
                    state = resolve_listed(str(matches[0]["id"]))
                    self._validate_state_platform(state, explicit_platform)
                    return remember(state)
                if len(matches) > 1:
                    raise ServerError("ambiguous_surface", f"URL {value!r} matches multiple surfaces", {"surfaces": matches})
                raise ServerError("unknown_surface", f"no open surface is at URL {value!r}", {"surfaces": self._surface_choices()})
            state = resolve_listed(value)
            self._validate_state_platform(state, explicit_platform)
            return remember(state)

        if explicit_platform is not None:
            return choose_platform_surface(explicit_platform)

        active = [item for item in surfaces if item.get("active")]
        if len(active) == 1:
            return remember(resolve_listed(str(active[0]["id"])))

        if self._multi_platform():
            recent = self._recent_surface
            if recent and any(item.get("id") == recent for item in listed_surfaces):
                return resolve_listed(recent)
            preferred = self.default_platform if use_default_platform else None
            if preferred is not None:
                try:
                    return choose_platform_surface(preferred, attach_missing_desktop=False)
                except ServerError as exc:
                    if exc.code not in {"unknown_surface", "ambiguous_surface"}:
                        raise

        if len(surfaces) == 1:
            return remember(resolve_listed(str(surfaces[0]["id"])))

        fallback = desktop_fallback(surfaces, active)
        if fallback is not None:
            return fallback
        if active:
            raise ServerError("ambiguous_surface", "multiple active surfaces are open; pass surface or use a URL", {
                **self._ambiguous_surface_recovery(),
            })
        if surfaces:
            raise ServerError("ambiguous_surface", "the active surface is ambiguous; pass surface or use a URL", {
                **self._ambiguous_surface_recovery(),
            })
        if len(self.adapters) == 1:
            adapter = next(iter(self.adapters.values()))
            open_frontmost = getattr(adapter, "open_frontmost", None)
            if attach_frontmost and isinstance(adapter, DesktopAdapter) and callable(open_frontmost):
                return self._state(open_frontmost())
        raise ServerError("unknown_surface", "no surfaces are open; call open first")

    # ---- snapshot --------------------------------------------------------------------

    def snapshot(self, surface: str | None = None, text: str | None = None, root: str | None = None, budget: int | None = None, platform: str | None = None) -> dict[str, Any]:
        def impl():
            validated_platform = self._validate_platform(platform)
            root_surface = ""
            if root and REF_RE.fullmatch(str(root)):
                root_surface, _root_revision, _root_node = parse_ref(str(root))
                if validated_platform is not None:
                    root_state = self._state(root_surface)
                    self._validate_state_platform(root_state, validated_platform, ref=str(root))
            if root_surface and not self._multi_platform() and not self._desktop_only():
                try:
                    state = self._resolve_surface(surface or None, read_only=True, attach_frontmost=True, platform=validated_platform)
                except ServerError:
                    state = self._resolve_surface(surface or root_surface or None, read_only=True, attach_frontmost=True, platform=validated_platform)
            else:
                state = self._resolve_surface(surface or root_surface or None, read_only=True, attach_frontmost=True, platform=validated_platform)
            # An explicit macOS snapshot is the agent asking for the current tree: always walk it, since
            # asynchronous AX changes (pane loads, sheets, progress) never bump the dispatch counter.
            page = self._extract(state, allow_cache=state.adapter != "ax")
            return self._snapshot_from_page(state, page, text=text, root=root, budget=budget)

        probe = surface if isinstance(surface, str) and surface not in {"current", "active"} and not urlparse(surface).scheme else ""
        arguments = {"surface": surface, "text": text, "root": root, "budget": budget}
        if platform is not None:
            arguments["platform"] = platform
        return self._call_read(probe, impl, tool="snapshot", arguments=arguments)


    def _snapshot_from_page(self, state: SurfaceState, page: Any, *, text: str | None = None, root: str | None = None, budget: int | None = None) -> dict[str, Any]:
        """Render an already committed page; callers must establish its freshness."""
        adapter = self._adapter(state)
        # UIA windows pack many actionable controls into one screen. AX keeps its pre-r67 desktop
        # default; web keeps the shared default. Callers that supply a budget (including 500) win.
        effective_budget = budget
        if effective_budget is None:
            if state.adapter == "uia":
                effective_budget = DEFAULT_UIA_SNAPSHOT_BUDGET
            elif state.adapter == "ax":
                effective_budget = DEFAULT_AX_SNAPSHOT_BUDGET
            elif isinstance(adapter, DesktopAdapter):
                effective_budget = DEFAULT_DESKTOP_SNAPSHOT_BUDGET
            else:
                effective_budget = DEFAULT_SNAPSHOT_BUDGET
        data = snapshot_data(
            state, page, text=text, root=root, budget=effective_budget, view_service=self.views,
            capabilities=adapter.capabilities, redact=self.safety.redact,
            ranking_text=self.session_context.goal if isinstance(adapter, DesktopAdapter) else "",
        )
        if str(getattr(state, "adapter", "") or "") == "uia":
            # Location observability: titles show leaf names only, so the displayed folder/key
            # path is otherwise invisible — and file dialogs are one-step navigable once the
            # current folder is known. Shell-hosted surfaces carry it from the Shell.Application
            # enumeration; regedit/explorer address bars expose it as an edit control's value.
            try:
                surface_info = getattr(adapter, "_surfaces", {}).get(state.id) or {}
                folder = str(surface_info.get("path") or "")
                if folder:
                    data["current_folder"] = folder
            except Exception:
                pass
            if "current_folder" not in data and "location" not in data:
                try:
                    for element in page.elements:
                        if element.role not in {"edit", "combobox"} or not element.value:
                            continue
                        value = str(element.value)
                        if value.startswith(("Computer\\", "HKEY_")) or (len(value) > 3 and value[1] == ":" and "\\" in value):
                            data["location"] = value[:200]
                            break
                except Exception:
                    pass
            if "next_call" not in data:
                panel_call = windows_file_dialog_next_call(state, page, self.session_context.goal)
                if panel_call is not None:
                    data["next_call"] = panel_call
        if data.get("collections"):
            hint = page_linked_read_hint(page, safety_policy=self.safety_policy)
            if hint is not None:
                data["link_hint"] = hint
        if adapter.capabilities.get("open_window"):
            surfaces = self._sync_surfaces()
            if len(surfaces) > 1:
                windows = []
                seen = set()
                uia_snapshot = str(getattr(state, "adapter", "") or "") == "uia"
                shell_noise = {"Program Manager", "Windows Input Experience"}
                for info in surfaces:
                    sid = str(info.get("id") or "")
                    surface_adapter = self.adapters.get(str(info.get("adapter") or ""))
                    replacement_for = getattr(surface_adapter, "replacement_for", None)
                    canonical = str(replacement_for(sid) or sid) if replacement_for is not None else sid
                    if canonical in seen or not str(info.get("title") or "").strip():
                        continue
                    # Shell pseudo-windows are never an act target and appear in every enumeration.
                    if uia_snapshot and str(info.get("title") or "").strip() in shell_noise and canonical != str(getattr(state, "id", "")):
                        continue
                    seen.add(canonical)
                    windows.append({
                        "surface": canonical,
                        "title": str(info.get("title") or ""),
                        **({"active": True} if info.get("active") else {}),
                        **({"path": str(info["path"])} if info.get("path") else {}),
                    })
                if len(windows) > 1:
                    data["windows"] = sorted(windows[:12], key=lambda item: (not item.get("active"), str(item.get("title") or "").casefold()))
                    if len(windows) > 12:
                        data["windows_omitted"] = len(windows) - 12
        return self._envelope(state.id, state.revision, "snapshot", data)


    def _extract_opened_stable(self, state: SurfaceState) -> Any:
        """Wait briefly for post-open client-side navigation chrome to become observable and stable."""
        if getattr(self._adapter(state), "settled_after_open", False):
            def loading_collections(page: Any) -> bool:
                return any((collection.coverage or {}).get("state") == "loading" for collection in page.collections)

            latest = self._extract(state)
            adapter = self._adapter(state)
            if not latest.collections and hasattr(adapter, "has_visible_loading") and adapter.has_visible_loading(state.id):
                seed_deadline = time.monotonic() + 2.0
                while not latest.collections and time.monotonic() < seed_deadline:
                    time.sleep(0.05)
                    latest = self._extract(state)
            if not loading_collections(latest):
                return latest
            started = time.monotonic()
            empty_since: float | None = None
            populated_since: float | None = None
            populated_fingerprint = ""
            while time.monotonic() - started < 8.0:
                time.sleep(0.1)
                latest = self._extract(state)
                if loading_collections(latest):
                    empty_since = None
                    # A spinner that outlives its own, unchanging rows is decoration (dashboard widgets leave
                    # masks behind); only a collection still missing its rows is worth the full wait.
                    waiting = [item for item in latest.collections if (item.coverage or {}).get("state") == "loading"]
                    fingerprint = fingerprint_page(latest)
                    if not all(item.rows for item in waiting) or fingerprint != populated_fingerprint:
                        populated_since, populated_fingerprint = time.monotonic(), fingerprint
                    elif populated_since is not None and time.monotonic() - populated_since >= 1.0:
                        return latest
                    continue
                if any(collection.rows for collection in latest.collections):
                    return latest
                now = time.monotonic()
                empty_since = empty_since or now
                if now - empty_since >= 2.0:
                    return latest
            return latest
        pre_open_fingerprint = state.fingerprint
        # AX may finish loading a window or change the frontmost document without a
        # dispatched mutation. Comparing a cached page to itself cannot prove stability.
        sample_started = time.monotonic() if state.adapter == "ax" else None
        latest = self._extract(state, allow_cache=state.adapter != "ax")
        last_fingerprint = state.fingerprint
        if pre_open_fingerprint and last_fingerprint == pre_open_fingerprint:
            # Re-opening a surface this server already observed, and activation changed nothing: the
            # content is definitionally settled, so the re-read loop below would only spend 0.25s+ and
            # one more full extraction confirming it. Focus switches between already-running desktop
            # apps take this path; cold launches have no prior fingerprint and settle normally.
            return latest
        started = sample_started if sample_started is not None else time.monotonic()

        def stable() -> Any | None:
            nonlocal latest, last_fingerprint
            elapsed = time.monotonic() - started
            if elapsed < 0.25:
                return None
            latest = self._extract(state, allow_cache=state.adapter != "ax")
            fingerprint = state.fingerprint
            # The content floor is one element, not five: tiny utility windows (a bare sticky note
            # is close/zoom/collapse plus one text area) never reach five, so their opens always
            # burned the full cap even though the tree was stable from the start. Fingerprint
            # equality across two extractions is the real settling signal.
            ready = bool(len(latest.elements) >= 1 or latest.collections) and fingerprint == last_fingerprint and elapsed >= 0.25
            last_fingerprint = fingerprint
            return latest if ready else None

        return wait_until(stable, 3.0, interval=0.1) or latest

    def _extract_opened_quick(self, state: SurfaceState) -> Any:
        """Take one short stability sample for scripted explicit URL opens without a three-second receipt wait."""
        if getattr(self._adapter(state), "settled_after_open", False):
            return self._extract(state)
        sample_started = time.monotonic() if state.adapter == "ax" else None
        self._extract(state, allow_cache=state.adapter != "ax")
        elapsed = time.monotonic() - sample_started if sample_started is not None else 0.0
        time.sleep(max(0.0, 0.1 - elapsed))
        return self._extract(state, allow_cache=state.adapter != "ax")

    # ---- open ------------------------------------------------------------------------

    def _is_explicit_open_target(self, destination: Any) -> bool:
        if isinstance(destination, str):
            return bool(urlparse(destination).scheme) or destination in self.states
        if isinstance(destination, dict):
            keys = {key for key, value in destination.items() if key != "reload" and value not in (None, "")}
            return len(keys) == 1 and next(iter(keys), "") in {"url", "surface", "app", "document", "window"}
        return False

    def _open_target_platform(self, destination: Any) -> str | None:
        """Infer the platform named by an explicit open target; bare labels stay ambiguous."""
        self._sync_surfaces()
        if isinstance(destination, str):
            text = destination.strip()
            if not text:
                return None
            if text in self.states:
                return self._state_platform(self._state(text))
            if ("::" in text or text.startswith(("ax-", "uia-"))) and "://" not in text:
                return "desktop"
            if text.startswith("web-"):
                return "web"
            if urlparse(text).scheme or text.startswith("/"):
                return "web"
            return None
        if not isinstance(destination, dict):
            return None
        keys = [key for key, value in destination.items() if key != "reload" and value not in (None, "")]
        if len(keys) != 1:
            return None
        key = keys[0]
        if key == "url":
            return "web"
        if key in {"app", "document", "window", "menu"}:
            return "desktop"
        if key == "surface":
            surface_id = str(destination.get(key) or "")
            if surface_id in self.states:
                return self._state_platform(self._state(surface_id))
            if surface_id.startswith(("ax-", "uia-")):
                return "desktop"
            if surface_id.startswith("web-"):
                return "web"
        return None

    def _validate_open_platform(self, destination: Any, platform: str | None) -> str | None:
        validated = self._validate_platform(platform)
        if validated is None:
            return None
        inferred = self._open_target_platform(destination)
        if inferred is not None and inferred != validated:
            raise ServerError(
                "platform_mismatch",
                f"platform='{validated}' contradicts the {inferred} open target",
                {"surface_platform": inferred, "requested_platform": validated},
            )
        self._require_platform_available(validated)
        return validated

    def _resolve_root_relative_destination(self, destination: Any) -> Any:
        """Resolve the root-relative href form exposed in navigation candidates against the current web page."""
        if not isinstance(destination, str) or not destination.startswith("/"):
            return destination
        state = self._resolve_surface(None, platform="web" if self._multi_platform() else None)
        base = state.page.url if state.page is not None else ""
        if not base:
            base = next((str(item.get("url") or "") for item in self._sync_surfaces() if item.get("id") == state.id), "")
        return urljoin(base, destination) if base else destination

    def _reusable_explicit_open(self, state: SurfaceState, value: str) -> bool:
        """Whether this explicit URL denotes the clean page already visible in the same surface."""
        record = state.explicit_open or {}
        if state.interacted_since_open or not record:
            return False
        opened_at = float(record.get("at") or 0.0)
        if time.monotonic() - opened_at > 30.0:
            return False
        status_reader = getattr(self._adapter(state), "response_status", None)
        status = status_reader(state.id) if status_reader is not None else None
        if isinstance(status, int) and status >= 400:
            return False
        current_url = state.page.url if state.page is not None else ""
        if not current_url:
            current_url = next((str(item.get("url") or "") for item in self._sync_surfaces() if item.get("id") == state.id), "")
        if not current_url:
            return False
        if _same_url(current_url, value):
            return True
        requested = str(record.get("requested") or "")
        final = str(record.get("final") or "")
        return bool(requested and final and _same_url(current_url, final) and _same_url(requested, value))

    def _open_explicit_state(
        self,
        target: Any,
        disposition: str,
        stability: str = "standard",
        *,
        allow_reuse: bool = True,
        reload: bool = False,
        platform: str | None = None,
    ) -> tuple[SurfaceState, bool]:
        kind, value = self._target_parts(target)
        if kind == "url" and urlparse(value).scheme not in self.allowed_schemes:
            raise ServerError("navigation_refused", f"only these URL schemes are exposed by default: {sorted(self.allowed_schemes)}")
        capability = {"url": "open_url", "surface": "open_surface"}.get(kind, f"open_{kind}")
        if kind == "surface" and value in self.states:
            adapter = self.adapters[self.states[value].adapter]
        else:
            candidates = [adapter for adapter in self.adapters.values() if adapter.capabilities.get(capability)]
            if platform is not None:
                candidates = [adapter for adapter in candidates if self._adapter_platform(adapter) == platform]
            if not candidates:
                raise ServerError("unsupported", f"no {platform or 'available'} adapter can open {kind} targets")
            adapter = candidates[0]
        if kind == "url" and disposition == "current" and allow_reuse and not reload:
            active = [item for item in self._sync_surfaces() if item.get("active")]
            if len(active) == 1:
                state = self._state(str(active[0]["id"]))
                if self._reusable_explicit_open(state, value):
                    self._extract(state)
                    return state, True
        if hasattr(adapter, "open_target"):
            sid = adapter.open_target(kind, value, disposition)  # type: ignore[attr-defined]
        elif kind in {"url", "surface"}:
            sid = adapter.open(value, disposition)
        else:
            raise ServerError("unsupported", f"adapter {adapter.name} cannot open {kind} targets")
        self._sync_surfaces()
        state = self._state(sid)
        window_replaced = getattr(adapter, "take_window_replaced", None)
        if callable(window_replaced) and window_replaced(sid):
            # The surface id survived but its window did not (a windowless app was reopened): the
            # committed page describes a closed window, so the next read must walk the new one.
            state.mutations += 1
        if stability == "quick":
            self._extract_opened_quick(state)
        elif stability == "standard":
            self._extract_opened_stable(state)
        else:
            raise ServerError("invalid_argument", "stability must be standard or quick")
        if kind == "url":
            state.content_dirty = False
            state.interacted_since_open = False
            state.explicit_open = {
                "requested": value,
                "final": state.page.url if state.page is not None else "",
                "at": time.monotonic(),
            }
        return state, False

    @staticmethod
    def _surface_identity(state: SurfaceState, page: Any) -> dict[str, Any]:
        return {"id": state.id, "adapter": state.adapter, "kind": state.kind, "title": page.title, "url": page.url}

    def _collection_receipt(self, state: SurfaceState, page: Any, destination: Destination | None = None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        names = semantic_collection_names(page)
        if not page.collections:
            return None, None
        chosen = page.collections[0]
        default_choice = True
        if destination is not None:
            target = destination.canonical_final
            exact = [
                collection for collection in page.collections
                if canonical_label(names[collection.id]) == target or canonical_label(collection.label) == target
            ]
            if exact:
                chosen = exact[0]
                default_choice = False
            else:
                lexical = [
                    collection for collection in page.collections
                    if target and (target in canonical_label(names[collection.id]) or target in canonical_label(collection.label))
                ]
                unique_lexical = list({collection.id: collection for collection in lexical}.values())
                if len(unique_lexical) == 1:
                    chosen = unique_lexical[0]
                    default_choice = False
        if default_choice and chosen.kind == "key_value":
            data_rows = next((
                item for item in page.collections
                if item.kind in {"table", "grid", "cards", "list"} and item.rows and not navigation_collection(item)
            ), None)
            if data_rows is not None:
                chosen = data_rows
        summary = collection_snapshot(state, page, chosen, names[chosen.id])
        desktop = state.adapter in {"ax", "uia"} or state.kind.startswith("desktop")
        preview_count = 2 if desktop else (6 if (chosen.coverage or {}).get("complete") is True and len(chosen.rows) <= 6 else 2)
        first_rows = collection_row_previews(state, page, chosen, preview_count)
        if first_rows:
            summary["first_rows"] = first_rows
        if headers := receipt_headers(chosen):
            summary["headers"] = headers
        if key_values := key_value_receipts(page.collections, chosen.id):
            summary["key_values"] = key_values
        return summary, first_rows[0] if first_rows else summary.get("sample_row")

    @staticmethod
    def _merge_observed_view_state(
        active_filters: list[str], active_sort: list[str], observations: list[dict[str, Any]]
    ) -> None:
        for item in observations:
            if not item.get("satisfied"):
                continue
            if item.get("type") == "sort":
                label = f"{item.get('field')} {item.get('direction')}"
                if label not in active_sort:
                    active_sort.append(label)
            elif item.get("type") == "filter":
                operator = item.get("operator") or "eq"
                relation = "" if operator in {"eq", "=", "=="} else f" {operator}"
                label = f"{item.get('field')}{relation}: {item.get('value')}"
                if label not in active_filters:
                    active_filters.append(label)

    @staticmethod
    def _open_predicates(result: NavigationResult, destination: Destination) -> list[dict[str, Any]]:
        predicates: list[dict[str, Any]] = [{
            "type": "destination",
            "requested": " > ".join(destination.path),
            "observed": result.arrival.observed,
            "satisfied": result.arrival.arrived,
            "evidence": result.arrival.evidence,
        }]
        for item in result.view_observations:
            predicates.append({
                "type": item.get("type"),
                "requested": {key: item.get(key) for key in ("field", "direction", "operator", "value") if key in item},
                "observed": item.get("observed") or {"field": item.get("observed_field"), "direction_control": item.get("observed_direction_control")},
                "satisfied": bool(item.get("satisfied")),
                "error": item.get("error"),
            })
        return predicates

    @staticmethod
    def _open_next_call(status: str, state: SurfaceState, destination: Destination, collection: dict[str, Any] | None, view_request: Any = None) -> dict[str, Any] | None:
        if collection is not None:
            fields = []
            for spec in (collection.get("fields") or [])[:2]:
                fields.append(str(spec if isinstance(spec, str) else spec.get("label") or spec.get("id") or ""))
            arguments = {
                "collection": collection.get("name") or collection.get("handle"),
                **({"columns": [field for field in fields if field]} if any(fields) else {}),
            }
            coverage = collection.get("coverage") or {}
            visible_value = collection.get("visible")
            visible = visible_value if isinstance(visible_value, int) else coverage.get("seen", 0)
            if coverage.get("complete") is False or (isinstance(coverage.get("total"), int) and coverage.get("total") > visible):
                arguments["scope"] = "traverse"
            if view_request is not None and getattr(view_request, "sort", None) is not None:
                arguments["sort"] = [{"field": view_request.sort.field, "direction": view_request.sort.direction}]
                arguments["limit"] = 5
            if status == "arrived":
                rows = collection.get("first_rows") or []
                seen = coverage.get("seen", visible)
                total = coverage.get("total", seen)
                if (
                    view_request is None or getattr(view_request, "sort", None) is None
                ) and coverage.get("complete") is True and isinstance(seen, int) and total in {None, seen} and len(rows) >= seen:
                    return None
                return {"tool": "read_rows", "arguments": arguments}
            if status in {"partial", "pending"} and arguments.get("sort"):
                return {"tool": "read_rows", "arguments": arguments}
        if status == "ambiguous":
            if state.adapter == "uia":
                return {"tool": "find", "arguments": {"surface": state.id, "subgoal": destination.final}}
            return {
                "tool": "open",
                "arguments": {
                    "destination": {"path": [destination.final], "kind": destination.kind},
                    "note": "choose a candidate ref/parent before retrying",
                },
            }
        if status in {"partial", "pending"}:
            return {"tool": "snapshot", "arguments": {"surface": state.id}}
        if status == "unsupported" and state.adapter != "web" and len(destination.path) > 1:
            if classify_menu_path(destination.path) != "navigation":
                return {"tool": "act", "arguments": {"action": {"op": "menu", "path": list(destination.path)}}}
        return None

    @staticmethod
    def _normalized_open_view(view_request: Any) -> dict[str, Any]:
        return {
            **({"sort": {"field": view_request.sort.field, "direction": view_request.sort.direction}} if view_request.sort else {}),
            **({"filters": [{"field": f.field, "operator": f.operator, "value": f.value} for f in view_request.filters]} if view_request.filters else {}),
        }

    def _arrival_location(self, state: SurfaceState, page: Page, edges: list[NavigationEdge]) -> dict[str, Any]:
        current_ids = {item.id for item in page.elements if item.current}
        labels = dict.fromkeys([
            *infer_breadcrumb(page, edges),
            *(edge.label for edge in edges if edge.element_id in current_ids and edge.kind in {"tab", "tree", "menu", "link"}),
        ])
        breadcrumb = bounded_receipt_labels(labels, 6, 100)
        if breadcrumb:
            return {"breadcrumb": breadcrumb}
        heading = next((item.text for item in page.elements if item.text and (item.tag == "h1" or item.role == "heading")), "")
        if not heading:
            read_heading = getattr(self._adapter(state), "arrival_heading", None)
            if read_heading is not None:
                try:
                    heading = read_heading(state.id)
                except AdapterError:
                    pass
        label = receipt_label(heading, 80)
        return {"heading": label} if label else {}

    def _rank_hint(self, page: Page, intent: str) -> dict[str, Any] | None:
        """When the request ranks by an attribute the page's listing does not show, a linked read over it."""
        if not intent.strip():
            return None
        collection = primary_listing_collection(page)
        if collection is None:
            return None
        name = semantic_collection_names(page).get(collection.id) or collection.label or collection.id
        return rank_linked_hint(page, collection, name, intent, safety_policy=self.safety_policy)

    def _linked_detail_next_call(self, state: SurfaceState, page: Page) -> dict[str, Any] | None:
        detail_source = self._detail_navigation.repeated_detail_source(page)
        if detail_source is None:
            return None
        collection_name = detail_source["collection"]
        if unique_collection_source(state, collection_name, current_url=page.url) is None:
            return None
        self._detail_navigation.consume_scan_hint(page)
        return {
            "tool": "read_rows",
            "arguments": {"collection": collection_name, "scope": "traverse", "linked": "<text>"},
        }

    def _open_receipt(self, state: SurfaceState, result: NavigationResult, destination: Destination, view_request: Any) -> dict[str, Any]:
        page = result.page
        edges = navigation_edges(page, state)
        active_filters, active_sort = active_view_state(page)
        self._merge_observed_view_state(active_filters, active_sort, result.view_observations)
        self.views.remember_handles(state, page, "")
        collection, first_row = self._collection_receipt(state, page, destination)
        status = result.status
        response_status = getattr(self._adapter(state), "response_status", lambda _surface: None)(state.id)
        http_error = isinstance(response_status, int) and response_status >= 400
        if http_error:
            status = "http_error"
        elif status == "arrived" and collection is not None and not collection.get("ready", True):
            status = "pending"
        filter_results = [
            {
                "field": item.get("field"),
                "operator": item.get("operator"),
                "value": item.get("value"),
                "outcome": item.get("outcome") or ("applied" if item.get("satisfied") else "not_applied"),
                "satisfied": bool(item.get("satisfied")),
                "actions": list(item.get("actions") or []),
                **({"evidence": item.get("evidence")} if item.get("evidence") is not None else {}),
                **({"available_values": item.get("available_values")} if item.get("available_values") is not None else {}),
                **({"candidates": item.get("candidates")} if item.get("candidates") is not None else {}),
                **({"error": item.get("error")} if item.get("error") else {}),
            }
            for item in result.view_observations
            if item.get("type") == "filter"
        ]
        form_controls = receipt_form_controls(state, page)
        surface_info = next((item for item in self._sync_surfaces() if item.get("id") == state.id), {})
        adapter = self._adapter(state)
        list_desktop_apps = getattr(adapter, "desktop_apps", None)
        desktop_apps: list[dict[str, Any]] = []
        if isinstance(self._adapter(state), DesktopAdapter) and callable(list_desktop_apps):
            try:
                desktop_apps = list_desktop_apps()
            except AdapterError:
                desktop_apps = []
        data = {
            "status": status,
            "identity": self._surface_identity(state, page),
            "desktop_windows": surface_info.get("windows"),
            "desktop_apps": desktop_apps,
            "breadcrumb": [], **self._arrival_location(state, page, edges),
            "selected_tab": next((edge.label for edge in edges if edge.kind == "tab" and edge.selected is True), None),
            "normalized_destination": {"path": list(destination.path), "kind": destination.kind},
            "normalized_view": self._normalized_open_view(view_request),
            "requested_predicates": self._open_predicates(result, destination),
            "filter_results": filter_results,
            "path_taken": _compact_path_taken(result, destination),
            "side_effects": result.side_effects,
            "active_filters": active_filters,
            "active_sort": active_sort,
            "collection": collection,
            **({"summary": page.detail_summary} if getattr(page, "detail_summary", "") else {}),
            "first_relevant_row": first_row,
            "next_call": self._open_next_call(status, state, destination, collection, view_request),
            **({"form": form_controls} if form_controls else {}),
        }
        hint = page_linked_read_hint(page, safety_policy=self.safety_policy)
        if hint is not None:
            data["link_hint"] = hint
        self._detail_navigation.observe(page)
        linked_next = self._linked_detail_next_call(state, page)
        if linked_next is not None:
            data["next_call"] = linked_next
        if http_error:
            data["http_status"] = response_status
            data["error"] = f"HTTP {response_status}"
            for predicate in data["requested_predicates"]:
                if predicate.get("type") == "destination":
                    predicate["satisfied"] = False
                    predicate["error"] = f"HTTP {response_status}"
        _add_open_recovery(data, result, view_request, destination, status, uia=state.adapter == "uia")
        data["post_state"] = compact_post_state(
            state, page, include_row_previews=True,
            max_controls=20 if isinstance(self._adapter(state), DesktopAdapter) else 4,
        )
        return data

    @staticmethod
    def _detail_value(detail: str, default: str = "full") -> tuple[str, dict[str, Any] | None]:
        value = str(detail or default).casefold()
        if value in {"compact", "full"}:
            return value, None
        return "compact", {
            "field": "detail",
            "given": detail,
            "interpreted_as": "compact",
            "reason": "unrecognized detail value",
        }

    @staticmethod
    def _add_interpretation(data: dict[str, Any], note: dict[str, Any] | None) -> None:
        if note is not None:
            data["interpreted_as"] = [note, *data.get("interpreted_as", [])]

    def _open_envelope(self, state: Any, data: dict[str, Any], receipt_detail: str) -> dict[str, Any]:
        next_call = data.get("next_call")
        if receipt_detail == "compact":
            full_data = data
            data = compact_open_receipt(full_data)
            if getattr(state, "page", None) is not None and isinstance(self._adapter(state), DesktopAdapter):
                data = enrich_desktop_open_receipt(data, full_data, state, state.page)
        return self._envelope(state.id, state.revision, "open", data, next_call)

    def _adapter_for_name(self, name: str) -> Any:
        return self.adapters[name]

    @staticmethod
    def _desktop_application_name(destination: Any) -> str:
        """The application named by a bare native target, an ax:// app URL, or a .app path."""
        if not isinstance(destination, str):
            return ""
        text = destination.strip()
        if not text or "::" in text:
            return ""
        parsed_url = urlparse(text)
        if parsed_url.scheme:
            if parsed_url.scheme != "ax":
                return ""
            text = parsed_url.netloc or parsed_url.path.strip("/")
        elif text.endswith(".app"):
            text = text.rsplit("/", 1)[-1][:-4]
        if not text or text.startswith(("/", "~")) or "/" in text or "\\" in text:
            return ""
        return text

    def _exact_known_desktop_app(self, text: str, surfaces: list[dict[str, Any]]) -> str:
        """The exact app a bare label names while a desktop window is active, or "" to keep it in-window.

        Only adapters that can name running and installed apps answer (``known_app_name``). The label must
        equal an app name exactly (case and spacing aside) and must not be the text of any element in the
        active window: a same-named place there still wins, as before."""
        if text != text.strip() or not text or text != self._desktop_application_name(text):
            return ""
        active = next((info for info in surfaces if info.get("active")), None)
        if active is None:
            return ""
        adapter = self.adapters.get(str(active.get("adapter") or ""))
        lookup = getattr(adapter, "known_app_name", None)
        if not isinstance(adapter, DesktopAdapter) or lookup is None:
            return ""
        try:
            exact = str(lookup(text) or "")
        except (AdapterError, OSError, RuntimeError):
            return ""
        if not exact:
            return ""
        state = self.states.get(str(active.get("id") or ""))
        if state is not None:
            try:
                page = state.page or self._extract(state)
            except (AdapterError, ServerError, OSError, RuntimeError):
                page = None
            wanted = " ".join(text.casefold().split())
            if page is not None and any(" ".join(str(element.text or "").casefold().split()) == wanted for element in page.elements):
                return ""
        return exact

    def _desktop_app_fallback_target(self, destination: Any, *, prefer_desktop: bool = False) -> Any:
        """Resolve bare desktop app/window names without confusing them for in-window navigation.

        An already open exact window title is a stronger interpretation than a same-named link inside the
        foreground window. When no window exists, a bare name remains the documented native app fallback;
        ax:// app URLs and .app paths name the application directly.
        """
        if not isinstance(destination, str) or not destination.strip():
            return destination
        text = destination.strip()
        if "::" in text and not text.startswith(("/", "~")) and "://" not in text:
            if any(adapter.capabilities.get("open_window") for adapter in self.adapters.values()):
                return {"window": text}
            return destination
        scheme = urlparse(text).scheme
        if scheme and scheme != "ax":
            return destination
        surfaces = self._sync_surfaces()
        if text.startswith(("/", "~")) and not text.endswith(".app"):
            return destination
        desktop_surfaces = [info for info in surfaces if str(info.get("adapter") or "") in self.adapters and self._adapter_for_name(str(info.get("adapter") or "")).capabilities.get("open_app")]
        wanted = " ".join(text.casefold().split())
        matches = []
        seen = set()
        for info in desktop_surfaces:
            title = " ".join(str(info.get("title") or "").casefold().split())
            if title != wanted:
                continue
            sid = str(info.get("id") or "")
            adapter = self._adapter_for_name(str(info.get("adapter") or ""))
            replacement_for = getattr(adapter, "replacement_for", None)
            canonical = str(replacement_for(sid) or sid) if replacement_for is not None else sid
            if canonical not in seen:
                seen.add(canonical)
                matches.append((canonical, bool(info.get("active"))))
        if len(matches) == 1:
            sid = matches[0][0]
            # An app-level AX surface often has the app's own name as its title even
            # after its last window closes. Focus alone cannot reopen that window.
            # Preserve window-specific targets and never choose between processes.
            named_apps = [
                info for info in desktop_surfaces
                if info.get("adapter") == "ax" and not info.get("window_title")
                and " ".join(str(info.get("app") or "").casefold().split()) == wanted
            ]
            if len(named_apps) == 1 and named_apps[0]["id"] == sid and not named_apps[0].get("pid"):
                return {"app": named_apps[0]["app"]}
            return {"surface": sid}
        if len(matches) > 1:
            active = [sid for sid, is_active in matches if is_active]
            return {"surface": active[0] if len(active) == 1 else sorted(sid for sid, _active in matches)[0]}
        known_app = self._exact_known_desktop_app(text, surfaces)
        if known_app:
            return {"app": known_app}
        desktop_surface_open = any(
            isinstance(self.adapters.get(str(item.get("adapter") or "")), DesktopAdapter)
            for item in surfaces
        )
        if surfaces and not (prefer_desktop and not desktop_surface_open):
            return destination
        if not any(adapter.capabilities.get("open_app") for adapter in self.adapters.values()):
            return destination
        if any(adapter.capabilities.get("open_url") for adapter in self.adapters.values()) and not prefer_desktop:
            return destination
        app_name = self._desktop_application_name(text)
        if app_name:
            return {"app": app_name}
        return destination

    def open(self, destination: Any, view: dict[str, Any] | None = None, disposition: str = "current", stability: str = "standard", detail: str = "full", platform: str | None = None) -> dict[str, Any]:
        def impl():
            validated_platform = self._validate_open_platform(destination, platform)
            inferred_platform = self._open_target_platform(destination)
            prefer_desktop = validated_platform == "desktop" or (
                validated_platform is None
                and inferred_platform is None
                and (self._desktop_only() or (self._multi_platform() and self.default_platform == "desktop"))
            )
            if prefer_desktop or inferred_platform == "desktop":
                self._require_platform_available("desktop")
            if view and (validated_platform == "desktop" or inferred_platform == "desktop" or prefer_desktop):
                raise ServerError("invalid_argument", "open view sort/filter state is web-only; omit it for desktop targets")
            receipt_detail, detail_note = self._detail_value(detail)
            view_request = parse_view(view)
            open_target = self._desktop_app_fallback_target(
                self._resolve_root_relative_destination(destination),
                prefer_desktop=prefer_desktop,
            )
            menu_path = None
            if not prefer_desktop and not self._is_explicit_open_target(open_target):
                observed = self._observed_menu_target(open_target)
                if observed is not None:
                    open_target, menu_path = observed
            if self._is_explicit_open_target(open_target):
                target = open_target
                reload = _reload_requested(open_target)
                target = _target_without_reload(open_target)
                if isinstance(target, dict) and len(target) == 1:
                    key, value = next(iter(target.items()))
                    target = {key: value}
                state, reused = self._open_explicit_state(
                    target,
                    disposition,
                    stability,
                    allow_reuse=not (view_request.sort or view_request.filters),
                    reload=reload,
                    platform=validated_platform or inferred_platform,
                )
                page = state.page or self._extract(state)
                explicit_destination = parse_destination(target.get("url") if isinstance(target, dict) and "url" in target else str(target))
                result = NavigationResult(
                    "arrived",
                    page,
                    arrival=Arrival(
                        True, True, "observed menu link opened" if menu_path else "explicit target opened",
                        {"title": page.title, "url": page.url},
                    ),
                    matched_path=menu_path,
                )
                if view_request.sort or view_request.filters:
                    navigator = DestinationNavigator(
                        extract=lambda s: self._extract(s), adapter_for=self._adapter,
                        safety_policy=self.safety_policy, allowed_schemes=self.allowed_schemes,
                        ranker=self.edge_ranker,
                    )
                    result = navigator.apply_view(state, result, view_request, time.monotonic() + 8, explicit_destination)
                data = self._open_receipt(state, result, explicit_destination, view_request)
                if reused:
                    data["reused"] = True
                    reload_target = dict(target) if isinstance(target, dict) else {"url": str(target)}
                    reload_target["reload"] = True
                    data["reload_with"] = reload_target
                data["requested_target"] = destination
                self._add_interpretation(data, detail_note)
                return self._open_envelope(state, data, receipt_detail)

            parsed = parse_destination(open_target)
            state = self._resolve_surface(None, platform=validated_platform)
            if not self._adapter(state).capabilities.get("extract"):
                raise ServerError("unsupported", f"adapter {state.adapter} cannot extract surfaces for destination search")
            navigator = DestinationNavigator(
                extract=lambda s: self._extract(s),
                adapter_for=self._adapter,
                safety_policy=self.safety_policy,
                allowed_schemes=self.allowed_schemes,
                ranker=self.edge_ranker,
            )
            result = navigator.navigate(state, parsed, view_request)
            fallback_note = None
            fallback_app = self._desktop_application_name(destination)
            web_open_available = any(adapter.capabilities.get("open_url") for adapter in self.adapters.values())
            allow_desktop_fallback = prefer_desktop or not web_open_available
            if result.status != "arrived" and fallback_app and len(parsed.path) == 1 and allow_desktop_fallback:
                try:
                    app_state, _reused_app = self._open_explicit_state(
                        {"app": fallback_app},
                        disposition,
                        stability,
                        allow_reuse=not (view_request.sort or view_request.filters),
                        platform="desktop",
                    )
                except (AdapterError, ServerError, RuntimeError, OSError) as exc:
                    result.failures.append(f"desktop application fallback failed: {exc}")
                else:
                    state = app_state
                    page = state.page or self._extract(state)
                    result = NavigationResult(
                        "arrived",
                        page,
                        arrival=Arrival(
                            True, True, "desktop application opened",
                            {"title": page.title, "url": page.url},
                        ),
                    )
                    fallback_note = {
                        "field": "destination",
                        "given": destination,
                        "interpreted_as": {"app": fallback_app},
                        "reason": "the label was not a destination in the current surface",
                    }
            data = self._open_receipt(state, result, parsed, view_request)
            self._add_interpretation(data, fallback_note)
            self._add_interpretation(data, detail_note)
            return self._open_envelope(state, data, receipt_detail)

        arguments = {"destination": destination, "view": view, "disposition": disposition, "detail": detail}
        if platform is not None:
            arguments["platform"] = platform
        return self._call("", impl, tool="open", arguments=arguments)

    def _observed_menu_target(self, destination: Any) -> tuple[str, tuple[str, ...]] | None:
        """The real link behind a uniquely matched, currently hidden web menu path.

        Walking a collapsed menu label by label can enter a same-named sibling branch (two menus that both
        contain "Sales"). The full path already identifies one link present in the page, so open that link.
        """
        parsed = parse_destination(destination)
        if len(parsed.path) < 2:
            return None
        state = self._resolve_surface(None, platform="web" if self._multi_platform() else None)
        if state.adapter != "web":
            return None
        page = self._extract(state)
        match, _candidates = choose_path_match(parsed.path, discover_paths(observable_navigation_edges(page, state)))
        if match is None or not match.edge.hidden or match.matched_by == "fuzzy":
            return None
        href = match.edge.href
        if not href or "#" in href or len(href) >= MAX_OBSERVED_HREF_CHARS:  # extraction truncates at this length
            return None
        target, current = urlparse(urljoin(page.url, href)), urlparse(page.url)
        if target.scheme not in {"http", "https"} or (target.scheme, target.netloc) != (current.scheme, current.netloc):
            return None
        navigator = DestinationNavigator(
            extract=lambda s: self._extract(s), adapter_for=self._adapter,
            safety_policy=self.safety_policy, allowed_schemes=self.allowed_schemes, ranker=self.edge_ranker,
        )
        if not navigator._eligible_edge(state, match.edge):
            return None
        return target.geturl(), match.path

    # ---- grep-like text find -------------------------------------------------------------

    def find_text(self, text: str, surface: str | None = None, k: int = 8, subgoal: str | None = None, platform: str | None = None) -> dict[str, Any]:
        def impl():
            if isinstance(k, bool) or not isinstance(k, int) or k < 1:
                raise ServerError("invalid_argument", "k must be an integer between 1 and 20")
            # A larger k is a request for "more", not a malformed call: serve the maximum.
            limit = min(k, 20)
            if not str(text or "").strip():
                raise ServerError("invalid_argument", "text must be a non-empty search string")
            state = self._resolve_surface(surface, read_only=True, platform=platform)
            page = self._extract(state)
            self.views.remember_handles(state, page, text)
            data = find_text_data(state, page, text, limit)
            if state.adapter == "ax" and data.get("matches"):
                _qualify_ax_find_calls(state, page, data)
            if isinstance(self._adapter(state), DesktopAdapter):
                panel_batch = file_panel_next_call(page, self.session_context.goal)
                if panel_batch is not None and (data.get("next_call") or {}).get("tool") == "read_rows":
                    data["next_call"] = panel_batch
            if data["status"] != "ok" or (state.adapter == "web" and not _any_full_match(data.get("matches") or [], str(text))):
                # Controls and rows are not the whole page: never call text absent while a person can read it.
                # On web, a page passage that holds the whole query also beats matches that share only some words.
                passages = text_matches(self._adapter(state).body_text(state.id), str(text).strip())
                if passages:
                    first = next((item for item in data.get("matches") or [] if item.get("type") != "text"), None)
                    if data["status"] == "ok" and first is not None and first.get("hidden") and data.get("next_call") == first.get("call"):
                        data.pop("next_call", None)  # the text is on this page; a partly matching hidden menu is not the next step
                    data["status"] = "ok"
                    data["matches"] = [*passages, *data["matches"]][:limit]
            intent = str(subgoal or text)
            bindings = []
            for collection in page.collections:
                binding = self._binding_for_collection(collection, collection.rows, collection.coverage, intent)
                if binding is not None and not binding.get("abstain"):
                    bindings.append({"collection": collection.id, "label": collection.label, **binding})
            if bindings:
                data["binding"] = {"subgoal": intent, "collections": bindings}
            hint = page_linked_read_hint(page, safety_policy=self.safety_policy)
            if hint is not None and any(item.get("type") == "row" for item in data.get("matches") or []):
                data["link_hint"] = hint
            rank_hint = self._rank_hint(page, " ".join(part for part in (self.session_context.goal, subgoal) if part))
            if rank_hint is not None:
                data["rank_hint"] = rank_hint
            if state.adapter == "uia":
                data = compact_uia_data(data)
            return self._envelope(state.id, state.revision, "find", data)

        probe = surface if isinstance(surface, str) and surface not in {"current", "active"} else ""
        arguments = {"text": text, "surface": surface, "k": k, "subgoal": subgoal}
        if platform is not None:
            arguments["platform"] = platform
        return self._call_read(probe, impl, tool="find", arguments=arguments)

    # ---- inferred-ref act --------------------------------------------------------------

    def _effective_action(self, action: dict[str, Any], platform: str | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if not isinstance(action, dict):
            raise ServerError("invalid_argument", "action must be one discriminated-union object")
        if not action_needs_row_resolution(action):
            return action, []
        state = self._resolve_surface(action.get("surface"), platform=platform)
        page = self._extract(state)
        try:
            rewritten, notes = resolve_row_scoped_action(action, page, state)
        except ServerError as resolution_error:
            if not self._retry_row_resolution_offscreen(state, resolution_error):
                raise
            page = state.page if state.page is not None else self._extract(state)
            rewritten, notes = resolve_row_scoped_action(action, page, state)
        return rewritten, notes

    def _action_target(self, action: dict[str, Any], platform: str | None = None) -> tuple[dict[str, Any], str, int]:
        validated_platform = self._validate_platform(platform)
        if validated_platform is not None:
            self._validate_action_refs_platform(action, validated_platform)
            self._require_platform_available(validated_platform)
        clean = {key: value for key, value in action.items() if key not in {"surface", "revision"}}
        ref = action.get("ref")
        if ref:
            ref_text = str(ref)
            if SHORT_UIA_REF_RE.fullmatch(ref_text):
                surface_id = self._uia_ref_registry.surface_for_ref(ref_text)
                explicit = action.get("surface")
                if explicit not in (None, "current", "active", surface_id):
                    raise ServerError("wrong_surface", "action.surface does not match the surface alias embedded in ref")
                state = self._state(surface_id)
                revision = action.get("revision", state.revision)
                if isinstance(revision, bool) or not isinstance(revision, int):
                    raise ServerError("invalid_argument", "action.revision must be an integer when supplied")
                clean["ref"] = ref_text
                return clean, surface_id, revision
            if COMPACT_REF_RE.fullmatch(ref_text) and not REF_RE.fullmatch(ref_text):
                # Compressed refs carry no surface: expand against the explicit target when given,
                # otherwise the surface the action would resolve to anyway.
                explicit = action.get("surface")
                if explicit not in (None, "current", "active"):
                    ref_text = expand_ref(ref_text, str(explicit))
                else:
                    ref_text = expand_ref(ref_text, self._resolve_surface(explicit).id)
            surface_id, revision, _node = parse_ref(ref_text)
            if action.get("surface") not in (None, surface_id):
                raise ServerError("wrong_surface", "action.surface does not match the surface embedded in ref")
            if action.get("revision") not in (None, revision):
                raise ServerError("stale_revision", "action.revision does not match the revision embedded in ref")
            clean["ref"] = ref_text
            return clean, surface_id, revision

        # Batch fill fields carry the refs even though the operation itself has no top-level ref.
        field_ref = next(
            (str(item["ref"]) for item in (action.get("fields") or []) if isinstance(item, dict) and item.get("ref")),
            "",
        ) if isinstance(action.get("fields"), list) else ""
        if field_ref:
            field_surface, field_revision, _field_node = parse_ref(field_ref)
            if action.get("surface") not in (None, field_surface):
                raise ServerError("wrong_surface", "action.surface does not match the surface embedded in a fill field ref")
            state = self._state(field_surface)
            self._validate_state_platform(state, validated_platform, ref=field_ref)
            revision = action.get("revision") if action.get("revision") is not None else field_revision
            if isinstance(revision, bool) or not isinstance(revision, int):
                raise ServerError("invalid_argument", "revision must be the integer revision returned by observe/find")
            return clean, state.id, revision

        op = action.get("op") or action.get("type") or next((key for key in clean if key in REF_ACTION_KEYS | {"menu", "focus", "key", "back", "scroll", "click_at"}), "")
        if op in REF_ACTION_KEYS:
            ref_error = ServerError("invalid_argument", f"act operation {op!r} requires a ref from the latest snapshot")
            if op != "type":
                raise self._ref_less_web_error(ref_error, validated_platform)
            try:
                state = self._resolve_surface(action.get("surface"), platform=validated_platform)
            except ServerError:
                raise ref_error
            if not isinstance(self._adapter(state), DesktopAdapter):
                raise ref_error
        else:
            # read_text observes rather than mutates; like snapshot/find it may resolve the z-topmost
            # desktop window. Everything else stays strict — a mistargeted mutation corrupts state.
            state = self._resolve_surface(action.get("surface"), read_only=op == "read_text", platform=validated_platform)
        # Focus-follows routing strands keystrokes on the desktop shell whenever the target window lost
        # foreground — CTRL+S landing on "Program Manager" saves nothing, and the agent then burns turns
        # re-saving blind. When focus sits on a shell pseudo-window (or nothing resolves at all) and the
        # session has a sticky target — the surface of the most recent ref-carrying action — route there
        # instead: keying at the desktop is never the intent behind an application keystroke.
        if action.get("surface") in (None, "current", "active") and op in {"key", "type", "scroll", "focus"}:
            sticky = getattr(self, "_last_ref_surface", None)
            titles = {str(item.get("id")): str(item.get("title") or "") for item in self._sync_surfaces()}
            shell_titles = {"Program Manager", "Windows Input Experience", ""}
            resolved_title = titles.get(state.id, "")
            if (
                sticky
                and sticky in titles
                and sticky != state.id
                and resolved_title in shell_titles
                and isinstance(self._adapter(state), DesktopAdapter)
                and isinstance(self._adapter(self._state(sticky)), DesktopAdapter)
            ):
                state = self._state(sticky)
        if op == "click_at" and action.get("revision") is not None:
            # Coordinate tokens are revisioned: never silently substitute the latest revision for an
            # explicit (possibly stale) screenshot revision the caller supplied.
            revision = action["revision"]
            if isinstance(revision, bool) or not isinstance(revision, int):
                raise ServerError("invalid_argument", "revision must be the integer revision returned with the screenshot")
            return clean, state.id, revision
        return clean, state.id, state.revision

    def _finish_act_receipt(self, out: dict[str, Any], clean: dict[str, Any], notes: list[dict[str, Any]], detail: str) -> dict[str, Any]:
        if "error" in out:
            state = self.states.get(str(out.get("surface") or ""))
            detail_value, _detail_note = self._detail_value(detail)
            desktop_error = state is not None and isinstance(self._adapter(state), DesktopAdapter)
            if state is None and self.adapters:
                desktop_error = all(isinstance(adapter, DesktopAdapter) for adapter in self.adapters.values())
            if detail_value == "compact" and desktop_error and isinstance(out.get("error"), dict):
                out["error"] = compact_desktop_error(out["error"], uia=state is not None and state.adapter == "uia")
            return out
        normalized = dict(clean)
        normalized.pop("_include_uia_diagnostics", None)
        target = out["data"].get("target") if isinstance(out["data"].get("target"), dict) else {}
        if target.get("re_resolved") and target.get("ref"):
            normalized["ref"] = target["ref"]
        receipt_state = self.states.get(str(out.get("surface") or ""))
        if isinstance(normalized.get("ref"), str) and receipt_state is not None and receipt_state.adapter in {"ax", "uia"}:
            # Desktop receipts echo the same compressed refs the rest of the desktop presentation emits —
            # canonical form is an internal resolution detail and repeating the surface prefix is pure mass.
            normalized["ref"] = compress_ref(normalized["ref"])
        out["data"]["normalized_action"] = self.safety.redact(normalized)
        detail_value, detail_note = self._detail_value(detail)
        notes = [detail_note, *notes] if detail_note is not None else notes
        if notes:
            out["data"]["interpreted_as"] = [*notes, *out["data"].get("interpreted_as", [])]
        if detail_value == "compact":
            full_data = out["data"]
            surface_state = self.states.get(str(out.get("surface") or ""))
            desktop = surface_state is not None and surface_state.adapter == "uia"
            compact = compact_act_receipt(
                full_data,
                desktop=desktop,
                uia=surface_state is not None and surface_state.adapter == "uia",
            )
            if surface_state is not None and surface_state.adapter == "uia" and full_data.get("readback"):
                # UIA agents use the actual control value to avoid verification screenshots. The
                # generic compact receipt intentionally omits desktop-only fields for web/macOS.
                compact["readback"] = full_data["readback"]
            state = surface_state
            # Enrichment is the ax receipt contract measured on macOS. On uia the r24 bench rounds
            # measured the slimmer branch shape: agents given the enriched variant lost the plain
            # confirmations they trusted and fell back to per-act verification screenshots.
            if state is not None and state.page is not None and state.adapter == "ax" and isinstance(self._adapter(state), DesktopAdapter):
                compact = enrich_desktop_act_receipt(compact, full_data, state, state.page, self.session_context.goal)
            out["data"] = compact
        state = self.states.get(str(out.get("surface") or ""))
        if state is not None and state.adapter == "uia" and isinstance(out.get("data"), dict):
            out["data"] = compact_uia_act_receipt(out["data"], state.id)
        if state is not None and state.page is not None and out.get("next") is None:
            linked_next = self._linked_detail_next_call(state, state.page)
            if linked_next is not None:
                out["next"] = linked_next
        if state is not None and state.adapter == "uia":
            out = normalize_uia_refs(out, state)
        return out

    def _page_with_late_collections(self, state: SurfaceState, page: Any) -> Any | None:
        """A web page re-read until a new collection appears, bounded by LATE_COLLECTION_WAIT_SECONDS, or None.

        A click that loads rows asynchronously (a reviews tab) returns before they render; a read_rows that
        follows at once found no collection and answered with an empty inventory."""
        if isinstance(self._adapter(state), DesktopAdapter):
            return None
        before = {item.id for item in getattr(page, "collections", None) or []}
        deadline = time.monotonic() + LATE_COLLECTION_WAIT_SECONDS
        while time.monotonic() < deadline:
            time.sleep(0.25)
            try:
                fresh = self._extract(state)
            except Exception:
                return None
            if {item.id for item in fresh.collections or []} - before:
                return fresh
        return None

    def _ref_less_web_error(self, error: ServerError, platform: str | None) -> ServerError:
        """A ref-less click/hover before any web page was read: attach that page's snapshot, once.

        Agents that open with a ref-less act always snapshot next; the refs they need ride on the error."""
        if getattr(self, "_ref_less_snapshot_given", False):
            return error
        try:
            state = self._resolve_surface(None, read_only=True, platform=platform, remember_selection=False)
        except ServerError:
            return error
        if isinstance(self._adapter(state), DesktopAdapter) or state.page is not None:
            return error
        self._ref_less_snapshot_given = True
        try:
            snap = self.snapshot(surface=state.id)
        except Exception:
            return error
        if not isinstance(snap, dict) or "error" in snap or not isinstance(snap.get("data"), dict):
            return error
        return ServerError(
            error.code,
            error.detail + "; the page's current snapshot is attached: retry with one of its refs",
            {"snapshot": snap["data"], "surface": snap.get("surface"), "revision": snap.get("revision")},
        )

    def _sibling_tool_action(self, action: dict[str, Any]) -> dict[str, Any] | None:
        op = str(action.get("op") or "").casefold()
        if op not in {"snapshot", "find", "open", "read_rows", "run", "done", "screenshot", "ocr", "surfaces", "context", "wait_for"}:
            return None
        if op == "snapshot":
            kwargs = {key: action[key] for key in ("surface", "text", "root", "budget") if key in action}
            out = self.snapshot(**kwargs)
        elif op == "find":
            text = action.get("text") or action.get("query") or action.get("subgoal")
            if not str(text or "").strip():
                raise ServerError("invalid_argument", "op 'find' names the find tool; call find(text=...) directly")
            kwargs = {key: action[key] for key in ("surface", "k", "subgoal") if key in action}
            out = self.find_text(str(text), **kwargs)
        else:
            return {
                "surface": "",
                "revision": 0,
                "error": {
                    "code": "invalid_argument",
                    "detail": f"op {op!r} names the {op} tool; call {op} directly",
                },
            }
        note = {
            "field": "op",
            "given": action.get("op"),
            "interpreted_as": op,
            "reason": f"op names the sibling {op} tool",
        }
        if isinstance(out.get("data"), dict):
            self._add_interpretation(out["data"], note)
        return out

    def act(self, action: dict[str, Any] | list[dict[str, Any]], detail: str = "full", platform: str | None = None) -> dict[str, Any]:
        from grounder_tool.server.core import expand_wait_step

        # Resolve observation aliases before a verb can be interpreted as a
        # control label. Both single and batched reads must bypass click inference.
        def prepare_step(item):
            item = expand_wait_step(item)
            if isinstance(item, dict):
                op = str(item.get("op") or item.get("type") or "").strip().casefold()
                if op in _OBSERVATIONS and item.get("op") != op:
                    return {**item, "op": op}
            return item

        action = [prepare_step(item) for item in action] if isinstance(action, list) else prepare_step(action)

        def impl():
            validated_platform = self._validate_platform(platform)
            if isinstance(action, list):
                return self._act_batch(action, detail=detail, platform=validated_platform)
            if isinstance(action, dict):
                op = str(action.get("op") or "")
                if op in _OBSERVATIONS:
                    try:
                        target = self._resolve_surface(
                            self._batch_surface_hint(action), read_only=True, attach_frontmost=True,
                            platform=validated_platform, remember_selection=False,
                        )
                    except ServerError:
                        if self.desktop_expected or op == "wait":
                            raise
                        target = None
                    if target is not None and target.adapter in {"ax", "uia"}:
                        if target.adapter == "ax" and op in {"snapshot", "find"}:
                            # Keep standalone options and the sibling tool receipt, even
                            # when a mixed session defaults to a different platform.
                            return self._sibling_tool_action({**action, "surface": target.id})
                        return self._act_batch([action], detail=detail, platform=validated_platform)
                    if op == "wait":
                        raise ServerError("invalid_argument", "use a wait step in an actions list on the web")
                if str(action.get("op") or "").casefold() == "expand" and not action.get("ref"):
                    label = str(action.get("name") or action.get("label") or action.get("text") or "").strip()
                    if label:
                        target = self._resolve_surface(action.get("surface"), read_only=True, remember_selection=False)
                        raise ServerError(
                            "invalid_argument", "expand requires a current element ref",
                            {"next_call": {
                                "tool": "find",
                                "arguments": {"surface": target.id, "subgoal": label},
                            }},
                        )
                sibling = self._sibling_tool_action(action)
                if sibling is not None:
                    return sibling
            if isinstance(action, dict) and "exact_label" in action:
                effective_action, action_notes = action, []
                clean, surface_id, revision = self._route_label_click(action, validated_platform)
            else:
                effective_action, action_notes = self._effective_action(action, platform=validated_platform)
                clean, surface_id, revision = self._action_target(effective_action, platform=validated_platform)
            state = self.states.get(surface_id)
            if detail == "full" and state is not None and state.adapter == "uia":
                clean["_include_uia_diagnostics"] = True
            windows_before = self.current_window_ids()
            out = self._act_target(surface_id, revision, clean)
            finished = self._finish_act_receipt(out, clean, action_notes, detail)
            # Unpinned mutations can silently land on whatever window holds activation — a stray
            # system dialog is the classic capture — and the receipt title alone does not surface
            # the mistake. When the target window differs from the session's previous act target
            # and nothing in the action pinned it there, say so explicitly: the agent can either
            # confirm the switch or re-target with an explicit surface.
            try:
                prev_surface = getattr(self, "_last_act_surface", None)
                self._last_act_surface = surface_id
                if (
                    prev_surface
                    and prev_surface != surface_id
                    and not clean.get("ref")
                    and not (effective_action.get("surface") if isinstance(effective_action, dict) else None)
                    and surface_id != getattr(self, "_last_resolved_surface_id", None)
                    and isinstance(finished.get("data"), dict)
                    and "error" not in finished.get("data", {})
                ):
                    titles = {str(item.get("id")): str(item.get("title") or "") for item in self._sync_surfaces()}
                    current_title = titles.get(surface_id, "")
                    previous_title = titles.get(prev_surface, prev_surface)
                    finished["data"]["surface_switch"] = {
                        "warning": f"input landed on {current_title or surface_id!r}, not {previous_title!r} where your previous actions went. If that was not intended, pass the target window's surface explicitly.",
                        "surface": surface_id,
                        "previous_surface": prev_surface,
                    }
            except Exception:
                pass
            opened = self.windows_opened_since(windows_before)
            if opened and isinstance(finished.get("data"), dict) and "windows_opened" not in finished["data"]:
                finished["data"]["windows_opened"] = opened
            return finished

        arguments = {"action": action, "detail": detail}
        if platform is not None:
            arguments["platform"] = platform
        call = self._call_read if self._is_text_read(action) else self._call
        return call("", impl, tool="act", arguments=arguments)

    def _explicit_sql_plan(self, page: Any, state: SurfaceState, collection: str, columns: Any, where: Any, group_by: Any, measures: Any, sort: Any, scope: Any, sql: str) -> tuple[str, dict[str, Any], str]:
        try:
            collection_id, normalized = normalize_read_rows_plan(page, collection=collection, scope=scope, state=state)
        except ServerError as exc:
            if exc.code not in {"unknown_collection", "ambiguous_collection"}:
                raise
            resolved = resolve_sql_collection(
                page,
                state,
                requested=collection,
                sql=sql,
                scope=scope,
                resolver=lambda name: resolve_collection_name(page, name, state),
            )
            collection_id, normalized = normalize_read_rows_plan(page, collection=resolved.collection_id, scope=scope, state=state)
            normalized["interpreted_as"] = [*resolved.notes, *normalized.get("interpreted_as", [])]
        normalized["sql"] = sql
        if any(value not in (None, "", []) for value in (columns, where, group_by, measures, sort)):
            normalized.setdefault("interpreted_as", []).append({
                "field": "structured_plan", "given": "columns/where/group_by/measures/sort",
                "interpreted_as": "ignored", "reason": "an explicit sql SELECT is authoritative",
            })
        return collection_id, normalized, sql

    def _sql_read_plan(self, page: Any, state: SurfaceState, collection: str, columns: Any, where: Any, group_by: Any, measures: Any, sort: Any, limit: Any, scope: Any, sql: str | None) -> tuple[str, dict[str, Any], str] | None:
        if sql is None and not needs_sql_translation(group_by):
            return None
        if sql is not None:
            return self._explicit_sql_plan(page, state, collection, columns, where, group_by, measures, sort, scope, sql)
        collection_id, match = resolve_collection_name(page, collection, state)
        collection_obj = next((item for item in page.collections if item.id == collection_id), None)
        if collection_obj is None:
            raise ServerError("unknown_collection", f"unknown collection {collection!r}")
        handle = str(match.get("handle") or collection_id)
        translated, plan = translate_plan_to_sql(
            collection_obj, handle=handle, columns=columns, where=where, group_by=group_by,
            measures=measures, sort=sort, limit=limit,
        )
        normalized = {
            "collection": collection_id, "collection_match": match, "columns": columns, "where": where,
            "group_by": group_by, "measures": measures, "sort": sort, "limit": limit,
            "scope": scope or "traverse", "sql": plan["sql"],
            "interpreted_as": [*plan["interpreted_as"], {"field": "group_by", "given": group_by, "interpreted_as": plan["sql"], "reason": "SQL-like grouping is executed through the read-only SQL path"}],
        }
        return collection_id, normalized, translated

    # ---- read_rows ----------------------------------------------------------------------

    def _read_rows_sql(self, state: Any, sql_plan: tuple[str, dict[str, Any], str], scope: str | None, max_pages: int, cursor: str | None, detail: str, static_max_pages: int | None, max_pages_explicit: bool) -> tuple[dict[str, Any], dict[str, Any]]:
        collection_id, normalized, sql_text = sql_plan
        normalized["scope"] = scope or "traverse"
        out = self.sql_query(
            state.id, collection_id, sql_text, normalized["scope"], max_pages,
            cursor=cursor, collection_match=normalized["collection_match"], subgoal=str(sql_plan[1].get("subgoal") or ""),
            population_time_budget_seconds=normalized.get("population_time_budget_seconds", DEFAULT_POPULATION_TIME_BUDGET_SECONDS),
            detail=detail, use_static_index=True, static_max_pages=static_max_pages, max_pages_explicit=max_pages_explicit,
        )
        return out, normalized

    def _read_rows_structured(self, state: Any, page: Any, request: dict[str, Any], cursor: str | None, max_pages: int, detail: str, static_max_pages: int | None, max_pages_explicit: bool) -> tuple[dict[str, Any], dict[str, Any]]:
        plan_request = {key: request.get(key) for key in ("collection", "columns", "where", "group_by", "measures", "sort", "limit", "scope")}
        collection_id, normalized = normalize_read_rows_plan(page, state=state, **plan_request)
        plan = [normalized[key] for key in ("columns", "where", "group_by", "measures", "sort", "limit", "scope")]
        if request.get("subgoal"):
            normalized["subgoal"] = request.get("subgoal")
        out = self.query(
            state.id, collection_id, *plan, cursor, max_pages,
            collection_match=normalized["collection_match"], subgoal=str(request.get("subgoal") or ""),
            population_time_budget_seconds=request.get("population_time_budget_seconds", DEFAULT_POPULATION_TIME_BUDGET_SECONDS),
            detail=detail, use_static_index=True, static_max_pages=static_max_pages, max_pages_explicit=max_pages_explicit,
            linked=request.get("linked"),
        )
        return out, normalized

    def _execute_read_rows(self, state: Any, page: Any, request: dict[str, Any], cursor: str | None, max_pages: int | None) -> tuple[dict[str, Any], dict[str, Any]]:
        notes = []
        normalized_max_pages = normalize_max_pages(max_pages, notes)
        max_pages_explicit = normalized_max_pages is not None
        effective_max_pages = normalized_max_pages if max_pages_explicit else DEFAULT_TRAVERSE_MAX_PAGES
        static_max_pages = normalized_max_pages if max_pages_explicit else None
        sql_plan = self._sql_read_plan(
            page, state, request["collection"], request.get("columns"), request.get("where"), request.get("group_by"),
            request.get("measures"), request.get("sort"), request.get("limit"), request.get("scope"), request.get("sql"),
        )
        if sql_plan is not None and request.get("subgoal"):
            sql_plan[1]["subgoal"] = request.get("subgoal")
        if sql_plan is not None:
            sql_plan[1]["population_time_budget_seconds"] = request.get(
                "population_time_budget_seconds", DEFAULT_POPULATION_TIME_BUDGET_SECONDS,
            )
        detail = str(request.get("detail") or "compact")
        if sql_plan is not None:
            out, normalized = self._read_rows_sql(state, sql_plan, request.get("scope"), effective_max_pages, cursor, detail, static_max_pages, max_pages_explicit)
        else:
            out, normalized = self._read_rows_structured(state, page, request, cursor, effective_max_pages, detail, static_max_pages, max_pages_explicit)
        if notes:
            normalized["interpreted_as"] = [*notes, *normalized.get("interpreted_as", [])]
        return out, normalized

    def _merge_read_rows_notes(self, out: dict[str, Any], normalized: dict[str, Any], *, compact: bool) -> None:
        data = out["data"]
        combined = [*data.get("interpreted_as", []), *normalized.get("interpreted_as", [])]
        # An exact "-price" sort is already explicit in a native ranking. Keep
        # aliases, changed semantics and all full-detail diagnostics.
        native = (data.get("coverage") or {}).get("native_sort")
        sort_echo = None
        if compact and data.get("ranked_search") and isinstance(native, dict):
            field, direction = native.get("field"), native.get("direction")
            if field and direction in {"asc", "desc"}:
                sort_echo = ("-" if direction == "desc" else "") + field
        deduped = []
        seen = set()
        for note in combined:
            if (sort_echo and note.get("field") == "sort" and note.get("given") == sort_echo
                    and note.get("interpreted_as") == [{"column": field, "direction": direction}]):
                continue
            key = json.dumps(note, sort_keys=True, default=str)
            if key not in seen:
                seen.add(key)
                deduped.append(note)
        if deduped:
            data["interpreted_as"] = deduped
        elif combined:
            data.pop("interpreted_as", None)

    def read_rows(
        self,
        collection: str,
        surface: str | None = None,
        columns: list[str] | str | None = None,
        where: list[Any] | dict[str, Any] | str | None = None,
        group_by: list[str] | str | None = None,
        measures: list[Any] | dict[str, Any] | str | None = None,
        sort: list[Any] | dict[str, Any] | str | None = None,
        limit: int | None = None,
        scope: str | None = None,
        cursor: str | None = None,
        max_pages: int | None = None,
        sql: str | None = None,
        subgoal: str | None = None,
        population_time_budget_seconds: float = DEFAULT_POPULATION_TIME_BUDGET_SECONDS,
        detail: str = "compact",
        linked: str | None = None,
        platform: str | None = None,
    ) -> dict[str, Any]:
        arguments = {"collection": collection, "surface": surface, "columns": columns, "where": where, "group_by": group_by,
                     "measures": measures, "sort": sort, "limit": limit, "scope": scope, "cursor": cursor, "max_pages": max_pages, "sql": sql,
                     "subgoal": subgoal, "population_time_budget_seconds": population_time_budget_seconds, "detail": detail, "linked": linked}
        if platform is not None:
            arguments["platform"] = platform

        def impl():
            detail_value, detail_note = self._detail_value(detail, default="compact")
            arguments["detail"] = detail_value
            arguments["linked"] = validate_linked_input(linked, sql=sql, group_by=group_by, measures=measures)
            requested_collection = collection
            ref_text = str(collection or "")
            ref_surface = None
            if SHORT_UIA_REF_RE.fullmatch(ref_text):
                ref_surface = self._uia_ref_registry.surface_for_ref(ref_text)
            elif REF_RE.fullmatch(ref_text):
                candidate_surface = parse_ref(ref_text)[0]
                known = self.states.get(candidate_surface)
                if candidate_surface.startswith("uia-") or (known is not None and known.adapter == "uia"):
                    ref_surface = candidate_surface
            elif COMPACT_REF_RE.fullmatch(ref_text):
                ref_surface = surface
            if ref_surface:
                if surface not in (None, "", "current", "active", ref_surface):
                    raise ServerError("wrong_surface", f"collection ref belongs to {ref_surface}, not {surface}")
                state = self._resolve_surface(ref_surface, read_only=True, platform=platform)
            else:
                state = self._resolve_surface(surface, read_only=True, platform=platform)
            page = self._extract(state)
            if state.adapter == "uia" and (SHORT_UIA_REF_RE.fullmatch(ref_text) or REF_RE.fullmatch(ref_text) or COMPACT_REF_RE.fullmatch(ref_text)):
                target, _resolution, _node = validate_ref(
                    state, self._adapter(state), ref_text, lambda stale: self._stale_recovery(state, stale),
                )
                target_label = canonical_label(target.text)
                matches = [item for item in page.collections if target_label and canonical_label(item.label) == target_label]
                if len(matches) != 1:
                    raise ServerError(
                        "unknown_collection",
                        f"element ref {collection!r} does not name one visible collection",
                        {"available_collections": collection_candidates(page, state)},
                    )
                requested_collection = matches[0].id
            self.views.remember_handles(state, page, "")
            request = {key: arguments[key] for key in ("collection", "columns", "where", "group_by", "measures", "sort", "limit", "scope", "sql", "subgoal", "population_time_budget_seconds", "detail", "linked")}
            request["collection"] = requested_collection
            try:
                out, normalized = self._execute_read_rows(state, page, request, cursor, max_pages)
            except ServerError as exc:
                if exc.code != "unknown_collection":
                    raise
                fallback = self._read_rows_session_source(
                    state,
                    page,
                    request,
                    cursor,
                    max_pages if max_pages is not None else DEFAULT_TRAVERSE_MAX_PAGES,
                )
                if fallback is None:
                    settled = self._page_with_late_collections(state, page)
                    if settled is None:
                        raise
                    # Rows that a tab or filter click loads asynchronously were missing from the first read.
                    page = settled
                    self.views.remember_handles(state, page, "")
                    out, normalized = self._execute_read_rows(state, page, request, cursor, max_pages)
                else:
                    out, normalized = fallback
            if detail_note is not None:
                normalized["interpreted_as"] = [detail_note, *normalized.get("interpreted_as", [])]
            if "error" in out:
                out["error"] = enrich_error_payload(out["error"], tool="read_rows", arguments=arguments)
                out["normalized_plan"] = normalized
            else:
                out["kind"] = "read_rows"
                self._merge_read_rows_notes(out, normalized, compact=detail_value == "compact")
                if state.adapter == "uia" and isinstance(out.get("data"), dict):
                    out["data"] = compact_uia_read_rows(out["data"])
            if state.adapter == "uia":
                out = normalize_uia_refs(out, state)
            return out

        probe = surface if isinstance(surface, str) and surface not in {"current", "active"} and not urlparse(surface).scheme else ""
        return self._call_read(probe, impl, tool="read_rows", arguments=arguments)
