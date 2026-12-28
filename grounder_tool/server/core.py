"""Platform-neutral orchestration for the revisioned tiny-grounder MCP contract."""

from __future__ import annotations

import base64
from contextvars import ContextVar
import json
import logging
import math
import re
import time
from collections.abc import Iterable
from dataclasses import replace
from typing import Any
from urllib.parse import urlparse

from grounder.records import Collection, Element, Page
from grounder_tool.query import QueryError
from grounder_tool.rankers import ExactRanker, Ranker
from grounder_tool.server.actions import action_alternatives, REF_ACTION_KEYS, normalise_action
from grounder_tool.server.answer_format import analyze_collection, compact_answer_format, result_row_keys
from grounder_tool.server.answer_notes import answer_format_notes
from grounder_tool.server.adapter import AdapterError, DesktopAdapter, SurfaceAdapter
from grounder_tool.server.binder import BINDER_ROW_BATCH, Binder, BindingRequest, GoalContext, compact_binding, merge_binding_results
from grounder_tool.server.collection_identity import remember_collection_aliases
from grounder_tool.server.code_mode import run_script
from grounder_tool.server.completion import corrected_answer_example, interpret_common_done_shape, nest_bare_answer_example, lenient_answer_value, normalise_done, validate_answer_schema
from grounder_tool.server.snapshot import _uia_grid_context, collection_row_previews, compact_post_state, desktop_post_state
from grounder_tool.server.uia_serialization import compact_uia_act_receipt, compact_uia_data, compact_uia_ocr
from grounder_tool.server.snapshot_first import SnapshotOperationsMixin
from grounder_tool.server.population_cache import StaticPopulationCache
from grounder_tool.server.query_api import QueryOperationsMixin
from grounder_tool.server.receipts import compact_act_receipt, compact_desktop_batch_receipt, compact_desktop_error, compact_record_diff, desktop_inline_detail_actions, desktop_state_changes, receipt_headers, uia_committed_lines
from grounder_tool.server.semantic import canonical_label, navigation_edges, semantic_collection_names
from grounder_tool.server.diff import diff_pages
from grounder_tool.server.desktop import coordinate_target
from grounder_tool.server.done_check import (
    DetailNavigationTracker,
    EvidenceIndex,
    PAGE_TRANSCRIPTION_MESSAGE,
    done_check_payload,
    duplicate_answer_issue,
    navigation_not_found_issue,
    not_found_status_issue,
)
from grounder_tool.server.errors import ServerError
from grounder_tool.server.find import FindService
from grounder_tool.server.form_fill import resolve_fill_fields
from grounder_tool.server.form_receipt import receipt_form_controls
from grounder_tool.server.refs import (
    COMPACT_REF_RE,
    REF_RE,
    SurfaceState,
    SHORT_UIA_REF_RE,
    UIARefRegistry,
    expand_ref,
    make_ref,
    normalize_uia_refs,
    parse_ref,
    ref_for_element,
    commit_page,
    fingerprint_page,
    stale_recovery,
    uia_identity_matches,
    validate_ref,
)
from grounder_tool.server.row_actions import action_needs_row_resolution, resolve_row_scoped_action
from grounder_tool.server.recovery import enrich_error_payload
from grounder_tool.server.relevance_oracle import RelevanceOracle
from grounder_tool.server.redaction import Safety
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.serialization import jsonable
from grounder_tool.server.traverse import CursorStore
from grounder_tool.server.view import ViewService
from grounder_tool.server.visual import crop_viewport_png, desktop_image_data, prepare_mcp_image, validate_mcp_max_side
from grounder_tool.server.waitops import normalise_predicate, wait_match
from grounder_tool.server.waits import wait_until


# axdump error codes thrown before the action is performed; they can never mean "outcome unknown".
PRE_DISPATCH_FAILURE_CODES = {"stale_ref", "invalid_bounds", "disabled", "invalid_argument", "action_failed"}
# Operations whose effect is a structural tree change; batch deferral is disabled for them.
# An AX page committed within this many seconds after a dispatch may predate asynchronous UI work.
AX_SETTLED_READ_SECONDS = 1.0
# Bounded post-act poll for navigation that swaps a detail pane after the selection already changed.
AX_NAVIGATION_SETTLE_SECONDS = 1.0
# Bounded wait for a disabled sheet/dialog button (progress sheets) before reporting `disabled`.
AX_DISABLED_WAIT_SECONDS = 10.0
AX_DISABLED_POLL_SECONDS = 0.4
BATCH_STRUCTURE_MUTATING_OPS = {"expand", "menu", "context_menu", "select", "select_option"}
LOGGER = logging.getLogger(__name__)
ACT_PHASE_TIMING: ContextVar[dict[str, float] | None] = ContextVar("tiny_grounder_act_phase_timing", default=None)


def creation_action(spec: dict[str, Any], target: Element | None) -> bool:
    """Whether this command is phrased as creating a new native object."""
    if spec.get("op") == "click" and target is not None and target.role == "button":
        label = target.text.strip().casefold()
        return label in {"add", "new", "create", "+"} or label.startswith(("add ", "new ", "create "))
    if spec.get("op") == "menu":
        path = spec.get("path") or []
        if isinstance(path, list) and path:
            leaf = str(path[-1]).strip().casefold().rstrip(".…")
            return leaf in {"add", "new", "create", "+"} or leaf.startswith(("add ", "new ", "create "))
    return False

WAIT_STEP_MAX_SECONDS = 5.0


def expand_wait_step(raw: Any) -> Any:
    """Expand the act-step shorthand {"wait": seconds} / {"wait": "text"} into the wait op.

    Seconds settle (capped at WAIT_STEP_MAX_SECONDS); text polls until it is present (or gone with
    "gone": true) within the same cap. Anything else passes through unchanged.
    """
    if not isinstance(raw, dict) or "wait" not in raw or raw.get("op") or raw.get("type"):
        return raw
    value = raw.get("wait")
    rest = {key: item for key, item in raw.items() if key != "wait"}
    cap_ms = int(WAIT_STEP_MAX_SECONDS * 1000)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return {**rest, "op": "wait", "ms": int(round(min(max(float(value), 0.0), WAIT_STEP_MAX_SECONDS) * 1000))}
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            seconds = float(text.removesuffix("s")) if text.removesuffix("s").replace(".", "", 1).isdigit() else None
        except ValueError:
            seconds = None
        if seconds is not None:
            return {**rest, "op": "wait", "ms": int(round(min(seconds, WAIT_STEP_MAX_SECONDS) * 1000))}
        timeout = rest.get("timeout_ms")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            timeout = cap_ms
        return {**rest, "op": "wait", "text": text, "timeout_ms": min(int(timeout), cap_ms)}
    return raw


UIA_UNSAVED_TITLE_MARKERS = ("*", "\u25cf", "\u2022")


def uia_title_marks_unsaved(title: Any) -> bool:
    """A Windows document title's unsaved marker: a leading or trailing '*' / '●' / '•', or a
    'Modified' tag ("report.txt (Modified)", "[Modified] notes")."""
    text = str(title or "").strip()
    if not text:
        return False
    if text.startswith(UIA_UNSAVED_TITLE_MARKERS) or text.endswith(UIA_UNSAVED_TITLE_MARKERS):
        return True
    return re.search(r"[\(\[]\s*modified\s*[\)\]]|[-\u2013\u2014:]\s*modified\s*$", text, re.IGNORECASE) is not None


def uia_text_marks_unsaved(text: Any) -> bool:
    """A status indicator's accessible text saying the open document has unsaved changes."""
    value = str(text or "").casefold()
    return "document has been modified" in value or "unsaved changes" in value


class GrounderCore(SnapshotOperationsMixin, QueryOperationsMixin):
    """Orchestrate adapter surfaces, revisions, actions, typed queries and terminal results."""

    def __init__(
        self,
        adapters: SurfaceAdapter | Iterable[SurfaceAdapter],
        *,
        ranker: Ranker | None = None,
        safety: Safety | None = None,
        safety_policy: SafetyPolicy | None = None,
        allowed_schemes: tuple[str, ...] = ("http", "https"),
        instrument_timing: bool = False,
        max_cursors: int = 32,
        edge_ranker: Any | None = None,
        code_timeout_seconds: float | None = None,
        binder: Binder | None = None,
        session_context: GoalContext | None = None,
        answer_format: bool = False,
        relevance_oracle: RelevanceOracle | None = None,
        default_platform: str = "web",
        desktop_expected: bool | None = None,
        desktop_platform: str | None = None,
        desktop_unavailable: dict[str, str] | None = None,
    ) -> None:
        if hasattr(adapters, "extract"):
            adapters = [adapters]  # type: ignore[list-item]
        self.adapters = {adapter.name: adapter for adapter in adapters}  # type: ignore[union-attr]
        if not self.adapters:
            raise ValueError("at least one adapter is required")
        self.ranker = ranker or ExactRanker()
        self.safety = safety or Safety()
        self.safety_policy = safety_policy or SafetyPolicy.default()
        self.allowed_schemes = set(allowed_schemes)
        self.instrument_timing = instrument_timing
        self.edge_ranker = edge_ranker
        self.relevance_oracle = relevance_oracle
        self.code_timeout_seconds = None if code_timeout_seconds is None else float(code_timeout_seconds)
        self.states: dict[str, SurfaceState] = {}
        self._uia_ref_registry = UIARefRegistry()
        self._last_context_menu_ref: dict[str, str] = {}
        self._recent_surface: str | None = None
        self.cursors = CursorStore(max_size=max_cursors)
        self.population_captures: dict[str, tuple[Collection, dict[str, Any], dict[str, Any]]] = {}
        self.static_population_cache = StaticPopulationCache()
        self.max_population_captures = 16
        self.done_result: dict[str, Any] | None = None
        self._done_check_blocked = False
        self._evidence_index = EvidenceIndex()
        self._detail_navigation = DetailNavigationTracker()
        self._untyped_done_rejected = False
        self._schema_done_rejected = False
        self._action_failures: dict[tuple[str, int, str], dict[str, Any]] = {}
        self._no_progress: dict[tuple[str, str], int] = {}
        self._surface_stuck: dict[str, int] = {}
        self._image_digests: dict[str, str] = {}
        self._dialog_control_history: dict[str, dict[str, dict[str, Any]]] = {}
        self._pending_dialog_edits: dict[str, str] = {}
        self._save_as_requested_extension: dict[str, str] = {}
        self._last_live_surface_ids: set[str] = set()
        self._last_live_surfaces: list[dict[str, Any]] = []
        self.views = ViewService(self._extract, instrument_timing=instrument_timing)
        self.finder = FindService(self._extract, self.views, self.ranker)
        self.binder = binder
        self.session_context = session_context or GoalContext()
        self.answer_format_enabled = bool(answer_format)
        self._answer_format_analyses: list[dict[str, Any]] = []
        desktop_present = any(self._adapter_platform(adapter) == "desktop" for adapter in self.adapters.values())
        self.desktop_expected = desktop_present if desktop_expected is None else bool(desktop_expected)
        self.desktop_platform = desktop_platform or ("macos" if "ax" in self.adapters else "windows" if "uia" in self.adapters else None)
        self.desktop_unavailable = dict(desktop_unavailable or {})
        self.default_platform = self._checked_platform(default_platform, field="default_platform") or "web"
        self._configured_default_platform = self.default_platform

    @staticmethod
    def _checked_platform(value: str | None, *, field: str = "platform") -> str | None:
        if value is None:
            return None
        platform = str(value).strip().casefold()
        if platform not in {"web", "desktop"}:
            raise ValueError(f"{field} must be 'web' or 'desktop'")
        return platform

    def _validate_platform(self, value: str | None, *, field: str = "platform") -> str | None:
        try:
            return self._checked_platform(value, field=field)
        except ValueError as exc:
            raise ServerError("invalid_argument", str(exc)) from exc

    def _adapter_platform(self, adapter: SurfaceAdapter) -> str:
        if isinstance(adapter, DesktopAdapter):
            return "desktop"
        capabilities = getattr(adapter, "capabilities", {}) or {}
        if capabilities.get("open_app") or capabilities.get("open_window") or capabilities.get("open_document"):
            return "desktop"
        return "web"

    def _state_platform(self, state: SurfaceState) -> str:
        return self._adapter_platform(self._adapter(state))

    def _has_platform_adapter(self, platform: str) -> bool:
        return any(
            self._adapter_platform(adapter) == platform and not getattr(adapter, "platform_unavailable", False)
            for adapter in self.adapters.values()
        )

    def _multi_platform(self) -> bool:
        return self.desktop_expected and self._has_platform_adapter("web")

    def _desktop_only(self) -> bool:
        return self.desktop_expected and not self._has_platform_adapter("web")

    def _require_platform_available(self, platform: str) -> None:
        if self._has_platform_adapter(platform):
            return
        if platform == "desktop":
            detail = self.desktop_unavailable.get("detail") or "native desktop control is unavailable on this machine"
            action = self.desktop_unavailable.get("action") or "run `uvx tiny-grounder@latest setup` and follow the printed desktop permission remedy"
            raise ServerError("desktop_unavailable", detail, {"action": action})
        raise ServerError(
            "platform_unavailable",
            "web control is not available in this desktop-only server",
            {"action": "restart without --desktop-only, or pass platform='desktop'"},
        )

    def _validate_state_platform(self, state: SurfaceState, platform: str | None, *, ref: str | None = None) -> None:
        if platform is None:
            return
        actual = self._state_platform(state)
        if actual == platform:
            return
        owner = f"ref {ref!r}" if ref else f"surface {state.id!r}"
        raise ServerError(
            "platform_mismatch",
            f"platform='{platform}' contradicts {owner}: it belongs to the {actual} platform",
            {"surface": state.id, "surface_platform": actual, "requested_platform": platform},
        )

    # ---- goal context and evidence binding --------------------------------------------

    def context(self, goal: str | None = None, output_schema: dict[str, Any] | None = None,
                current_date: str | None = None, clear: bool = False,
                default_platform: str | None = None) -> dict[str, Any]:
        def impl():
            try:
                self.session_context.update(
                    goal=goal, output_schema=output_schema, current_date=current_date, clear=bool(clear),
                )
                if clear:
                    self.default_platform = self._configured_default_platform
                if default_platform is not None:
                    self.default_platform = self._checked_platform(default_platform, field="default_platform") or self.default_platform
            except ValueError as exc:
                raise ServerError("invalid_argument", str(exc)) from exc
            data = self.session_context.to_dict()
            if self._multi_platform():
                data["default_platform"] = self.default_platform
            data["binder_configured"] = self.binder is not None
            data["storage_only_without_binder"] = self.binder is None
            return self._envelope("", 0, "context", data)

        arguments = {
            "goal": goal, "output_schema": output_schema, "current_date": current_date, "clear": clear,
        }
        if default_platform is not None:
            arguments["default_platform"] = default_platform
        return self._call("", impl, tool="context", arguments=arguments)

    @staticmethod
    def _binding_row(row: Any) -> dict[str, Any]:
        fields = {}
        for cell in row.cells:
            fields[cell.column] = {
                "text": cell.text, "value": cell.value, "unit": cell.unit or None, "state": dict(cell.state or {}),
            }
        return {"key": row.key, "key_quality": row.key_quality, "fields": fields}

    def _binding_for_collection(self, collection: Any, rows: list[Any], coverage: dict[str, Any], subgoal: str = "") -> dict[str, Any] | None:
        if self.binder is None:
            return None
        binding_rows = [self._binding_row(row) for row in rows]
        collection_data = {
            "id": collection.id, "label": collection.label, "kind": collection.kind,
            "columns": [dict(item) for item in collection.columns], "row_count": len(collection.rows),
        }
        chunks = [binding_rows[index:index + BINDER_ROW_BATCH] for index in range(0, len(binding_rows), BINDER_ROW_BATCH)]
        if not chunks:
            chunks = [[]]
        requests = [
            BindingRequest(
                goal=self.session_context.goal,
                subgoal=str(subgoal or ""),
                output_schema=self.session_context.output_schema,
                current_date=self.session_context.current_date,
                collection=collection_data,
                rows=batch,
                coverage=dict(coverage or {}),
            )
            for batch in chunks
        ]
        try:
            return compact_binding(merge_binding_results([self.binder.bind(request) for request in requests]))
        except Exception as exc:
            return {"abstain": True, "reason_code": "binder_error", "reason": f"{type(exc).__name__}: {exc}"}


    def _answer_format_for_collection(self, collection: Any, data: dict[str, Any],
                                      column_ids: set[str] | None = None) -> dict[str, Any] | None:
        """Build and remember compact canonical forms for the rows this read exposed."""
        if not self.answer_format_enabled:
            return None
        try:
            analysis = analyze_collection(
                collection,
                goal=self.session_context.goal,
                output_schema=self.session_context.output_schema,
                row_keys=result_row_keys(data),
                column_ids=column_ids,
            )
        except Exception:
            return None
        if not analysis.get("columns"):
            return None
        self._answer_format_analyses.append(analysis)
        del self._answer_format_analyses[:-4]
        return compact_answer_format(analysis)

    # ---- envelopes, serialization and errors ----------------------------------------

    def close(self) -> None:
        for adapter in self.adapters.values():
            adapter.close()

    def _envelope(self, surface: str, revision: int, kind: str, data: Any, next_: Any = None) -> dict[str, Any]:
        if isinstance(data, dict):
            data = {key: value for key, value in data.items() if not str(key).startswith("_")}
        state = self.states.get(surface)
        if state is not None and state.adapter == "uia":
            data = normalize_uia_refs(data, state)
        if kind in {"open", "act", "snapshot"} and surface:
            self._recent_surface = surface
        redacted = self.safety.redact(jsonable(data))
        out = {"surface": surface, "revision": revision, "kind": kind, "data": redacted}
        if next_ is not None:
            out["next"] = next_
        if kind in {"open", "act"}:
            state = self.states.get(surface)
            if state is not None:
                self._detail_navigation.observe(state.page)
        if kind != "done":
            try:
                self._evidence_index.add_envelope(kind, redacted)
            except Exception:
                pass
        return out

    def _error_envelope(self, surface: str, error: ServerError, *, tool: str = "", arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        state = self.states.get(surface) if surface else None
        revision = state.revision if state is not None else 0
        payload = {
            "code": error.code,
            "detail": error.detail,
            **({"recovery": error.recovery} if error.recovery is not None else {}),
        }
        payload = enrich_error_payload(payload, tool=tool, arguments=arguments)
        # Keep the original macOS action error contract. Windows added file-panel operations and
        # compacted duplicate recovery keys; neither change applies to AX callers.
        ax_only = state is not None and state.adapter == "ax" or (
            state is None and bool(self.adapters) and all(getattr(adapter, "name", "") == "ax" for adapter in self.adapters.values())
        )
        if ax_only and tool == "act" and isinstance(payload.get("valid_options"), dict):
            operations = payload["valid_options"].get("operations")
            if isinstance(operations, list):
                ax_operations = [
                    "adjust", "back", "click", "click_at", "context_menu", "drag", "expand",
                    "fill", "focus", "hover", "key", "menu", "scroll", "select",
                    "select_option", "set_checked", "type",
                ]
                payload["valid_options"]["operations"] = ax_operations
                recovery = dict(payload.get("recovery") or {})
                recovery["valid_options"] = {"operations": ax_operations}
                payload["recovery"] = recovery
            action = arguments.get("action") if isinstance(arguments, dict) else None
            if isinstance(action, dict) and payload.get("detail", "").startswith("missing required field action.ref"):
                op = str(action.get("op") or action.get("type") or "")
                shape = {
                    "set_checked": '{"type":"set_checked","ref":"<ref>","checked":true}',
                    "click": '{"type":"click","ref":"<ref>"}',
                    "type": '{"type":"type","ref":"<ref>","text":"text","replace":true}',
                    "select": '{"type":"select","ref":"<ref>"}',
                }.get(op)
                if shape:
                    payload["detail"] = f"field action.ref must be string, got {type(action.get('ref')).__name__}; expected shape: {shape}"
                    payload["reason"] = payload["detail"]
        if state is not None and state.adapter == "uia":
            if error.code == "not_actionable" and tool == "act":
                action = arguments.get("action") if isinstance(arguments, dict) else None
                action = action if isinstance(action, dict) else {}
                if action.get("op") == "click":
                    label = self._uia_ref_label(state, action.get("ref"))
                    if label:
                        recovery = payload.get("recovery")
                        if not isinstance(recovery, dict):
                            recovery = {}
                            payload["recovery"] = recovery
                        recovery["next_call"] = {
                            "tool": "find", "arguments": {"surface": state.id, "subgoal": label},
                        }
            payload = normalize_uia_refs(payload, state)
        return {
            "surface": surface,
            "revision": revision,
            "error": self.safety.redact(jsonable(payload)),
        }

    def _with_replacement_surface(self, surface: str, error: ServerError) -> ServerError:
        if error.code not in {"unavailable", "surface_closed"}:
            return error
        replacement = self._certified_replacement_surface(surface)
        if not replacement:
            return error
        recovery = dict(error.recovery) if isinstance(error.recovery, dict) else {}
        recovery.update({
            "replacement_surface": replacement,
            "next_call": {"tool": "snapshot", "arguments": {"surface": replacement}},
        })
        return ServerError(error.code, error.detail, recovery)

    def _call(self, surface: str, fn, *, tool: str = "", arguments: dict[str, Any] | None = None):
        try:
            return fn()
        except ServerError as exc:
            return self._error_envelope(surface, self._with_replacement_surface(surface, exc), tool=tool, arguments=arguments)
        except AdapterError as exc:
            error = ServerError(exc.code, exc.detail, getattr(exc, "recovery", None))
            return self._error_envelope(surface, self._with_replacement_surface(surface, error), tool=tool, arguments=arguments)
        except QueryError as exc:
            recovery = {"available_columns": exc.available_columns} if exc.available_columns else None
            return self._error_envelope(surface, ServerError(exc.code, exc.detail, recovery), tool=tool, arguments=arguments)
        except Exception as exc:  # keep one bad tool call from killing the stdio server
            # Bench rounds surface internal_error with no way back to the failing frame; embed the
            # innermost frames in the detail so postmortems do not need a live reproduction.
            detail = f"{type(exc).__name__}: {exc}"
            try:
                import traceback as _tb
                frames = _tb.extract_tb(exc.__traceback__)
                if frames:
                    tail = "; ".join(f"{fr.filename.rsplit('/',1)[-1]}:{fr.lineno} in {fr.name}" for fr in frames[-3:])
                    detail = f"{detail} [{tail}]"
            except Exception:
                pass
            return self._error_envelope(surface, ServerError("internal_error", detail), tool=tool, arguments=arguments)

    # ---- surfaces and revisions ------------------------------------------------------

    def _migrate_surface_state(self, state: SurfaceState) -> dict[str, str] | None:
        """Move revision continuity to an adapter-certified replacement surface.

        Desktop applications may close and recreate their top-level HWND around an action. The adapter
        owns the identity evidence for that re-binding; core only uses the certified mapping to move the
        logical surface state, never window-title heuristics of its own.
        """
        adapter = self.adapters.get(state.adapter)
        if adapter is None or self.states.get(state.id) is not state:
            return None
        canonical = getattr(adapter, "canonical_surface", None)
        replacement_for = getattr(adapter, "replacement_for", None)
        target = ""
        try:
            if callable(canonical):
                target = str(canonical(state.id) or "")
            elif callable(replacement_for):
                target = str(replacement_for(state.id) or "")
        except Exception:
            target = ""
        if not target or target == state.id:
            return None
        original = state.id
        if state.adapter == "uia":
            self._uia_ref_registry.migrate_surface(original, target)
        self.states.pop(original, None)
        if self.states.get(target) is not state:
            self.states.pop(target, None)
        state.id = target
        self.states[target] = state
        return {"from": original, "to": target}

    def _sync_surfaces(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for adapter in self.adapters.values():
            try:
                surfaces = adapter.list_surfaces()
            except AdapterError:
                continue
            for info in surfaces:
                sid = str(info["id"])
                info = dict(info)
                info["adapter"] = adapter.name
                out.append(info)
                if sid not in self.states:
                    self.states[sid] = SurfaceState(
                        sid, adapter.name, str(info.get("kind", "surface")), relevance_oracle=self.relevance_oracle,
                    )
                if adapter.name == "uia":
                    self._uia_ref_registry.register_surface(sid)
                    self.states[sid].uia_ref_registry = self._uia_ref_registry
        adapter_window_counts: dict[str, int] = {}
        for info in out:
            adapter_window_counts[info["adapter"]] = adapter_window_counts.get(info["adapter"], 0) + 1
        for state in list(self.states.values()):
            if state.adapter == "uia" and not any(str(item.get("id")) == state.id for item in out):
                self._evict_dead_uia_state(state.id)
                if self.states.get(state.id) is not state:
                    continue
            state.multi_window = adapter_window_counts.get(state.adapter, 0) > 1
            self._migrate_surface_state(state)
            if state.adapter == "uia":
                self._uia_ref_registry.register_surface(state.id)
                state.uia_ref_registry = self._uia_ref_registry
        self._last_live_surfaces = [dict(info) for info in out]
        self._last_live_surface_ids = {str(info.get("id") or "") for info in out if info.get("id")}
        return out

    def _evict_dead_uia_state(self, surface: str) -> bool:
        """Evict a cached UIA surface only after its HWND liveness probe confirms closure."""
        state = self.states.get(surface)
        adapter = self.adapters.get("uia")
        probe = getattr(adapter, "surface_alive", None)
        if state is None or state.adapter != "uia" or not callable(probe):
            return False
        try:
            alive = probe(surface)
        except AdapterError as exc:
            if exc.code not in {"unavailable", "surface_closed", "unknown_surface"}:
                LOGGER.warning("UIA liveness check failed for %s: %s", surface, exc)
                return False
            alive = False
        except Exception:
            LOGGER.exception("UIA liveness check failed for %s", surface)
            return False
        if alive is not False:
            return False
        migrated = self._migrate_surface_state(state)
        if migrated:
            if getattr(self, "_last_resolved_surface_id", None) == surface:
                self._last_resolved_surface_id = state.id
            return True
        self.states.pop(surface, None)
        if getattr(self, "_last_resolved_surface_id", None) == surface:
            self._last_resolved_surface_id = None
        return True

    def _certified_replacement_surface(self, surface: str, *, all_adapters: bool = False) -> str | None:
        state = self.states.get(surface)
        if all_adapters:
            adapters = list(self.adapters.values())
        else:
            adapter = self.adapters.get(state.adapter) if state is not None else self.adapters.get("uia")
            adapters = [adapter] if adapter is not None and getattr(adapter, "name", "") == "uia" else []
        for adapter in adapters:
            method_names = ("resolve_replacement_surface", "canonical_surface", "replacement_for")
            if all_adapters:
                method = next((getattr(adapter, name, None) for name in method_names if callable(getattr(adapter, name, None))), None)
                methods = [method] if method is not None else []
            else:
                methods = [getattr(adapter, name, None) for name in method_names]
            for method in methods:
                if not callable(method):
                    continue
                try:
                    replacement = str(method(surface) or "")
                except AdapterError as exc:
                    if exc.code not in {"unavailable", "surface_closed", "unknown_surface"}:
                        LOGGER.warning("Surface replacement lookup failed for %s: %s", surface, exc)
                    continue
                except Exception:
                    LOGGER.exception("Surface replacement lookup failed for %s", surface)
                    continue
                if replacement and replacement != surface:
                    return replacement
        return None

    def _state(self, surface: str) -> SurfaceState:
        self._sync_surfaces()
        state = self.states.get(surface)
        if state is None:
            # A replacement can be certified while core is between operations (for example immediately
            # after open returns but before the opened state is first resolved). The old id remains an
            # alias for the same logical surface; refs minted on it still keep strict revision semantics.
            resolved_target = self._certified_replacement_surface(surface, all_adapters=True) or ""
            if resolved_target:
                if resolved_target not in self.states:
                    self._sync_surfaces()
                state = self.states.get(resolved_target)
        if state is None:
            owner = self._closed_popup_owner(surface)
            if owner:
                state = self.states.get(owner)
        if state is None or state.adapter not in self.adapters:
            known = sorted(self.states)
            raise ServerError("unknown_surface", f"unknown surface {surface!r}; known surfaces: {known}")
        return state

    def _adapter(self, state: SurfaceState) -> SurfaceAdapter:
        return self.adapters[state.adapter]

    def _closed_popup_owner(self, surface: str) -> str | None:
        """Owner window of a popup/flyout surface that has closed, when the adapter tracks one.

        A clicked menu item or flyout button closes its popup; later steps and calls naming the popup
        continue on the window it served instead of failing as a closed or unknown surface. The owner
        keeps its own state and revision: nothing migrates, so its refs stay valid.
        """
        adapter = self.adapters.get("uia")
        lookup = getattr(adapter, "popup_owner_for", None)
        if not callable(lookup):
            return None
        probe = getattr(adapter, "surface_alive", None)
        try:
            if callable(probe) and probe(str(surface)) is not False:
                return None
            owner = lookup(str(surface))
        except Exception:
            return None
        if not owner or owner == surface:
            return None
        if owner not in self.states:
            self._sync_surfaces()
        return str(owner) if owner in self.states else None

    def _extract(self, state: SurfaceState, *, commit: bool = True, allow_cache: bool = True) -> Page:
        adapter = self._adapter(state)
        alive = True
        if allow_cache and state.adapter == "uia" and state.page is not None:
            probe = getattr(adapter, "surface_alive", None)
            if callable(probe):
                try:
                    alive = probe(state.id) is not False
                except AdapterError as exc:
                    if exc.code in {"unavailable", "surface_closed", "unknown_surface"}:
                        alive = False
                    else:
                        LOGGER.warning("UIA cache liveness check failed for %s: %s", state.id, exc)
                        alive = False
                except Exception:
                    LOGGER.exception("UIA cache liveness check failed for %s", state.id)
                    alive = False
        if (
            allow_cache
            and alive
            and isinstance(adapter, DesktopAdapter)
            and state.page is not None
            and state.extracted_at_mutation == state.mutations
            and self._ax_page_settled(state)
        ):
            # No dispatch since the committed extraction: the tree a read would walk is the tree
            # already committed. Desktop extractions cost seconds on large Explorer/MMC trees and
            # reads dominate most sessions, so reuse here is the single largest latency lever.
            # Dispatches (including scroll pager steps) increment mutations and force re-extraction.
            return state.page
        extract_started = time.perf_counter()
        page = adapter.extract(state.id)
        if isinstance(adapter, DesktopAdapter):
            state.extraction_ms_worst = max(state.extraction_ms_worst, (time.perf_counter() - extract_started) * 1000.0)
        # Extraction itself can be the point at which a desktop adapter proves that the action's HWND
        # was replaced. Migrate before committing so new refs are minted on the replacement surface.
        self._migrate_surface_state(state)
        if commit and getattr(page, "_grounder_cache_reused", False) and state.page is page:
            return page
        if commit:
            commit_page(state, page)
            state.extracted_at_mutation = state.mutations
            state.extracted_at = time.monotonic()
            self._detail_navigation.observe_collection(page)
            remember_collection_aliases(state, page)
            navigation_generation = getattr(adapter, "navigation_generation", None)
            network_generation = getattr(adapter, "network_generation", None)
            input_generation = getattr(adapter, "input_generation", None)
            if navigation_generation is not None:
                nav = navigation_generation(state.id)
                net = network_generation(state.id) if network_generation is not None else None
                inputs = input_generation(state.id) if input_generation is not None else None
                if nav is not None and nav != state.navigation_generation:
                    state.navigation_generation = nav
                    state.network_generation = net
                    state.input_generation = inputs
                    state.content_dirty = False
                else:
                    if net is not None and state.network_generation is not None and net != state.network_generation:
                        state.network_generation = net
                        state.content_dirty = True
                    elif state.network_generation is None:
                        state.network_generation = net
                    if inputs is not None and state.input_generation is not None and inputs != state.input_generation:
                        state.input_generation = inputs
                        state.content_dirty = True
                    elif state.input_generation is None:
                        state.input_generation = inputs
        return page

    @staticmethod
    def _ax_page_settled(state: SurfaceState) -> bool:
        """Whether a committed AX page may serve a read without a new walk.

        macOS apps finish many dispatches asynchronously: a System Settings sidebar click returns before
        the detail pane and the window title load. A page committed by the post-act extraction inside
        that window, or one whose window title is still empty, is a race rather than the settled tree, so
        AX reads re-walk it. Other adapters keep the plain no-dispatch-since-commit rule.
        """
        if state.adapter != "ax" or state.page is None:
            return True
        if not str(state.page.title or "").strip():
            return False
        if state.last_dispatch_at and state.extracted_at - state.last_dispatch_at < AX_SETTLED_READ_SECONDS:
            return False
        return True

    def _stale_recovery(self, state: SurfaceState, stale: Element | None = None) -> dict[str, Any]:
        return stale_recovery(
            state,
            extract=lambda: self._extract(state),
            short_view=lambda s, page, budget: self.views.short_view(s, page, budget),
            stale=stale,
        )

    def surfaces(self) -> dict[str, Any]:
        return self._call("", lambda: self._envelope("", 0, "surfaces", {"surfaces": self._sync_surfaces()}))

    @staticmethod
    def _target_parts(target: Any) -> tuple[str, str]:
        if isinstance(target, str):
            kind = "url" if urlparse(target).scheme else "surface"
            return kind, target
        if not isinstance(target, dict):
            raise ServerError("invalid_argument", "target must be a URL/surface string or a one-key object")
        meaningful = [(key, value) for key, value in target.items() if key != "reload" and value not in (None, "")]
        if len(meaningful) != 1 or meaningful[0][0] not in {"url", "surface", "app", "document", "window", "menu"}:
            raise ServerError("invalid_argument", "target must contain exactly one of url, surface, app, document, window or menu")
        return str(meaningful[0][0]), str(meaningful[0][1])

    def _open_target(self, target: Any, disposition: str = "current") -> dict[str, Any]:
        def impl():
            kind, value = self._target_parts(target)
            if kind == "url" and urlparse(value).scheme not in self.allowed_schemes:
                raise ServerError("navigation_refused", f"only these URL schemes are exposed by default: {sorted(self.allowed_schemes)}")
            capability = {"url": "open_url", "surface": "open_surface"}.get(kind, f"open_{kind}")
            if kind == "surface" and value in self.states:
                adapter = self.adapters[self.states[value].adapter]
            else:
                candidates = [adapter for adapter in self.adapters.values() if adapter.capabilities.get(capability)]
                if not candidates:
                    raise ServerError("unsupported", f"no adapter can open {kind} targets")
                adapter = candidates[0]
            if hasattr(adapter, "open_target"):
                sid = adapter.open_target(kind, value, disposition)  # type: ignore[attr-defined]
            elif kind in {"url", "surface"}:
                sid = adapter.open(value, disposition)
            else:
                raise ServerError("unsupported", f"adapter {adapter.name} cannot open {kind} targets")
            self._sync_surfaces()
            state = self._state(sid)
            view = self.views.observe_data(state, self._adapter(state), "", "auto", None, 400, None)
            surface_info = next((item for item in self._sync_surfaces() if item["id"] == sid), {"id": sid})
            page = state.page
            destination = {"title": page.title if page else surface_info.get("title", ""), "url": page.url if page else surface_info.get("url", "")}
            if page is not None:
                destination.update(self._arrival_location(state, page, navigation_edges(page, state)))
                if headers := receipt_headers(next(iter(page.collections), None)):
                    destination["headers"] = headers
            return self._envelope(sid, state.revision, "open", {"surface": surface_info, "destination": destination, "view": view})

        return self._call("", impl)

    # ---- observe/find -----------------------------------------------------------------

    def observe(self, surface: str, goal: str = "", view: str = "auto", root: str | None = None, budget: int = 400, next: str | None = None) -> dict[str, Any]:
        def impl():
            state = self._state(surface)
            data = self.views.observe_data(state, self._adapter(state), goal, view, root, budget, next)
            return self._envelope(surface, state.revision, "observe", data)

        return self._call(surface, impl)

    def find(self, surface: str | None, subgoal: str, root: str | None = None, k: int = 5) -> dict[str, Any]:
        def impl():
            target_surface = surface
            if target_surface in (None, "", "current", "active") and isinstance(root, str):
                if SHORT_UIA_REF_RE.fullmatch(root):
                    target_surface = self._uia_ref_registry.surface_for_ref(root)
                elif REF_RE.fullmatch(root):
                    ref_surface = parse_ref(root)[0]
                    known = self.states.get(ref_surface)
                    if ref_surface.startswith("uia-") or (known is not None and known.adapter == "uia"):
                        target_surface = ref_surface
            state = self._state(target_surface) if target_surface not in (None, "", "current", "active") else self._resolve_surface(None, read_only=True)
            find_root = root
            if state.adapter == "uia" and isinstance(find_root, str) and SHORT_UIA_REF_RE.fullmatch(find_root):
                self._extract(state)
                _, _, node = validate_ref(
                    state, self._adapter(state), find_root, lambda stale: self._stale_recovery(state, stale),
                )
                find_root = make_ref(state.id, state.revision, node)
            data = self.finder.find_data(state, self._adapter(state), subgoal, find_root, k)
            if state.adapter == "uia":
                data = compact_uia_data(data)
                results = data.get("results") if isinstance(data, dict) else None
                if isinstance(results, list):
                    for item in results:
                        if not isinstance(item, dict):
                            continue
                        label = str(item.get("label") or "")
                        parts = [part.strip() for part in str(item.get("parent") or "").split(" · ") if part.strip()]
                        window_title = str(getattr(state.page, "title", "") or "").strip().casefold()
                        while parts and window_title and parts[0].casefold() == window_title:
                            parts.pop(0)
                        folded = [part.casefold() for part in parts]
                        context_root = next((index for index, part in enumerate(folded) if "context" in part or "popup" in part), None)
                        bar_root = next((index for index, part in enumerate(folded) if "menubar" in part or "menu bar" in part), None)
                        if item.get("role") != "menuitem" and context_root is None and bar_root is None:
                            continue
                        if bar_root is not None:
                            path = [*parts[bar_root + 1:], label]
                            if path:
                                data["next_call"] = {"tool": "act", "arguments": {"action": {"op": "menu", "path": path}}}
                                break
                        context_ref = self._last_context_menu_ref.get(state.id)
                        if context_root is not None or (item.get("role") == "menuitem" and context_ref):
                            menu_parts = parts[context_root + 1:] if context_root is not None else parts
                            path = [*menu_parts, label]
                            ref = context_ref
                            if ref and path:
                                data["next_call"] = {"tool": "act", "arguments": {"action": {"op": "context_menu", "ref": ref, "path": path}}}
                                break
            return self._envelope(state.id, state.revision, "find", data)

        return self._call(surface or "", impl)

    # ---- visual reads -----------------------------------------------------------------

    def _visual_target(self, surface: str | None, ref: str | None, capability: str, platform: str | None = None):
        """Resolve one surface plus optional ref crop target for a visual read.

        Reads never use the action ref validation: cropping a disabled or otherwise non-actionable element
        is legitimate. The ref must still be a live member of the current committed revision.
        """
        ref_surface = None
        node = None
        if ref:
            ref_text = str(ref)
            if SHORT_UIA_REF_RE.fullmatch(ref_text):
                ref_surface, node, _old_element = self._uia_ref_registry.resolve(ref_text)
                ref_revision = None
            elif COMPACT_REF_RE.fullmatch(ref_text) and not REF_RE.fullmatch(ref_text):
                explicit = str(surface) if surface not in (None, "current", "active") else None
                if explicit:
                    ref_text = expand_ref(ref_text, explicit)
                else:
                    resolved = self._resolve_surface(surface, read_only=True)
                    ref_text = expand_ref(ref_text, resolved.id)
                ref_surface, ref_revision, node = parse_ref(ref_text)
            else:
                ref_surface, ref_revision, node = parse_ref(ref_text)
        else:
            ref_revision = None
        surface_hint = None if surface in (None, "", "current", "active") else str(surface)
        if surface_hint and ref_surface and surface_hint != ref_surface:
            raise ServerError("wrong_surface", f"reference {ref!r} belongs to {ref_surface}, not {surface_hint}")
        validated_platform = self._validate_platform(platform)
        if ref_surface and validated_platform is not None:
            self._validate_state_platform(self._state(ref_surface), validated_platform, ref=str(ref))
        state = self._resolve_surface(surface_hint or ref_surface, read_only=True, attach_frontmost=True, platform=platform)
        if ref_surface and state.id != ref_surface:
            raise ServerError("wrong_surface", f"reference {ref!r} belongs to {ref_surface}, not {state.id}")
        self._validate_state_platform(state, validated_platform, ref=str(ref) if ref else None)
        adapter = self._adapter(state)
        if not adapter.capabilities.get(capability):
            raise ServerError("unsupported", f"adapter {adapter.name} does not implement {capability}")
        if node is not None or ref:
            # A cropped capture must resolve its element against the live tree. A full-window capture
            # needs no extraction at all: the coordinate frame comes from the capture itself, and every
            # action already re-extracts for its own validation, so skipping here is what keeps a
            # screenshot after an action priced as a screenshot rather than as a full tree walk.
            self._extract(state)
        if ref:
            if SHORT_UIA_REF_RE.fullmatch(str(ref)):
                element, _resolution, node = validate_ref(
                    state, adapter, str(ref), lambda stale: self._stale_recovery(state, stale),
                )
                node = element.node_id
            else:
                ref = expand_ref(str(ref), state.id)
                if ref_revision != state.revision or str(ref) not in state.refs:
                    raise ServerError(
                        "stale_ref",
                        f"reference {ref!r} is not part of the current revision {state.revision}",
                        {"action": "capture a fresh snapshot and use a fresh ref"},
                    )
        return state, adapter, node

    @staticmethod
    def _uia_action_image_frame(frame: dict[str, Any], image_size: list[Any], image_scale: list[Any]) -> dict[str, Any]:
        """Keep the delivered UIA image's pixel mapping private for the matching revision's action."""
        return {
            **frame,
            "_action_image_coordinates": True,
            "_action_image_size": list(image_size),
            "_action_image_scale": list(image_scale),
        }

    def _capture_visual(self, state: SurfaceState, adapter: SurfaceAdapter, node: str | None) -> tuple[bytes, dict[str, Any]]:
        """Capture one full viewport/window or ref crop, burning prior coordinate authority first."""
        # Invalidate any previous coordinate token before attempting the next capture, including crops:
        # a crop after a full capture at the same revision must not retain coordinate authority.
        state.image_revision = None
        state.image_frame = None
        if isinstance(adapter, DesktopAdapter):
            return adapter.screenshot(state.id, node)
        png, frame = adapter.screenshot(state.id)
        if node is None:
            return png, frame
        element = next((item for item in (state.page.elements if state.page else []) if item.node_id == node), None)
        if element is None or len(element.abs_box) != 4:
            raise ServerError("stale_ref", "the crop target is not part of the current extraction")
        scroll = frame.get("scroll") if isinstance(frame.get("scroll"), list) and len(frame["scroll"]) == 2 else [0.0, 0.0]
        crop = [
            float(element.abs_box[0]) - float(scroll[0]),
            float(element.abs_box[1]) - float(scroll[1]),
            float(element.abs_box[2]),
            float(element.abs_box[3]),
        ]
        return crop_viewport_png(png, frame, crop)

    def screenshot(self, surface: str | None = None, ref: str | None = None, inline: bool = False, platform: str | None = None) -> dict[str, Any]:
        def impl():
            state, adapter, node = self._visual_target(surface, ref, "screenshot", platform)
            full_window = node is None
            png, frame = self._capture_visual(state, adapter, node)
            if isinstance(adapter, DesktopAdapter):
                data = desktop_image_data(adapter, png, frame, inline=bool(inline))
            else:
                data = {
                    "view": "image",
                    "mime_type": "image/png",
                    "image_base64": base64.b64encode(png).decode("ascii"),
                    "coordinate_frame": frame,
                }
            data["revision"] = state.revision
            if isinstance(adapter, DesktopAdapter) and (full_window or state.adapter == "uia"):
                state.image_revision = state.revision
                if state.adapter == "uia":
                    state.image_frame = self._uia_action_image_frame(
                        frame, frame.get("image_size") or [0, 0], frame.get("backing_scale") or [1, 1]
                    )
                else:
                    state.image_frame = frame
            return self._envelope(state.id, state.revision, "screenshot", data)

        arguments = {"surface": surface, "ref": ref, "inline": inline}
        if platform is not None:
            arguments["platform"] = platform
        return self._call(str(surface or ""), impl, tool="screenshot", arguments=arguments)

    def screenshot_image(self, surface: str | None = None, ref: str | None = None, max_side: int = 1280, platform: str | None = None):
        """Capture and compress one visual read for MCP ImageContent.

        Success returns `(envelope, image_bytes, mime_type)`; failure returns the ordinary error envelope.
        The coordinate token is minted only after compression succeeds, so it always denotes an image the
        client actually received.
        """
        def impl():
            validate_mcp_max_side(max_side)
            state, adapter, node = self._visual_target(surface, ref, "screenshot", platform)
            full_window = node is None
            png, frame = self._capture_visual(state, adapter, node)
            image, mime_type, visual = prepare_mcp_image(png, frame, max_side=max_side)
            coordinate_frame = visual["coordinate_frame"]
            public_frame = dict(coordinate_frame)
            public_frame.pop("image_size", None)
            units = coordinate_frame.get("units", "viewport units")
            if not isinstance(adapter, DesktopAdapter):
                coordinate_use = "visual read only; act with refs"
            elif not self.safety_policy.allow_desktop_click_at:
                coordinate_use = "visual read only; desktop click_at is disabled by policy"
            elif state.adapter == "uia":
                coordinate_use = "click_at coordinates use delivered image pixels; scale and crop offset map them to the window"
            elif not full_window:
                coordinate_use = "cropped element read; does not authorize click_at (take a full screenshot for click_at)"
            else:
                coordinate_use = f"click_at/drag use {units} within coordinate_frame.viewport; divide image pixels by image.scale"
            data = {
                "view": "image",
                "revision": state.revision,
                "coordinate_frame": public_frame,
                "image": visual["image"],
                "coordinate_use": coordinate_use,
            }
            if state.adapter == "uia":
                # The frame block is ~400 chars of identical metadata on every screenshot of an
                # unchanged window — the second-largest per-shot cost after the image itself. Emit it
                # in full once per distinct value per surface, then reference it; the facts remain one
                # result back in the same conversation.
                frames = getattr(self, "_shot_frame_cache", None)
                if frames is None:
                    frames = self._shot_frame_cache = {}
                key = json.dumps(public_frame, sort_keys=True, default=str)
                if frames.get(state.id) == key:
                    data["coordinate_frame"] = "unchanged since previous screenshot of this surface"
                else:
                    frames[state.id] = key
            if isinstance(adapter, DesktopAdapter) and (full_window or state.adapter == "uia"):
                state.image_revision = state.revision
                if state.adapter == "uia":
                    state.image_frame = self._uia_action_image_frame(
                        coordinate_frame, visual["image"]["size"], visual["image"]["scale"]
                    )
                else:
                    state.image_frame = coordinate_frame
            # Screenshot-cycle governor: repeated full visual reads of a surface whose committed
            # revision never advanced are the verify-screenshot loop in its purest form — each one
            # costs a full model turn plus permanent image tokens and changes nothing. Count shots
            # shots since the last visible change and steer hard on the second consecutive one.
            if isinstance(adapter, DesktopAdapter) and full_window:
                shots = getattr(self, "_shot_cycles", None)
                if shots is None:
                    shots = self._shot_cycles = {}
                last_revision, count = shots.get(state.id, (None, 0))
                count = count + 1 if last_revision == state.revision else 1
                shots[state.id] = (state.revision, count)
                if count >= 2:
                    data["no_progress"] = {
                        "count": count,
                        "warning": f"{count} consecutive screenshots of this surface show no intervening state change. Re-reading pixels does not advance the task — act on the refs you already have, change strategy fundamentally, or declare the task blocked.",
                    }
            return self._envelope(state.id, state.revision, "screenshot", data), image, mime_type

        arguments = {"surface": surface, "ref": ref, "max_side": max_side}
        if platform is not None:
            arguments["platform"] = platform
        return self._call(
            str(surface or ""), impl, tool="screenshot",
            arguments=arguments,
        )

    def ocr(self, surface: str | None = None, ref: str | None = None, platform: str | None = None) -> dict[str, Any]:
        def impl():
            state, adapter, node = self._visual_target(surface, ref, "ocr", platform)
            if not isinstance(adapter, DesktopAdapter):
                raise ServerError("unsupported", f"adapter {adapter.name} does not implement ocr")
            # OCR performs its own capture. Treat a full-window OCR read exactly like the screenshot whose
            # coordinates it returns; a crop still never authorizes coordinates.
            state.image_revision = None
            state.image_frame = None
            data = adapter.ocr(state.id, node)
            frame = data.get("coordinate_frame") if isinstance(data, dict) else None
            if node is None and isinstance(frame, dict) and frame.get("scope") == "window":
                state.image_revision = state.revision
                state.image_frame = frame
            if state.adapter == "uia":
                data = compact_uia_ocr(data)
            return self._envelope(state.id, state.revision, "ocr", data)

        arguments = {"surface": surface, "ref": ref}
        if platform is not None:
            arguments["platform"] = platform
        return self._call(str(surface or ""), impl, tool="ocr", arguments=arguments)

    # ---- actions ----------------------------------------------------------------------

    @staticmethod
    def _undispatched_error(exc: ServerError) -> ServerError:
        recovery = dict(exc.recovery) if isinstance(exc.recovery, dict) else ({"detail": exc.recovery} if exc.recovery else {})
        recovery["dispatched"] = False
        return ServerError(exc.code, exc.detail, recovery)

    @staticmethod
    def _validation_failure_key(surface: str, revision: int, action: dict[str, Any]) -> tuple[str, int, str]:
        identity = json.dumps(action, sort_keys=True, default=str)
        return surface, revision, f"validation:{identity}"

    def _repeat_failure_alternative(self, surface: str, action: dict[str, Any], exc: ServerError) -> str:
        """The one concrete alternative route for a twice-repeated validation failure, named with the
        target's own label where the server knows it. Generic 're-snapshot' advice is what produced the
        improvisation cascades in the long-run spirals: agents cycling context_menu/select_option/fill
        on one target because the receipt never said which single route to take."""
        op = str(action.get("op") or "").casefold()
        label = ""
        ref = action.get("ref")
        state = self.states.get(surface)
        if isinstance(ref, str) and state is not None:
            identity = state.ref_identities.get(ref) or {}
            label = str(identity.get("label") or identity.get("text") or "").strip()
        finder = f"find(text='{label}')" if label else "find(text='<the control label>')"
        if exc.code == "stale_ref":
            return f"the window was likely recreated: call {finder} and act on the fresh ref it returns — no snapshot needed first"
        if exc.code in {"unavailable", "surface_closed"}:
            return f"the window closed or was recreated: call {finder}, which binds the live window, and use refs from that result"
        if exc.code == "invalid_argument" and op in {"click_at", "drag"}:
            return "coordinate authority does not survive window changes: click the control by ref instead of click_at"
        if exc.code == "stale_revision":
            return f"drop revision pinning: call {finder} and act on its ref in the same call"
        if exc.code in {"ambiguous_surface", "wrong_surface"}:
            return "name the window explicitly: pass surface=<id> from the surfaces list on the act call"
        return ""

    def _record_validation_failure(self, surface: str, revision: int, action: dict[str, Any], exc: ServerError) -> ServerError:
        key = self._validation_failure_key(surface, revision, action)
        previous = self._action_failures.get(key)
        count = int((previous or {}).get("count", 0)) + 1
        self._action_failures[key] = {"code": exc.code, "count": count}
        if count < 2 or not previous or previous.get("code") != exc.code:
            return exc
        recovery = dict(exc.recovery) if isinstance(exc.recovery, dict) else {}
        alternative = self._repeat_failure_alternative(surface, action, exc)
        state = self.states.get(surface)
        if not alternative and state is not None and state.adapter == "ax":
            base_action = str(recovery.get("action") or "change strategy or report the step blocked")
            alternative = f"{base_action}; the same validated action has already failed without dispatch, so do not retry it unchanged"
        if not alternative:
            alternative = "do not retry this action unchanged; use a different route or report the step blocked"
        recovery.update({
            "repeated_failure": True,
            "failure_count": count,
            "action": alternative,
        })
        return ServerError(exc.code, exc.detail, recovery)

    def _refresh_action_page(self, state: SurfaceState, adapter: SurfaceAdapter) -> Page:
        """Extract the immediate pre-dispatch state without treating change itself as proof of target loss."""
        candidate = adapter.extract(state.id)
        commit_page(state, candidate)
        return candidate

    @staticmethod
    def _validate_revision_type(revision: int) -> None:
        if isinstance(revision, bool) or not isinstance(revision, int):
            raise ServerError("invalid_argument", "revision must be the integer revision returned by observe/find")

    @staticmethod
    def _validate_committed_revision(revision: int, state: SurfaceState) -> None:
        # A revision newer than anything the server has committed can never be a valid snapshot receipt.
        # Older revisions may still act when their embedded ref proves exact target identity and re-resolves.
        if revision > state.revision:
            raise ServerError(
                "stale_revision",
                f"revision {revision} is not a committed surface revision; current revision is {state.revision}",
                {"action": "re-observe or find the target and use the fresh revision", "dispatched": False},
            )

    def _dead_surface_rebind(self, ref: str) -> dict[str, Any] | None:
        """Cross-surface ref survival for recreated windows (round 23).

        Content-digest node ids are deterministic across extractions, so a ref minted on a window
        that has since been recreated still names its logical control — but only if we can prove
        where it went. Rebind only when every guard holds: the ref's surface is gone from the live
        scan, exactly one live surface shares the dead window's title family (exact title equality),
        and the digest resolves to exactly one element there. Anything less stays the honest error:
        rebinding to the wrong window is far worse than a stale_ref.
        """
        try:
            if SHORT_UIA_REF_RE.fullmatch(str(ref)):
                surface_id, node, _stale = self._uia_ref_registry.resolve(str(ref))
            else:
                surface_id, _revision, node = parse_ref(ref)
        except ServerError:
            return None
        if not surface_id or not str(node).startswith("uia-h"):
            return None
        adapters = [a for a in (self.adapters or {}).values() if getattr(a, "name", "") == "uia"]
        if not adapters:
            return None
        adapter = adapters[0]
        live = getattr(self, "_rebind_live_scan", None)
        if live is None:
            try:
                live = adapter.surfaces()
            except Exception:
                return None
        live_ids = {str(item.get("id")) for item in live}
        if surface_id in live_ids:
            # The scan may be the batch-start cache: a window recreated mid-batch is dead in reality
            # but alive in the cache, which is exactly the case rebinding exists for. Refresh once
            # before concluding the surface is genuinely alive.
            try:
                fresh = adapter.surfaces()
            except Exception:
                fresh = None
            if fresh is not None:
                live = fresh
                self._rebind_live_scan = fresh
                live_ids = {str(item.get("id")) for item in live}
        if surface_id in live_ids:
            return None  # surface is verifiably alive; ordinary validation governs
        dead_state = self.states.get(surface_id)
        dead_title = ""
        if dead_state is not None and dead_state.page is not None:
            dead_title = str(dead_state.page.title or "")
        if not dead_title:
            try:
                dead_title = str(adapter._surfaces.get(surface_id, {}).get("title") or "")
            except Exception:
                dead_title = ""
        if not dead_title:
            return None
        dead_proc = getattr(self, "_surface_process_index", {}).get(surface_id) or {}
        candidates = []
        for item in live:
            if str(item.get("title") or "") != dead_title:
                continue
            # Process-image guard: never rebind into another app's same-titled window. Same PID is
            # decisive (the process simply recreated its window); otherwise the exe image name must
            # match. When the dead window's process record is unknown there is nothing safe to
            # compare — fail closed.
            if dead_proc:
                dead_pid = str(dead_proc.get("pid") or "")
                item_pid = str(item.get("pid") or item.get("app") or "")
                dead_exe = str(dead_proc.get("exe_base") or "").casefold()
                item_exe = str(item.get("exe_base") or "").casefold()
                if dead_pid and item_pid and dead_pid == item_pid:
                    candidates.append(item)
                    continue
                if dead_exe and item_exe and dead_exe == item_exe:
                    candidates.append(item)
                    continue
                continue
            # No process record for the dead window: nothing safe to compare, fail closed.
            continue
        if len(candidates) != 1:
            return None  # zero or several lookalike windows: never guess
        candidate_id = str(candidates[0]["id"])
        new_state = self.states.get(candidate_id)
        if new_state is None:
            try:
                self._sync_surfaces()
                new_state = self.states.get(candidate_id)
            except Exception:
                new_state = None
        if new_state is None:
            return None
        page = new_state.page
        if page is None or not getattr(page, "elements", None):
            try:
                page = self._extract(new_state)
            except Exception:
                return None
        matches = [element for element in page.elements if element.node_id == node]
        if len(matches) != 1:
            return None  # digest missing or ambiguous on the new window: keep the error
        return {"surface": candidate_id, "from": surface_id, "node": node}

    def _resolve_action_target(
        self,
        state: SurfaceState,
        adapter: SurfaceAdapter,
        before_page: Page,
        spec: dict[str, Any],
        *,
        strict_refs: bool = False,
    ) -> tuple[dict[str, Any], str | None, dict[str, Any] | None]:
        node = None
        resolution = None
        if spec["op"] == "fill":
            resolved_fields = resolve_fill_fields(
                state,
                before_page,
                adapter,
                spec["fields"],
                lambda stale: self._stale_recovery(state, stale),
                strict=strict_refs,
            )
            spec = dict(spec)
            spec["fields"] = resolved_fields
        elif spec.get("ref"):
            if state.adapter == "uia" and str(spec.get("ref")) == state.id:
                raise ServerError(
                    "invalid_ref", "a surface id is not an element ref",
                    {"next_call": {"tool": "snapshot", "arguments": {"surface": state.id}}},
                )
            try:
                target_element, resolution, node = validate_ref(
                    state,
                    adapter,
                    str(spec["ref"]),
                    lambda stale: self._stale_recovery(state, stale),
                    strict=strict_refs,
                )
            except ServerError as exc:
                waited = (
                    self._ax_wait_until_enabled(state, adapter, spec, strict_refs)
                    if state.adapter == "ax" and exc.code == "disabled" else None
                )
                if waited is not None:
                    target_element, resolution, node = waited
                elif state.adapter != "uia" or exc.code not in {"stale_ref", "stale_revision"}:
                    raise
                else:
                    target_element, resolution, node = self._uia_rebind_ref(state, adapter, spec, exc)
            if resolution.get("re_resolved"):
                spec = dict(spec)
                spec["ref"] = ref_for_element(state, target_element)
                spec["re_resolved"] = True
            if spec.get("op") == "drag" and spec.get("to_ref"):
                _drop_element, _drop_resolution, drop_node = validate_ref(
                    state,
                    adapter,
                    str(spec["to_ref"]),
                    lambda stale: self._stale_recovery(state, stale),
                    strict=strict_refs,
                )
                spec = dict(spec)
                spec["_to_node_id"] = drop_node
        elif spec["op"] in REF_ACTION_KEYS and not (spec["op"] == "type" and isinstance(adapter, DesktopAdapter)):
            if state.adapter == "uia" and spec["op"] == "expand":
                label = str(spec.get("name") or spec.get("label") or spec.get("text") or "").strip()
                if label:
                    raise ServerError(
                        "invalid_argument", "expand requires a current element ref",
                        {"next_call": {"tool": "find", "arguments": {"surface": state.id, "subgoal": label}}},
                    )
            raise ServerError("invalid_argument", f"{spec['op']} requires a ref")
        return spec, node, resolution

    def _uia_rebind_ref(self, state: SurfaceState, adapter: SurfaceAdapter, spec: dict[str, Any], exc: ServerError):
        # UIA traversal ids may move after a rebuild. Rebinding requires the strict,
        # non-fuzzy identity path, which already fails closed unless exactly one live node matches.
        target_element, resolution, node = validate_ref(
            state,
            adapter,
            str(spec["ref"]),
            lambda stale: self._stale_recovery(state, stale),
            strict=False,
        )
        if resolution.get("identity_match") != "exact_role_label_context":
            raise exc
        return target_element, resolution, node

    def _ax_wait_until_enabled(self, state: SurfaceState, adapter: SurfaceAdapter, spec: dict[str, Any], strict_refs: bool):
        """Bounded wait for a disabled button inside a sheet or dialog to become enabled, or None.

        Progress sheets (Disk Utility "Creating image… Done") keep their confirm button disabled until the
        work finishes; failing at once made agents poll with click/screenshot/find loops. Only an explicit
        click on a button in the active region (a sheet, dialog or popover) waits; anything else fails at once.
        """
        if spec.get("op") != "click" or state.page is None:
            return None
        try:
            _surface, _revision, node = parse_ref(str(spec["ref"]), state)
        except ServerError:
            return None
        element = next((item for item in state.page.elements if item.node_id == node), None)
        if element is None or element.role != "button" or not element.active_region:
            return None
        deadline = time.monotonic() + AX_DISABLED_WAIT_SECONDS
        while time.monotonic() < deadline:
            time.sleep(AX_DISABLED_POLL_SECONDS)
            try:
                commit_page(state, adapter.extract(state.id))
            except AdapterError:
                return None
            try:
                return validate_ref(
                    state, adapter, str(spec["ref"]),
                    lambda stale: self._stale_recovery(state, stale), strict=False,
                )
            except ServerError as exc:
                if exc.code != "disabled":
                    return None
        return None

    def _uia_ref_label(self, state: SurfaceState, ref: Any) -> str:
        if not isinstance(ref, str) or not ref:
            return ""
        node = None
        if SHORT_UIA_REF_RE.fullmatch(ref):
            try:
                ref_surface, node, identity = self._uia_ref_registry.resolve(ref)
                if ref_surface != state.id:
                    return ""
                if identity is not None and identity[1].strip():
                    return identity[1].strip()[:120]
            except ServerError:
                return ""
        else:
            try:
                ref_surface, _revision, node = parse_ref(ref)
                if ref_surface != state.id:
                    return ""
            except ValueError:
                return ""
        page = state.page
        if page is None:
            return ""
        element = next((item for item in page.elements if item.node_id == node), None)
        return str(element.text or "").strip()[:120] if element is not None else ""

    @staticmethod
    def _validate_click_at(state: SurfaceState, revision: int, spec: dict[str, Any], *, in_batch: bool = False) -> None:
        if state.revision != revision:
            recovery = {"action": "capture a fresh image and click within that revision"}
            if state.adapter == "uia":
                recovery["corrected_call"] = {"tool": "snapshot", "arguments": {"surface": state.id}}
            raise ServerError(
                "stale_revision",
                f"revision {revision} is stale; current revision is {state.revision}",
                recovery,
            )
        if state.image_revision != revision:
            recovery = {"action": "capture a fresh image and click within that revision"}
            if state.adapter == "uia":
                recovery["corrected_call"] = {"tool": "snapshot", "arguments": {"surface": state.id}}
            raise ServerError(
                "unsupported",
                "coordinate actions require the revision returned by a full image capture",
                recovery,
            )
        frame = state.image_frame or {}
        if state.adapter == "uia" and frame.get("_action_image_coordinates") is True:
            try:
                coordinate_target({**spec, "_coordinate_frame": frame})
            except AdapterError as exc:
                raise ServerError(exc.code, exc.detail, {"action": "choose coordinates inside the captured viewport"}) from exc
            # UIA pixel frames serve several clicks: every later click_at revalidates the captured
            # HWND, process and window rectangle (screenshot_frame_unchanged) before the pixels count.
            return
        viewport = frame.get("viewport") or []
        if not isinstance(viewport, list) or len(viewport) != 2 or any(isinstance(item, bool) for item in viewport):
            raise ServerError("invalid_bounds", "the image coordinate frame has no valid positive viewport")
        try:
            viewport_width, viewport_height = float(viewport[0]), float(viewport[1])
        except (TypeError, ValueError, OverflowError) as exc:
            raise ServerError("invalid_bounds", "the image coordinate frame has no valid positive viewport") from exc
        if not math.isfinite(viewport_width) or not math.isfinite(viewport_height) or viewport_width <= 0 or viewport_height <= 0:
            raise ServerError("invalid_bounds", "the image coordinate frame has no valid positive viewport")
        keys = ("x", "y") if spec.get("op") != "drag" else ("x", "y", "to_x", "to_y")
        try:
            points = [(key, float(spec[key])) for key in keys]
        except (TypeError, ValueError, OverflowError) as exc:
            raise ServerError("invalid_bounds", f"{spec.get('op', 'click_at')} coordinates must be finite numbers") from exc
        if any(not math.isfinite(value) for _key, value in points):
            raise ServerError("invalid_bounds", f"{spec.get('op', 'click_at')} coordinates must be finite numbers")
        for key, value in points:
            horizontal = key in {"x", "to_x"}
            inside = 0 <= value < (viewport_width if horizontal else viewport_height)
            if not inside:
                raise ServerError(
                    "invalid_bounds",
                    f"coordinates ({key}={value:g}) are outside the image viewport {viewport}",
                    {"action": "capture a fresh image and choose coordinates inside its viewport"},
                )
        # One coordinate attempt per full image, whether adapter validation or dispatch later fails —
        # except inside an act batch, where the frame survives across the batch's coordinate steps
        # (each still re-proves foreground and unchanged bounds at dispatch) and is revoked at batch end.
        if not in_batch:
            state.image_frame = None
            state.image_revision = None

    def _validate_desktop_click_at(self, state: SurfaceState, revision: int, spec: dict[str, Any], *, in_batch: bool = False) -> None:
        """Coordinate token: policy, current revision, live frame identity/bounds, then geometry."""
        if not self.safety_policy.allow_desktop_click_at:
            raise ServerError("risky_action", f"desktop {spec.get('op', 'click_at')} is disabled by policy")
        if state.revision != revision:
            recovery = {"action": "capture a fresh image and use its current revision"}
            if state.adapter == "uia":
                recovery["corrected_call"] = {"tool": "snapshot", "arguments": {"surface": state.id}}
            raise ServerError(
                "stale_revision",
                f"revision {revision} is stale; current revision is {state.revision}",
                recovery,
            )
        frame = state.image_frame or {}
        valid_frame = frame.get("scope") == "window" or (
            state.adapter == "uia" and frame.get("scope") == "element"
            and frame.get("_action_image_coordinates") is True
        )
        if not valid_frame:
            if state.adapter == "uia":
                recovery = {
                    "action": "re-observe and act on a fresh ref",
                    "corrected_call": {"tool": "snapshot", "arguments": {"surface": state.id}},
                }
                detail = "desktop click_at requires a current screenshot coordinate frame"
            else:
                recovery = {"action": "capture a full-window screenshot and click within that revision"}
                detail = "desktop click_at requires the coordinate frame of a full-window screenshot; cropped reads never authorize coordinates"
            raise ServerError(
                "invalid_argument",
                detail,
                recovery,
            )
        if state.adapter == "uia" and state.image_revision != revision:
            same_window = getattr(self._adapter(state), "screenshot_frame_unchanged", None)
            if not callable(same_window) or not same_window(state.id, frame):
                raise ServerError(
                    "unsupported",
                    "desktop click_at requires a current screenshot coordinate frame",
                    {"action": "take a fresh screenshot", "corrected_call": {"tool": "snapshot", "arguments": {"surface": state.id}}},
                )
            # A later tree revision does not invalidate pixels when the captured window geometry
            # and identity are unchanged. Reuse the one-shot frame for this validation only.
            state.image_revision = revision
        if spec.get("app") or spec.get("target_app"):
            raise ServerError("invalid_argument", f"{spec.get('op', 'click_at')} does not accept app overrides; act on the captured window's own surface")
        self._validate_click_at(state, revision, spec, in_batch=in_batch)
        spec["_coordinate_frame"] = dict(frame)

    def _validate_action_target(self, spec: dict[str, Any], resolution: dict[str, Any] | None) -> None:
        if spec["op"] == "click" and resolution is not None:
            href = str(resolution.get("href") or "")
            scheme = urlparse(href).scheme
            if href and scheme and scheme not in self.allowed_schemes:
                raise ServerError("navigation_refused", f"target navigates to disallowed scheme {scheme!r}")

    def _remember_action_secrets(
        self,
        state: SurfaceState,
        adapter: SurfaceAdapter,
        spec: dict[str, Any],
        resolution: dict[str, Any] | None,
    ) -> None:
        if spec["op"] == "type" and resolution is not None and resolution.get("password"):
            self.safety.remember(str(spec.get("text", "")))
        if spec["op"] == "fill":
            for item in spec["fields"]:
                if item.get("op") == "type":
                    target_resolution = adapter.resolve(state.id, item["node_id"])
                    if target_resolution and target_resolution.get("password"):
                        self.safety.remember(str(item.get("text", "")))

    @staticmethod
    def _cached_action_node(
        state: SurfaceState,
        adapter: SurfaceAdapter,
        spec: dict[str, Any],
        revision: int,
        strict_refs: bool = False,
    ) -> str | None:
        """Return the node whose native cached-element validation can replace a pre-action full extraction.

        This fast path is deliberately narrow: one explicit ref, the exact committed revision, and a live
        AX cache generation exported by the same snapshot. Anything else uses the conservative extraction path.
        Batch execution relaxes revision equality: mid-batch refs legitimately carry the batch-start revision
        while earlier steps have already advanced the committed revision, and the native element validation
        remains the correctness gate either way.
        """
        if spec.get("op") == "fill" or not isinstance(spec.get("ref"), str):
            return None
        ref = str(spec["ref"])
        try:
            _surface, ref_revision, node = parse_ref(ref, state)
        except ServerError:
            return None
        batch_ok = strict_refs and revision <= state.revision and ref_revision == revision
        revision_ok = ref_revision == revision == state.revision or batch_ok
        if not revision_ok:
            return None
        # Mid-batch the committed refs table has moved to newer revisions, so genuinely issued
        # batch-start refs only survive in the history; both tables prove issuance.
        ref = expand_ref(str(ref), state.id)
        if ref not in state.refs and ref not in state.ref_history:
            return None
        available = getattr(adapter, "cached_action_available", None)
        if callable(available) and available(state.id, node):
            return node
        return None

    def _prepare_action(
        self,
        surface: str,
        revision: int,
        action: dict[str, Any],
        *,
        strict_refs: bool = False,
        window_identity: tuple[str, str] | None = None,
        use_cache: bool = True,
        in_batch: bool = False,
    ):
        state = self._state(surface)
        adapter = self._adapter(state)
        spec = normalise_action(action, allow_focused_type=isinstance(adapter, DesktopAdapter))
        self._validate_revision_type(revision)
        # Coordinate validation runs before the generic capability check so a policy-disabled
        # click_at reports risky_action rather than a bare unsupported. It must also run before any
        # pre-dispatch extraction: extraction commits a new revision, which would invalidate the very
        # screenshot revision the one-shot coordinate token authorizes. Coordinate targeting resolves
        # against the captured frame rather than fresh structure, so nothing is lost by validating early.
        # A ref-to-ref drag carries no coordinates: its endpoints are element refs validated like any
        # other ref, so it neither needs nor consumes a screenshot coordinate token.
        ref_drag = spec["op"] == "drag" and bool(spec.get("to_ref")) and "x" not in spec
        desktop_click_at = spec["op"] in {"click_at", "drag"} and isinstance(adapter, DesktopAdapter) and not ref_drag
        if spec["op"] in {"click_at", "drag"} and not isinstance(adapter, DesktopAdapter):
            raise ServerError("unsupported", spec["op"] + " is desktop-only; use a ref from snapshot/find")
        if desktop_click_at:
            self._validate_desktop_click_at(state, revision, spec, in_batch=in_batch)
        cached_node = self._cached_action_node(state, adapter, spec, revision, strict_refs=strict_refs) if use_cache else None
        refless_fast = (
            use_cache
            and cached_node is None
            and isinstance(adapter, DesktopAdapter)
            and state.page is not None
            and not isinstance(spec.get("ref"), str)
            and spec["op"] in {"key", "type", "scroll", "back", "wait", "focus"}
        )
        if desktop_click_at and state.page is not None:
            # Coordinate steps target pixels from the captured frame; a pre-dispatch re-walk buys no
            # targeting correctness and costs seconds on large trees.
            before_page = state.page
        elif cached_node is not None and state.page is not None:
            before_page = state.page
        elif refless_fast:
            # Refless keyboard/pointer strokes dispatch to whatever holds focus at input time regardless
            # of what a pre-extraction would observe, so a fresh tree buys no correctness — yet on large
            # Explorer/MMC trees it costs seconds per step and dominated instrumented batch latency. The
            # committed page is the post-extraction of the most recent action: exactly the state this step
            # starts from, which is what receipts need. Ref-carrying and coordinate actions keep the
            # conservative extraction because their targeting does depend on fresh structure.
            before_page = state.page
        else:
            before_page = self._refresh_action_page(state, adapter)
        # Browser batches use URL/title as a navigation guard. On uia the pinned HWND/window identity and
        # strict per-step refs are the safety boundary instead: document titles routinely gain or lose
        # modification markers after ordinary typing, so the title guard false-fires there. On other desktop
        # adapters the guard stays, but ref-less key/type steps are focus-dependent by design — they target
        # wherever focus moved, which is exactly what a legitimate title-changing edit looks like.
        if state.adapter == "uia":
            window_changed = False
        else:
            window_changed = window_identity is not None and (before_page.url, before_page.title) != window_identity
        focus_dependent = (
            isinstance(adapter, DesktopAdapter)
            and spec["op"] in {"key", "type"}
            and not spec.get("ref")
        )
        if window_changed and not focus_dependent:
            raise ServerError(
                "stale_ref",
                "the surface window changed since the batch started",
                {"action": "capture a fresh snapshot before continuing", "dispatched": False},
            )
        self._validate_committed_revision(revision, state)
        if not adapter.capabilities.get(spec["op"]):
            raise ServerError("unsupported", f"adapter {adapter.name} does not implement {spec['op']}")
        spec, node, resolution = self._resolve_action_target(state, adapter, before_page, spec, strict_refs=strict_refs)
        if state.adapter == "uia" and spec.get("op") == "click" and node:
            name_box, grid = _uia_grid_context(before_page)
            target = next((element for element in before_page.elements if element.node_id == node), None)
            if target is not None and grid is not None and target.node_id == grid.node_id and name_box is not None:
                name_ref = ref_for_element(state, name_box)
                raise ServerError(
                    "not_applied",
                    "grid center clicks cannot choose a cell; type the cell address into the Name Box, then type ref-less",
                    {"next_call": {"tool": "act", "arguments": {"action": {"op": "type", "ref": name_ref, "text": "A1", "submit": True}}}},
                )
        if isinstance(adapter, DesktopAdapter) and spec["op"] == "type" and spec.get("submit") is True:
            target = next((element for element in before_page.elements if element.node_id == node), None) if node else None
            if target is None:
                target = next((element for element in before_page.elements if element.focused and element.collection_row), None)
            if target is not None and target.collection_row and target.role in {"textbox", "searchbox"}:
                remaining_details = desktop_inline_detail_actions(state, before_page, target, self.session_context.goal)
                if remaining_details:
                    spec = dict(spec)
                    spec["submit"] = False
                    resolution = dict(resolution or {})
                    resolution["submit_deferred"] = "goal-relevant inline detail fields are still empty; fill them before committing the row"
        self._validate_action_target(spec, resolution)
        self._remember_action_secrets(state, adapter, spec, resolution)
        return state, spec, before_page, adapter, node, resolution, cached_node is not None

    @staticmethod
    def _selected_elements(state: SurfaceState, page: Page) -> list[dict[str, Any]]:
        selected = []
        for element in page.elements:
            if element.selected is True:
                selected.append({
                    "ref": ref_for_element(state, element),
                    "role": element.role,
                    "label": element.text,
                    "context": element.context,
                })
        return selected[:8]

    @staticmethod
    def _empty_collection_ref(state: SurfaceState, page: Page, collection: Collection, semantic_name: str) -> str:
        if collection.rows:
            return ""
        names = {canonical_label(collection.label), canonical_label(semantic_name)}
        names.discard("")
        if not names:
            return ""
        container_tags = {"list", "listbox", "table", "grid", "datagrid", "tree", "ul", "ol", "select"}
        matches = [
            element
            for element in page.elements
            if element.node_id
            and element.enabled is not False
            and element.in_viewport is not False
            and str(element.tag or "").casefold() in container_tags
            and canonical_label(element.text) in names
        ]
        if len(matches) != 1:
            return ""
        return ref_for_element(state, matches[0])

    @staticmethod
    def _relevant_collections(state: SurfaceState, page: Page, record_diff: dict[str, Any]) -> list[dict[str, Any]]:
        changed_ids = {
            str(entry.get("collection"))
            for entry in record_diff.get("entries", [])
            if entry.get("collection") and entry.get("type") in {"added", "changed"}
        }
        if record_diff.get("page_replaced"):
            changed_ids.update(collection.id for collection in page.collections)
        handles = {collection_id: handle for handle, collection_id in state.handles.items()}
        names = semantic_collection_names(page)
        relevant = []
        for collection in page.collections:
            if collection.id not in changed_ids:
                continue
            coverage = collection.coverage or {}
            item = {
                "handle": handles.get(collection.id, collection.id),
                "id": collection.id,
                "label": collection.label,
                "name": names.get(collection.id, collection.label),
                "kind": collection.kind,
                "state": coverage.get("state", "loaded"),
                "rows_visible": len(collection.rows),
                "total": coverage.get("total"),
                "complete": bool(coverage.get("complete", True)),
                "fields": [
                    str(column.get("label") or column.get("id") or "")
                    for column in collection.columns[:6]
                    if column.get("label") or column.get("id")
                ],
            }
            container_ref = GrounderCore._empty_collection_ref(state, page, collection, names.get(collection.id, collection.label))
            if container_ref:
                item["ref"] = container_ref
            row_indexes = list(range(min(2, len(collection.rows))))
            grew = any(
                str(entry.get("collection")) == collection.id
                and isinstance(entry.get("row_count"), dict)
                and int(entry["row_count"].get("after") or 0) > int(entry["row_count"].get("before") or 0)
                for entry in record_diff.get("entries", [])
            )
            if grew and len(collection.rows) > len(row_indexes):
                # Creation commands usually append the new row. Keep the stable first-row context and
                # expose the newly appended tail row instead of forcing a read_rows/screenshot turn.
                row_indexes.extend(range(max(len(row_indexes), len(collection.rows) - 2), len(collection.rows)))
            first_rows = collection_row_previews(state, page, collection, 2, indexes=row_indexes)
            if first_rows:
                item["first_rows"] = first_rows
            relevant.append(item)
            if len(relevant) == 3:
                break
        return relevant

    @staticmethod
    def _failure_key(state: SurfaceState, spec: dict[str, Any], node: str | None) -> tuple[str, int, str]:
        op = spec["op"]
        identity = json.dumps({key: value for key, value in spec.items() if key != "ref"}, sort_keys=True, default=str)
        return state.id, state.revision, f"{op}:{node}:{identity}"

    def _dispatch_with_failure_accounting(
        self,
        state: SurfaceState,
        adapter: SurfaceAdapter,
        spec: dict[str, Any],
        node: str | None,
        resolution: dict[str, Any] | None,
    ) -> dict[str, Any]:
        op = spec["op"]
        failure_key = self._failure_key(state, spec, node)
        # Any action that reaches dispatch invalidates prior image-coordinate authority, even if the
        # adapter then reports an unknown/failed outcome. UIA keeps the pixels so a later coordinate
        # call can revalidate the captured HWND and geometry against the current window.
        state.image_revision = None
        if state.adapter != "uia":
            state.image_frame = None
        state.content_dirty = True
        state.interacted_since_open = True
        state.mutations += 1
        state.last_dispatch_at = time.monotonic()
        try:
            outcome = adapter.dispatch(state.id, spec, node)
        except AdapterError as exc:
            if exc.code in PRE_DISPATCH_FAILURE_CODES and getattr(exc, "pre_dispatch", False):
                # The helper tagged this as raised before any mutation: the action deterministically
                # did not dispatch, so this is a validation failure, not an unknown outcome. Mid-action
                # failures (partial fills, menu traversal) never carry the flag and stay unknown.
                recovery = {
                    "dispatched": False, "pre_dispatch": True,
                    "action": "capture a fresh snapshot and retry with a current ref",
                }
                if state.adapter == "uia":
                    recovery["next_call"] = {"tool": "snapshot", "arguments": {"surface": state.id}}
                elif state.adapter == "ax" and exc.code == "invalid_bounds" and exc.recovery:
                    for key in ("action", "next_call"):
                        if key in exc.recovery:
                            recovery[key] = exc.recovery[key]
                raise ServerError(
                    exc.code, exc.detail,
                    recovery,
                ) from exc
            previous = self._action_failures.get(failure_key)
            count = int((previous or {}).get("count", 0)) + 1
            self._action_failures[failure_key] = {"code": exc.code, "count": count}
            recovery: dict[str, Any] = {
                "dispatched": "unknown",
                "outcome": "outcome unknown; refresh the surface without repeating the action",
            }
            if state.adapter == "uia":
                recovery["next_call"] = {"tool": "snapshot", "arguments": {"surface": state.id}}
            adapter_recovery = getattr(exc, "recovery", None)
            if isinstance(adapter_recovery, dict) and adapter_recovery:
                # The adapter already returned the facts a re-read would fetch (e.g. the open menu's
                # items); pointing at a snapshot would only buy a redundant call.
                recovery.update(adapter_recovery)
                if adapter_recovery.get("menu_items"):
                    recovery.pop("next_call", None)
            if count >= 2 and previous and previous.get("code") == exc.code:
                recovery.update({
                    "repeated_failure": True,
                    "failure_count": count,
                    "action": "do not retry the same action against unchanged state; use the specific alternative or report it unsupported",
                    "alternatives": action_alternatives(op, resolution),
                })
                raise ServerError("unsupported", f"the same {op!r} action failed repeatedly in unchanged state: {exc.detail}", recovery) from exc
            raise ServerError(exc.code, exc.detail, recovery) from exc
        self._action_failures.pop(failure_key, None)
        return outcome

    def _post_dispatch_page(
        self,
        surface: str,
        state: SurfaceState,
        before_page: Page,
        op: str,
        node: str | None = None,
        spec: dict[str, Any] | None = None,
        phase_timing: dict[str, float] | None = None,
    ) -> tuple[Page | None, bool, dict[str, Any] | None]:
        try:
            def extract_page() -> Page:
                started = time.perf_counter()
                try:
                    return self._extract(state)
                finally:
                    if phase_timing is not None:
                        phase_timing["extract"] = phase_timing.get("extract", 0.0) + (time.perf_counter() - started) * 1000.0

            def settle_sleep(seconds: float) -> None:
                started = time.perf_counter()
                time.sleep(seconds)
                if phase_timing is not None:
                    phase_timing["settle"] = phase_timing.get("settle", 0.0) + (time.perf_counter() - started) * 1000.0

            target = next((element for element in before_page.elements if element.node_id == node), None) if node else None
            menu_item_command = op in {"click", "select", "select_option"} and target is not None and target.role == "menuitem"
            menu_command = op == "menu" or menu_item_command
            desktop = state.adapter in {"ax", "uia"} or state.kind.startswith("desktop")
            creation_label = target.text.strip().casefold() if target is not None else ""
            menu_leaf = ""
            if op == "menu":
                path = (spec or {}).get("path") or []
                if isinstance(path, list) and path:
                    menu_leaf = str(path[-1]).strip().casefold().rstrip(".…")
            creation_command = (
                (op == "click" and target is not None and target.role == "button"
                 and (creation_label in {"add", "new", "create", "+"} or creation_label.startswith(("add ", "new ", "create "))))
                or (op == "menu" and (menu_leaf in {"add", "new", "create", "+"} or menu_leaf.startswith(("add ", "new ", "create "))))
            )
            asynchronous_command = menu_command or creation_command
            before_fingerprint = state.fingerprint
            if asynchronous_command and desktop:
                # Native menu and creation commands are asynchronous even when AXPress returns successfully.
                # Give the application one event-loop turn before the authoritative extraction.
                settle_sleep(0.12)
            page = extract_page()
            if asynchronous_command and desktop:
                # If that first read is byte-identical, the command's model mutation is still in flight
                # (Font Book collection creation is the common native case). Menu-item commands likewise
                # keep polling while the transient menu is still open so the receipt observes the mutation
                # after dismissal; visible settled changes and failures return immediately.
                before_selected = {(element.role, element.text) for element in before_page.elements if element.selected is True}
                deadline = time.monotonic() + (1.1 if creation_command else 0.7)
                while time.monotonic() < deadline:
                    unchanged = fingerprint_page(page) == before_fingerprint
                    menu_still_open = menu_item_command and any(element.role == "menuitem" for element in page.elements)
                    creation_ready = creation_command and (
                        any(element.focused and element.role in {"textbox", "searchbox"} for element in page.elements)
                        or any((element.role, element.text) not in before_selected for element in page.elements if element.selected is True)
                    )
                    # A newly appended row often appears one event-loop turn before the app selects it or
                    # opens its inline rename editor. Keep polling for that ready state; row count alone is
                    # evidence of progress, not a settled creation receipt.
                    if not unchanged and not menu_still_open and (not creation_command or creation_ready):
                        break
                    settle_sleep(0.1)
                    page = extract_page()
            if (
                state.adapter == "ax"
                and op in {"click", "select"}
                and target is not None
                and self._ax_sidebar_row(target)
            ):
                # A sidebar selection swaps the detail pane asynchronously (System Settings answers
                # AXPress before the pane and the window title load). Poll briefly until the title is
                # set and the window shows something other than the old detail content.
                deadline = time.monotonic() + AX_NAVIGATION_SETTLE_SECONDS
                while not self._ax_navigation_settled(before_page, page) and time.monotonic() < deadline:
                    settle_sleep(0.15)
                    page = extract_page()
            chord = str((spec or {}).get("chord") or "").lower().replace(" ", "")
            save_command = desktop and (
                (op == "key" and chord in {"cmd+s", "command+s", "ctrl+s", "control+s"})
                or (menu_item_command and target is not None and target.text.strip().casefold() in {"save", "save…", "save..."})
            )
            if save_command:
                # Native document writes are asynchronous after Cmd+S. The close button exposes AXEdited,
                # so wait briefly for a dirty document to become clean rather than reporting success before
                # the backing file has actually been flushed.
                deadline = time.monotonic() + 1.8
                while getattr(page, "document_edited", None) is True and time.monotonic() < deadline:
                    settle_sleep(0.12)
                    page = extract_page()
            return page, False, None
        except AdapterError as exc:
            if exc.code == "unavailable":
                page = replace(before_page, title="", elements=[], collections=[])
                commit_page(state, page)
                return page, True, None
            data = {
                "dispatched": True,
                "status": "sent_result_pending",
                "outcome": "sent, result pending",
                "result_pending": True,
                "action": op,
                "extraction_error": {"code": exc.code, "detail": exc.detail},
            }
            return None, False, self._envelope(surface, state.revision, "act", data)

    @staticmethod
    def _web_batch_navigated(final_diff: Any) -> bool:
        return isinstance(final_diff, dict) and any(
            isinstance(entry, dict) and entry.get("type") == "page_url_changed" for entry in final_diff.get("entries") or []
        )

    def _compact_web_batch_arrival(
        self, data: dict[str, Any], state: SurfaceState, base_page: Page, page: Page, final_diff: dict[str, Any],
    ) -> None:
        """A web batch that navigated (search box click + type submit) reports its arrival like a single act.

        Element-level diff entries between two different pages pair unrelated nodes by id ("1 Review" became
        "Sort By"): tens of kilobytes the caller cannot use. The arrival page's url, title, changed collections
        and handles are what a single type+submit receipt returns, at a tenth of the size."""
        collections = self._relevant_collections(state, page, final_diff)
        arrival = compact_act_receipt({
            "url": page.url, "title": page.title, "url_changed": True,
            "title_changed": base_page.title != page.title, "record_diff": final_diff,
            "collections": collections,
            "post_state": compact_post_state(state, page, base_page, max_controls=4),
        })
        data["record_diff"] = compact_record_diff(final_diff)
        for key in ("url", "title", "changed", "collections", "handles", "view_state"):
            if arrival.get(key) not in (None, "", [], {}):
                data[key] = arrival[key]

    @staticmethod
    def _ax_sidebar_row(element: Element) -> bool:
        """A row (or its cell/text) of a narrow collection hugging the window's leading edge: a sidebar."""
        box = element.box if len(element.box) == 4 else [1.0, 0.0, 1.0, 0.0]
        return bool(element.collection_row) and float(box[0]) < 0.15 and float(box[2]) < 0.4

    @staticmethod
    def _ax_detail_signature(page: Page) -> tuple[tuple[str, str], ...]:
        return tuple(sorted(
            (element.role, element.text) for element in page.elements
            if not element.collection_row and not element.chrome
        ))

    @classmethod
    def _ax_navigation_settled(cls, before: Page, after: Page) -> bool:
        if not str(after.title or "").strip():
            return False
        if after.title != before.title:
            return True
        return cls._ax_detail_signature(after) != cls._ax_detail_signature(before)

    def _record_phase_timing(self, dispatch_ms: float, phase_timing: dict[str, float], receipt_ms: float) -> None:
        """Accumulate phases across the steps of one MCP act call."""
        timings = ACT_PHASE_TIMING.get()
        if timings is None:
            return
        for key, value in {
            "dispatch_ms": dispatch_ms,
            "settle_ms": phase_timing.get("settle", 0.0),
            "extract_ms": phase_timing.get("extract", 0.0),
            "receipt_ms": receipt_ms,
        }.items():
            timings[key] = round(timings.get(key, 0.0) + value, 1)

    @staticmethod
    def _apply_state_verification(data: dict[str, Any], spec: dict[str, Any], readback: dict[str, Any]) -> None:
        """Honest state-mutation outcomes: the requested state must actually be present after the act.

        set_checked/expand dispatch reports "settled" for having performed input, but a toggle that
        did not take — wrong control type, a tree item masquerading as a checkbox, a read-only state —
        used to read as success, and the agent built on it. When the post-act readback contradicts the
        requested state, say so plainly with the observed value. Desktop only: web receipts are frozen.
        """
        if not isinstance(readback, dict):
            return
        wanted: tuple[str, Any] | None = None
        if spec.get("op") == "set_checked" and isinstance(spec.get("checked"), bool):
            wanted = ("checked", spec["checked"])
        elif spec.get("op") == "expand" and isinstance(spec.get("expanded"), bool):
            wanted = ("expanded", spec["expanded"])
        if wanted is None:
            return
        key, desired = wanted
        observed = readback.get(key)
        if observed is None or observed == "mixed" or bool(observed) == bool(desired):
            return
        data["status"] = "not_applied"
        data["changed"] = False
        data["observed"] = {key: observed}
        data["warning"] = (
            f"{spec['op']} did not apply: the control reads {key}={str(observed).lower()} after the act. "
            "The target is not a real toggle — re-target (a genuine checkbox/radio control), or use click and verify the readback."
        )

    @staticmethod
    def _action_readback(adapter: SurfaceAdapter, state: SurfaceState, node: str | None, page: Page, surface_closed: bool) -> dict[str, Any]:
        readback: dict[str, Any] = {}
        if node and not surface_closed:
            now = adapter.resolve_page(page, node) if isinstance(adapter, DesktopAdapter) else adapter.resolve(state.id, node)
            if now:
                for key in ("checked", "selected", "expanded", "value", "enabled"):
                    if now.get(key) is not None and not (key == "value" and now.get("password")):
                        readback[key] = now[key]
        return readback

    def _base_action_receipt(
        self,
        state: SurfaceState,
        adapter: SurfaceAdapter,
        spec: dict[str, Any],
        node: str | None,
        page: Page,
        record_diff: dict[str, Any],
        surface_closed: bool,
    ) -> dict[str, Any]:
        text, tokens = self.views.short_view(state, page)
        return {
            "dispatched": True,
            "status": "settled",
            "action": spec["op"],
            **({"re_resolved": True} if spec.get("re_resolved") else {}),
            "surface_closed": surface_closed,
            "url": page.url,
            "title": page.title,
            "record_diff": record_diff,
            "change_hint": "records changed" if record_diff["changed"] else "same revision content; no record changes observed",
            "readback": self._action_readback(adapter, state, node, page, surface_closed),
            "selected_elements": self._selected_elements(state, page),
            "view": text,
            "view_tokens": tokens,
        }

    @staticmethod
    def _add_outcome_receipts(data: dict[str, Any], outcome: dict[str, Any], spec: dict[str, Any], node: str | None) -> None:
        if outcome.get("verification") is not None:
            data["verification"] = outcome["verification"]
        if outcome.get("next_call") is not None:
            data["next_call"] = outcome["next_call"]
        if outcome.get("field_receipts") is not None:
            data["field_receipts"] = outcome["field_receipts"]
        for key in ("text", "clipboard", "selected", "missing", "verified", "context", "ends_with_newline", "window_open", "window_changed", "renamed_ref", "rename_readback", "menu_items", "file_type", "file_type_mismatch", "requested_extension", "file_op"):
            if outcome.get(key) is not None:
                data[key] = outcome[key]
        if isinstance(outcome.get("focused_editor"), dict):
            readback = data.setdefault("readback", {})
            if isinstance(readback, dict):
                readback["focused_editor"] = outcome["focused_editor"]
        if outcome.get("menu_items") and spec.get("op") == "context_menu" and spec.get("ref") and "next_call" not in data:
            first = next((item for item in outcome["menu_items"] if isinstance(item, dict) and item.get("enabled") is not False), None)
            if first is not None:
                data["next_call"] = {
                    "tool": "act",
                    "arguments": {"action": {"op": "context_menu", "ref": spec["ref"], "path": [first["name"]]}},
                }
        if spec.get("_include_uia_diagnostics") is True and isinstance(outcome.get("diagnostics"), dict):
            data["diagnostics"] = outcome["diagnostics"]
        if node:
            data["target"] = {"ref": spec.get("ref"), "node_id": node, **({"re_resolved": True} if spec.get("re_resolved") else {})}

    @staticmethod
    def _add_change_receipts(
        data: dict[str, Any],
        before_page: Page,
        page: Page,
        before_meta: dict[str, Any],
        after_meta: dict[str, Any],
        record_diff: dict[str, Any],
    ) -> None:
        if before_page.url != page.url:
            data["url_changed"] = True
        if before_page.title != page.title:
            data["title_changed"] = True
        before_doc = str(getattr(before_page, "document", "") or "")
        after_doc = str(getattr(page, "document", "") or "")
        if before_doc and after_doc and before_doc != after_doc:
            before_name = before_doc.rstrip("/").rsplit("/", 1)[-1]
            after_name = after_doc.rstrip("/").rsplit("/", 1)[-1]
            before_ext = before_name.rsplit(".", 1)[-1] if "." in before_name else ""
            after_ext = after_name.rsplit(".", 1)[-1] if "." in after_name else ""
            if before_ext != after_ext:
                data["document_renamed"] = {
                    "before": before_name,
                    "after": after_name,
                    "warning": "the action renamed the backing document's extension; when the task means the original document, save it back at the original name (File > Save As) and confirm keeping the original extension in the warning dialog",
                }
        if before_meta.get("focus") != after_meta.get("focus"):
            data["focus_changed"] = True
            data["focus"] = after_meta.get("focus")
        old_dialog = (before_meta.get("dialog_count"), before_meta.get("dialog_text"))
        new_dialog = (after_meta.get("dialog_count"), after_meta.get("dialog_text"))
        if old_dialog != new_dialog:
            data["dialog_changed"] = True
            data["dialog"] = {"count": after_meta.get("dialog_count", 0), "text": after_meta.get("dialog_text", "")}
        new_alerts = [text for text in (after_meta.get("alerts") or []) if text not in (before_meta.get("alerts") or [])]
        if new_alerts:
            data["new_alerts"] = new_alerts
        if record_diff["changed"]:
            data["page_marker_changed"] = True

    @staticmethod
    def _state_confirmations(spec: dict[str, Any], node: str | None, page: Page, *, uia: bool = False) -> list[str]:
        """Plain-language post-act state of the control the step just touched, so agents never
        need a verification screenshot to learn what they already paid to know. Ref-targeted
        steps confirm the target element; coordinate steps hit-test the post-act tree at the
        click point; keyboard steps confirm the newly focused control. Desktop only — web
        receipts are byte-frozen."""
        def describe(el: Any) -> str:
            label = (el.text or el.context or "").strip()[:60] or el.role
            parts = []
            if el.checked is not None:
                parts.append(f"checked={str(el.checked).lower()}")
            if el.selected_option:
                parts.append(f"option={el.selected_option[:40]!r}")
            value_roles = {"edit", "document", "textarea", "combobox", "spinbutton", "slider"}
            if uia:
                value_roles.update({"textbox", "searchbox"})
            if el.value not in (None, "") and el.role in value_roles:
                parts.append(f"value={str(el.value)[:60]!r}")
            if el.expanded is not None:
                parts.append(f"expanded={str(el.expanded).lower()}")
            if el.selected is not None and el.role in {"listitem", "treeitem", "row", "option", "tab"}:
                parts.append(f"selected={str(el.selected).lower()}")
            if el.focused:
                parts.append("focused")
            suffix = " " + " ".join(parts) if parts else ""
            return f"{label} ({el.role}){suffix}".strip()

        out: list[str] = []
        target = None
        if node:
            target = next((el for el in page.elements if el.node_id == node), None)
        op = str(spec.get("op") or "")
        if target is None and op in {"click_at", "drag"} and spec.get("x") is not None and spec.get("y") is not None:
            try:
                x, y = float(spec.get("x")), float(spec.get("y"))
                hits = [
                    el for el in page.elements
                    if len(el.abs_box) == 4
                    and el.abs_box[2] > 0 and el.abs_box[3] > 0
                    and el.abs_box[0] <= x <= el.abs_box[0] + el.abs_box[2]
                    and el.abs_box[1] <= y <= el.abs_box[1] + el.abs_box[3]
                ]
                if hits:
                    target = min(hits, key=lambda el: el.abs_box[2] * el.abs_box[3])
            except (TypeError, ValueError):
                target = None
        focused = next((el for el in page.elements if el.focused), None)
        if target is not None:
            out.append(f"state confirmed: {describe(target)}")
        if focused is not None and focused is not target and (op in {"key", "type", "replace_text", "scroll", "click_at", "click", "select", "menu"} or target is None):
            out.append(f"focus confirmed: {describe(focused)}")
        return out[:2]

    def _digest_store(self) -> dict[str, str]:
        store = self.__dict__.get("_image_digests")
        if store is None:
            store = self._image_digests = {}
        return store

    def _pixels_changed(self, surface: str, adapter: Any) -> bool | None:
        """Compare the surface's pixel fingerprint with the one taken at the previous change-free act.

        True: the window image moved although the tree did not (a canvas or document view), so the act
        was not change-free. False: pixels compared and identical. None: no fingerprint was available.
        """
        probe = getattr(adapter, "surface_image_digest", None)
        if probe is None:
            return None
        try:
            digest = probe(surface)
        except Exception:
            digest = None
        if not digest:
            return None
        store = self._digest_store()
        previous = store.get(surface)
        store[surface] = digest
        if previous is None:
            return False
        return previous != digest

    @staticmethod
    def _unchanged_evidence(pixels: bool | None) -> str:
        if pixels is False:
            return "neither the accessibility tree nor the window image changed"
        return "the accessibility tree did not change (the window image was not compared)"

    def _act_receipt(
        self,
        state: SurfaceState,
        adapter: SurfaceAdapter,
        spec: dict[str, Any],
        node: str | None,
        before_page: Page,
        page: Page,
        outcome: dict[str, Any],
        surface_closed: bool,
        opened_windows: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        before_meta, after_meta = outcome.get("before", {}), outcome.get("after", {})
        record_diff = diff_pages(before_page, page, before_meta=before_meta, after_meta=after_meta, semantic_elements=adapter.name == "ax")
        data = self._base_action_receipt(state, adapter, spec, node, page, record_diff, surface_closed)
        if isinstance(adapter, DesktopAdapter) and isinstance(data.get("readback"), dict):
            self._apply_state_verification(data, spec, data["readback"])
        self._add_outcome_receipts(data, outcome, spec, node)
        self._add_change_receipts(data, before_page, page, before_meta, after_meta, record_diff)
        if isinstance(adapter, DesktopAdapter):
            if state.adapter == "uia":
                self._add_focus_readback(data, page, spec)
            data["record_diff"] = {
                "changed": record_diff.get("changed"),
                "counts": record_diff.get("counts"),
                "page_replaced": record_diff.get("page_replaced"),
            }
            # Internal only, never serialized: desktop_state_changes curates the high-signal entries
            # for compact receipts even though the raw entry list stays off the wire.
            state.last_diff_entries = record_diff.get("entries")
            if state.adapter == "uia":
                recent_changes = desktop_state_changes(state, page, {"entries": record_diff.get("entries") or []})
                self._remember_dialog_control_changes(state, recent_changes)
            # Silent no-progress loops are the expensive failure mode in deep dialogs: the action dispatches
            # cleanly yet nothing changes, and the agent re-issues it for tens of turns. The diff already says
            # "unchanged"; repeating identical input against an unchanged tree is what makes it actionable.
            if state.adapter == "uia":
                target_key = str(node or spec.get("ref") or (spec.get("x"), spec.get("y")) or spec.get("chord") or "")
                loop_key = (state.id, f"{spec['op']}:{target_key}")
                pixels = None if record_diff.get("changed") else self._pixels_changed(state.id, adapter)
                if record_diff.get("changed") or pixels:
                    self._no_progress.pop(loop_key, None)
                    self._surface_stuck.pop(state.id, None)
                    if record_diff.get("changed"):
                        self._digest_store().pop(state.id, None)
                else:
                    count = self._no_progress.get(loop_key, 0) + 1
                    self._no_progress[loop_key] = count
                    if count >= 2:
                        data["no_progress"] = {
                            "count": count,
                            "warning": f"this exact action ran {count} times and {self._unchanged_evidence(pixels)}. "
                            "Check the target with screenshot (or ocr/read) before retrying, then try a different input method or control.",
                        }
                    # Same-target repetition misses the other hopeless loop: cycling through different
                    # inputs that each dispatch cleanly yet change nothing (deep preference dialogs are
                    # the classic case). Four consecutive change-free acts on one surface is a stuck
                    # surface regardless of which controls were tried.
                    stuck = self._surface_stuck.get(state.id, 0) + 1
                    self._surface_stuck[state.id] = stuck
                    if stuck >= 4 and "no_progress" not in data:
                        data["no_progress"] = {
                            "count": stuck,
                            "warning": f"after {stuck} consecutive actions on this surface {self._unchanged_evidence(pixels)}. "
                            "Check the current state with screenshot (or ocr/read) before retrying, and try a different input method or control.",
                        }
                confirmations = self._state_confirmations(spec, node, page, uia=True)
                if confirmations:
                    data["confirmed"] = confirmations
            if state.adapter == "uia" and spec.get("op") == "click" and node:
                previous = next((element for element in before_page.elements if element.node_id == node), None)
                clicked = next((element for element in page.elements if element.node_id == node), None)
                state_unchanged = (
                    previous is not None and clicked is not None
                    and previous.selected == clicked.selected
                    and previous.expanded == clicked.expanded
                )
                if state_unchanged and clicked is not None and clicked.expanded is False:
                    data["next_call"] = {
                        "tool": "act",
                        "arguments": {
                            "action": {"op": "expand", "ref": spec.get("ref"), "expanded": True},
                        },
                    }
                elif (
                    clicked is not None
                    and state_unchanged
                    and clicked.selected is False
                    and clicked.role in {"listitem", "dataitem", "row", "option"}
                ):
                    data["next_call"] = {
                        "tool": "act",
                        "arguments": {
                            "action": {"op": "select", "ref": spec.get("ref")},
                        },
                    }
            if state.adapter == "ax":
                # Preserve main's changed-collection preview on macOS AX receipts. UIA uses its
                # separate post-state inventory, but AX callers rely on top-level first_rows.
                collections = self._relevant_collections(state, page, record_diff)
                if collections:
                    data["collections"] = collections
                    data["collection"] = collections[0]
                form_controls = receipt_form_controls(state, page)
                if form_controls:
                    data["form"] = form_controls
            # Keep the new receipt inventory on UIA. AX keeps main's changed-control-only post state,
            # which lets desktop_handles report the action's relevant fresh handle without a generic
            # repeat of every unrelated control.
            if state.adapter == "uia":
                data["post_state"] = self._desktop_post_state_deduped(state, page)
            else:
                data["post_state"] = compact_post_state(
                    state, page, before_page,
                    max_controls=8 if isinstance(adapter, DesktopAdapter) else 4,
                )
            if state.adapter == "uia":
                self._add_dialog_closed_receipt(
                    data, state, before_page, page, spec, node, surface_closed,
                    before_meta, after_meta, opened_windows,
                )
            return data
        collections = self._relevant_collections(state, page, record_diff)
        if collections:
            data["collections"] = collections
            data["collection"] = collections[0]
        target = next((element for element in before_page.elements if element.node_id == node), None) if node else None
        if creation_action(spec, target):
            data["creation_command"] = True
        form_controls = receipt_form_controls(state, page)
        if form_controls:
            data["form"] = form_controls
        data["post_state"] = compact_post_state(
            state, page, before_page,
            max_controls=8 if isinstance(adapter, DesktopAdapter) else 4,
        )
        return data

    @staticmethod
    def _system_keyboard_focus(*, include_cell: bool = False) -> Any | None:
        from grounder_tool.server.uia_focus import focused_uia_readback

        return focused_uia_readback(include_cell=include_cell)

    @staticmethod
    def _focused_control_readback(
        page: Page, focused_control: Any | None = None, *, include_cell: bool = False,
    ) -> dict[str, Any] | None:
        focused = focused_control if focused_control is not None else (
            GrounderCore._system_keyboard_focus(include_cell=True)
            if include_cell else GrounderCore._system_keyboard_focus()
        )
        if focused is None:
            return None
        if isinstance(focused, dict):
            result = {key: value for key, value in focused.items() if not key.startswith("_")}
            cell = focused.get("_cell_readback")
            if include_cell and isinstance(cell, dict) and isinstance(cell.get("ref"), str) and isinstance(cell.get("content"), str):
                result["cell"] = {
                    "ref": cell["ref"][:120],
                    "content": cell["content"][:120],
                }
                result.pop("value_unavailable", None)
            window_title = str(focused.get("_window_title") or "")
            if window_title and window_title.strip().casefold() != str(page.title or "").strip().casefold():
                result["focus_window"] = window_title[:120]
            if isinstance(result.get("value"), str):
                from grounder_tool.server.receipts import receipt_value_text

                result["value"] = receipt_value_text(result["value"], 120)
            return result
        try:
            info = focused.element_info
        except Exception:
            info = None
        try:
            role = str(getattr(info, "control_type", "") or "").strip().casefold()
        except Exception:
            role = ""
        try:
            name = str(focused.window_text() or getattr(info, "name", "") or "")
        except Exception:
            try:
                name = str(getattr(info, "name", "") or "")
            except Exception:
                name = ""

        value_available = False
        raw_value: str | None = None
        try:
            value = focused.iface_value.CurrentValue
            if value is not None:
                raw_value = str(value)
                value_available = True
        except Exception:
            pass
        if not value_available:
            try:
                from grounder_tool.server.uia import _text_pattern_document_range

                document = _text_pattern_document_range(focused)
                if document is not None:
                    raw_value = str(document.GetText(512))
                    value_available = True
            except Exception:
                pass

        result: dict[str, Any] = {"role": role or "unknown", "name": name[:72]}
        if value_available:
            from grounder_tool.server.receipts import receipt_value_text

            result["value"] = receipt_value_text(raw_value or "", 120)
            if role in {"document", "grid", "cell"} and isinstance(raw_value, str):
                result["ends_with_newline"] = raw_value.endswith(("\n", "\r"))
        else:
            result["value_unavailable"] = True

        try:
            top = focused.top_level_parent()
            focus_title = str(top.window_text() or getattr(top.element_info, "name", "") or "")
        except Exception:
            current = focused
            seen: set[int] = set()
            while True:
                if id(current) in seen:
                    break
                seen.add(id(current))
                try:
                    parent = current.parent()
                except Exception:
                    break
                if parent is None or parent is current:
                    break
                current = parent
            try:
                focus_title = str(current.window_text() or getattr(current.element_info, "name", "") or "")
            except Exception:
                focus_title = ""
        if focus_title and focus_title.strip().casefold() != str(page.title or "").strip().casefold():
            result["focus_window"] = focus_title[:120]
        return result

    @staticmethod
    def _focused_type_verification(focus: dict[str, Any], typed: str) -> tuple[bool, str] | None:
        if focus.get("focus_window"):
            return None
        observed = str(focus.get("value") or "")
        if not typed or not observed:
            return None
        normalize = lambda value: " ".join(value.split())
        contains = "\n" in typed or focus.get("role") in {"document", "grid", "cell"}
        if contains and len(normalize(typed)) < 3:
            return None
        verified = normalize(typed) in normalize(observed) if contains else normalize(typed) == normalize(observed)
        return verified, "focused control readback matches typed text" if verified else "focused control readback differs from typed text"

    def _add_focus_readback(self, data: dict[str, Any], page: Page, spec: dict[str, Any]) -> None:
        if spec.get("op") not in {"type", "key", "replace_text"}:
            return
        has_name_box = any(
            element.role in {"edit", "textbox", "combobox"}
            and (str(element.text or "").strip().casefold() == "name box"
                 or re.fullmatch(r"[A-Z]{1,3}[0-9]+", str(element.text or "").strip()))
            for element in page.elements
        )
        has_formula_bar = any(
            element.role in {"edit", "textbox"}
            and str(element.text or "").strip().casefold() in {"input line", "formula bar", "formula"}
            for element in page.elements
        )
        focus = self._focused_control_readback(page, include_cell=has_name_box and has_formula_bar)
        if not focus:
            return
        if focus.get("focus_window"):
            focus.pop("cell", None)
        data["focus_readback"] = focus
        cell = focus.get("cell")
        if isinstance(cell, dict):
            if not isinstance(data.get("readback"), dict):
                data["readback"] = {}
            data["readback"]["cell"] = cell
            typed = str(spec.get("text") or "") if spec.get("op") in {"type", "replace_text"} else ""
            observed = str(cell.get("content") or "")
            if typed:
                normalize = lambda value: value.replace("\r\n", "\n").replace("\r", "\n").rstrip()
                contains = "\n" in typed or "\t" in typed
                data["verified"] = (
                    normalize(typed) in normalize(observed)
                    if contains and len(normalize(typed)) >= 3
                    else normalize(typed) == normalize(observed)
                )
        typed = str(spec.get("text") or "") if spec.get("op") == "type" else ""
        result = self._focused_type_verification(focus, typed)
        if result:
            if result[0]:
                data["verified"] = True
            data["verification"] = result[1]

    def _remember_dialog_control_changes(self, state: SurfaceState, changes: Any) -> None:
        if not isinstance(changes, list):
            return
        history = self._dialog_control_history.setdefault(state.id, {})
        for item in changes:
            if not isinstance(item, dict) or not item.get("ref"):
                continue
            fields = {"ref": item["ref"]}
            if item.get("role"):
                fields["role"] = item["role"]
            if item.get("label"):
                fields["label"] = item["label"]
            observed = {}
            for name, pair in (item.get("changes") or {}).items():
                if name in {"checked", "selected", "value"} and isinstance(pair, dict) and pair.get("after") is not None:
                    observed[name] = pair["after"]
            if observed:
                fields.update(observed)
                history[str(item["ref"])] = fields
        while len(history) > 8:
            history.pop(next(iter(history)))

    def _pending_dialog_receipt(
        self, state: SurfaceState, spec: dict[str, Any], node: str | None, page: Page | None,
    ) -> dict[str, Any] | None:
        """Point to a safe confirmation button after typing into an owned UIA edit dialog."""
        if state.adapter != "uia" or spec.get("op") not in {"type", "fill"} or page is None:
            return None
        target = next((item for item in page.elements if item.node_id == node), None) if node else None
        if node and target is not None and target.role not in {"edit", "textbox", "combobox", "document"}:
            return None
        infos = getattr(self, "_last_live_surfaces", [])
        info = next((item for item in infos if str(item.get("id") or "") == state.id), None)
        if info is None:
            return None
        owner_handle = int(info.get("owner_handle") or 0)
        pid = str(info.get("pid") or "")
        same_process_owner = bool(owner_handle and pid and any(
            int(item.get("handle") or 0) == owner_handle and str(item.get("pid") or "") == pid
            for item in infos
        ))
        if not same_process_owner:
            return None
        buttons = [
            element for element in page.elements
            if element.role == "button" and element.node_id
            and str(element.text or "").strip().casefold() in {"ok", "apply"}
        ]
        if len(buttons) != 1:
            return None
        button = buttons[0]
        title = str(page.title or info.get("title") or "Dialog")[:100]
        self._pending_dialog_edits[state.id] = title
        return {
            "title": title,
            "button": str(button.text or "OK")[:40],
            "next_call": {
                "tool": "act",
                "arguments": {"action": {"op": "click", "ref": ref_for_element(state, button)}},
            },
        }

    def _pending_dialog_warning(self, state: SurfaceState | None) -> dict[str, Any] | None:
        if state is None or state.adapter != "uia" or state.id not in getattr(self, "_pending_dialog_edits", {}):
            return None
        page = state.page
        if page is None:
            return None
        buttons = [
            element for element in page.elements
            if element.role == "button" and element.node_id
            and str(element.text or "").strip().casefold() in {"ok", "apply"}
        ]
        if len(buttons) != 1:
            return None
        return {
            "kind": "pending_dialog",
            "title": self._pending_dialog_edits[state.id],
            "next_call": {
                "tool": "act",
                "arguments": {"action": {"op": "click", "ref": ref_for_element(state, buttons[0])}},
            },
        }

    def _dialog_close_summary(
        self, state: SurfaceState, before: Page, after: Page,
        spec: dict[str, Any], node: str | None, before_meta: dict[str, Any] | None = None,
        opened_windows: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        button = next((item for item in before.elements if item.node_id == node), None) if node else None
        opened = opened_windows or []
        replacement_path = next((str(item.get("path") or "") for item in opened if item.get("path")), "")
        candidate = next((item for item in opened if item["title"] == after.title), None) or (opened[0] if opened else None)
        replacement = ({"surface": candidate["surface"], "title": candidate["title"]} if candidate else None)
        if replacement is None and after.title:
            replacement = {"surface": state.id, "title": after.title}
        out: dict[str, Any] = {
            "title": str((before_meta or {}).get("dialog_text") or before.title)[:100],
            "button": ((button.text or button.role) if button is not None else spec.get("op"))[:72],
            "last_value_status": "last value before close",
            "last_values": [
                {key: value for key, value in item.items() if key != "ref"}
                for item in self._dialog_control_history.get(state.id, {}).values()
            ],
        }
        if replacement:
            out["replacement_surface"] = replacement
            final_title = after.title or replacement.get("title")
            if final_title and final_title != before.title:
                out["document_title"] = final_title
                final_path = after.document or replacement_path
                if final_path:
                    out["document_path"] = str(final_path)[:160]
        if after.title == before.title:
            out["parent_title_unchanged"] = True
        self._dialog_control_history.pop(state.id, None)
        getattr(self, "_pending_dialog_edits", {}).pop(state.id, None)
        return {key: value for key, value in out.items() if value not in (None, "", [])}

    def _add_dialog_closed_receipt(
        self, data: dict[str, Any], state: SurfaceState, before: Page, after: Page,
        spec: dict[str, Any], node: str | None, surface_closed: bool,
        before_meta: dict[str, Any], after_meta: dict[str, Any],
        opened_windows: list[dict[str, Any]] | None = None,
    ) -> None:
        if self._dialog_closed_for_act(surface_closed, before_meta, after_meta, before, spec, node):
            data["dialog_closed"] = self._dialog_close_summary(
                state, before, after, spec, node, before_meta, opened_windows,
            )

    @staticmethod
    def _dialog_closed_for_act(
        surface_closed: bool, before_meta: dict[str, Any], after_meta: dict[str, Any],
        before_page: Page, spec: dict[str, Any], node: str | None,
    ) -> bool:
        if surface_closed:
            return True
        if before_meta.get("dialog_count") is None or int(before_meta.get("dialog_count") or 0) <= int(after_meta.get("dialog_count") or 0):
            return False
        target = next((element for element in before_page.elements if element.node_id == node), None) if node else None
        if spec.get("op") in {"select_option", "menu"} or (target is not None and target.role in {"combobox", "menuitem", "option"}):
            return False
        chord = str(spec.get("chord") or "").casefold().replace(" ", "")
        if spec.get("op") == "key" and chord in {"esc", "escape"}:
            if any(element.focused and element.role == "combobox" for element in before_page.elements):
                return False
            if any(element.role == "menuitem" for element in before_page.elements):
                return False
        return True

    @staticmethod
    def _post_state_row_identity(row: Any) -> str:
        """Revision-independent identity of one post_state row: label plus the node hash tail of its
        ref. Refs churn their revision prefix on every act even when nothing about the row changed."""
        if isinstance(row, dict):
            ref = str(row.get("ref") or "")
            tail = ref.rsplit(":", 1)[-1] if ref else ""
            return f"{row.get('label') or ''}|{tail}"
        return str(row)

    def _slim_post_state_deltas(self, surface_id: str, post: dict[str, Any]) -> dict[str, Any]:
        """Drop collection rows and control entries byte-identical to the previous emission's.

        Focus and selection shift on nearly every act, so whole-blob dedupe almost never fires on
        interactive surfaces, yet the rows themselves — the mass — rarely change. Stale-revision refs
        rebind to the same node hash on use, so reusing an older receipt's ref costs nothing; rows
        that already shipped once are pure repetition. The full rows reappear the moment membership,
        labels or backing identity actually change.
        """
        if not hasattr(self, "_last_post_state_obj"):
            self._last_post_state_obj = {}
        prev = self._last_post_state_obj.get(surface_id)
        if prev is not None:
            prev_cols = {col.get("name"): col for col in prev.get("collections") or [] if isinstance(col, dict)}
            for col in post.get("collections") or []:
                if not isinstance(col, dict):
                    continue
                before = prev_cols.get(col.get("name"))
                if before is None:
                    continue
                rows_now = [self._post_state_row_identity(row) for row in col.get("rows") or []]
                rows_before = [self._post_state_row_identity(row) for row in before.get("rows") or []]
                if rows_now == rows_before and col.get("more") == before.get("more"):
                    col["rows"] = "unchanged"
            prev_controls = {json.dumps(entry, sort_keys=True, default=str) for entry in prev.get("controls") or []}
            if prev_controls and prev.get("controls") and prev_controls == {json.dumps(entry, sort_keys=True, default=str) for entry in post.get("controls") or []}:
                if post.get("controls"):
                    post["controls"] = "unchanged"
        return post

    def _desktop_post_state_deduped(self, state: Any, page: Any) -> dict[str, Any]:
        """desktop_post_state with consecutive-duplicate suppression.

        A third of post_states in measured dev rounds were byte-identical to the previous receipt's
        (repeated input that changes nothing, or state the agent already knows). The duplicate carries
        zero information at full row+ref cost, so emit a compact marker instead; the facts remain
        available one receipt back in the same conversation.
        """
        import copy as _copy
        post = desktop_post_state(state, page)
        if not hasattr(self, "_last_post_state_blob"):
            self._last_post_state_blob = {}
        baseline = _copy.deepcopy(post)
        post = self._slim_post_state_deltas(state.id, post)
        blob = json.dumps(post, sort_keys=True, separators=(",", ":"), default=str)
        if self._last_post_state_blob.get(state.id) == blob:
            return {"unchanged": "same as previous receipt"}
        self._last_post_state_blob[state.id] = blob
        # Keep the un-slimmed object as the delta baseline: a row set emitted in full once stays
        # the reference until it changes, no matter how many suppressed receipts follow.
        if not hasattr(self, "_last_post_state_obj"):
            self._last_post_state_obj = {}
        self._last_post_state_obj[state.id] = baseline
        return post

    def _execute_action(
        self,
        surface: str,
        revision: int,
        action: dict[str, Any],
        *,
        step: dict[str, Any] | None = None,
        window_identity: tuple[str, str] | None = None,
        use_cache: bool = True,
    ) -> dict[str, Any]:
        """Run one preflight/dispatch/post-extract cycle. `step` marks compact batch execution: strict ref
        validation, internal before/after metadata capture, and a compact settled receipt without the
        per-step diff/view the full single-action receipt carries."""
        import time as _time
        if isinstance(action, dict) and action.get("op") != "context_menu":
            self._last_context_menu_ref.pop(str(surface), None)
        include_uia_diagnostics = action.get("_include_uia_diagnostics") is True
        try:
            state, spec, before_page, adapter, node, resolution, used_cached = self._prepare_action(
                surface, revision, action, strict_refs=step is not None, window_identity=window_identity,
                use_cache=use_cache, in_batch=step is not None,
            )
        except ServerError as exc:
            undispatched = self._undispatched_error(exc)
            raise self._record_validation_failure(surface, revision, action, undispatched) from exc
        except AdapterError as exc:
            raise ServerError(exc.code, exc.detail, {"dispatched": False}) from exc
        self._remember_save_as_extension(state, before_page, node, spec)
        if state.adapter == "uia":
            if spec.get("op") == "context_menu" and isinstance(spec.get("ref"), str):
                self._last_context_menu_ref[state.id] = str(spec["ref"])
            else:
                self._last_context_menu_ref.pop(state.id, None)
        if include_uia_diagnostics and state.adapter == "uia":
            spec["_include_uia_diagnostics"] = True
        if step is not None:
            step["before"] = before_page
            step["dispatch_started"] = True
            step["confirm_spec"] = {k: spec.get(k) for k in ("op", "x", "y") if spec.get(k) is not None}
            step["confirm_node"] = node
        windows_before = set(self._last_live_surface_ids) if state.adapter == "uia" else set()
        self._detail_navigation.observe(before_page)
        dispatch_started = _time.perf_counter()
        phase_timing: dict[str, float] = {}
        try:
            outcome = self._dispatch_with_failure_accounting(state, adapter, spec, node, resolution)
        except ServerError as exc:
            if (used_cached and exc.code in PRE_DISPATCH_FAILURE_CODES
                    and isinstance(exc.recovery, dict) and exc.recovery.get("pre_dispatch") is True):
                # The cached fast path skipped the pre-action extraction, so a deterministic pre-dispatch
                # failure never got the normal transparent re-resolution. Retry once through the
                # conservative path: fresh extraction, strict target resolution, one dispatch.
                if step is not None:
                    step["dispatch_started"] = False
                return self._execute_action(
                    surface, revision, action, step=step, window_identity=window_identity, use_cache=False,
                )
            raise
        self._action_failures.pop(self._validation_failure_key(surface, revision, action), None)
        # A desktop action can close its original HWND and recreate it. If the adapter certified the
        # replacement during dispatch, migrate before any post-action extraction or receipt is built.
        self._migrate_surface_state(state)
        # Structure-mutating operations (opening menus, expanding disclosures, selecting rows) change the
        # tree later steps validate against, so they keep strict per-step extraction.
        dispatch_ms = (_time.perf_counter() - dispatch_started) * 1000.0
        post_started = dispatch_started
        target = next((element for element in before_page.elements if element.node_id == node), None) if node else None
        creation_command = creation_action(spec, target)
        non_submitting_text_input = spec["op"] in {"type", "fill"} and not spec.get("submit")
        # Row-selection state is a property, not structure: when the adapter certifies the target
        # was a row item, multi-select batches skip the per-step tree re-walk. Tabs/menus/tree nodes
        # keep strict extraction because their selection really does swap visible content.
        structure_mutating = outcome.get("structure_mutating")
        if structure_mutating is None:
            structure_mutating = spec["op"] in BATCH_STRUCTURE_MUTATING_OPS
        defer_extract = (
            step is not None
            and (outcome.get("window_changed") is False or non_submitting_text_input)
            and outcome.get("window_open") is not False
            and not structure_mutating
            and not creation_command
            and not (
                state.adapter == "uia"
                and (spec["op"] == "key" or (spec["op"] == "type" and not spec.get("ref")))
            )
        )
        if defer_extract:
            # Native batch dispatch has just validated the exact target and reported the bound window unchanged.
            # Keep the committed page in place and let the batch perform one authoritative extraction at its end.
            page = state.page or before_page
            surface_closed = False
            pending = None
            step["deferred_extract"] = True
        else:
            post_started = _time.perf_counter()
            page, surface_closed, pending = self._post_dispatch_page(
                state.id, state, before_page, spec["op"], node, spec,
                phase_timing,
            )
        if step is not None:
            step["before_meta"] = outcome.get("before", {})
            step["after_meta"] = outcome.get("after", {})
        if pending is not None:
            elapsed = (_time.perf_counter() - post_started) * 1000.0
            self._record_phase_timing(
                dispatch_ms, phase_timing,
                max(0.0, elapsed - phase_timing.get("settle", 0.0) - phase_timing.get("extract", 0.0)),
            )
            return pending
        if step is not None:
            data = {
                "status": "settled",
                "action": spec["op"],
                "dispatched": True,
                "surface_closed": surface_closed,
            }
            if spec["op"] in {"type", "fill"} and spec.get("submit") is True:
                data["submit"] = True
            if resolution and resolution.get("submit_deferred"):
                data["submit_deferred"] = resolution["submit_deferred"]
            if spec["op"] == "key" and spec.get("chord"):
                data["chord"] = spec.get("chord")
            if step.get("deferred_extract"):
                # No post-action extraction happened for this step, so there is no committed page to
                # read back; reporting pre-action state here would masquerade as a live readback.
                data["readback_deferred"] = True
            else:
                data["readback"] = self._action_readback(adapter, state, node, page, surface_closed)
                if state.adapter == "uia":
                    self._add_focus_readback(data, page, spec)
                if state.adapter == "uia" and node:
                    target = next((element for element in before_page.elements if element.node_id == node), None)
                    current = next((element for element in page.elements if element.node_id == node), None)
                    observed = {
                        key: getattr(current, key)
                        for key in ("value", "checked", "selected")
                        if target is not None and current is not None
                        and getattr(current, key) is not None
                        and getattr(target, key) != getattr(current, key)
                    }
                    if target and observed:
                        self._remember_dialog_control_changes(state, [{
                            "ref": action.get("ref"), "role": target.role, "label": target.text,
                            "changes": {key: {"before": getattr(target, key), "after": value} for key, value in observed.items()},
                        }])
                if isinstance(adapter, DesktopAdapter):
                    self._apply_state_verification(data, spec, data["readback"])
            self._add_outcome_receipts(data, outcome, spec, node)
            if state.adapter == "ax":
                self._add_ax_effect_receipts(state, adapter, spec, before_page, page, data, deferred=bool(step.get("deferred_extract")))
            if state.adapter == "uia":
                opened = self.windows_opened_since(windows_before, parent_surface=state.id)
                if opened:
                    data["window_open"] = opened
                self._add_dialog_closed_receipt(
                    data, state, before_page, page, spec, node, surface_closed,
                    outcome.get("before", {}), outcome.get("after", {}), opened,
                )
            receipt_elapsed = (_time.perf_counter() - post_started) * 1000.0
            self._record_phase_timing(
                dispatch_ms, phase_timing,
                max(0.0, receipt_elapsed - phase_timing.get("settle", 0.0) - phase_timing.get("extract", 0.0)),
            )
            if state.id != surface:
                data["surface_rebound"] = {"from": surface, "to": state.id}
            return self._envelope(state.id, state.revision, "act", data)
        receipt_started = _time.perf_counter()
        opened = self.windows_opened_since(windows_before, parent_surface=state.id) if state.adapter == "uia" else []
        data = self._act_receipt(state, adapter, spec, node, before_page, page, outcome, surface_closed, opened)
        if state.adapter == "ax":
            self._add_ax_effect_receipts(state, adapter, spec, before_page, page, data, deferred=False)
        if state.adapter == "uia":
            if opened:
                data["window_open"] = opened
            pending_dialog = self._pending_dialog_receipt(state, spec, node, page)
            if pending_dialog is not None:
                data["pending_dialog"] = pending_dialog
        if resolution and resolution.get("submit_deferred"):
            data["submit_deferred"] = resolution["submit_deferred"]
        if resolution and resolution.get("re_resolved"):
            data["resolution"] = {
                "re_resolved": True,
                "identity_match": resolution.get("identity_match"),
                "original_ref": resolution.get("original_ref"),
            }
        if state.id != surface:
            data["surface_rebound"] = {"from": surface, "to": state.id}
        self._record_phase_timing(dispatch_ms, phase_timing, (_time.perf_counter() - receipt_started) * 1000.0)
        return self._envelope(state.id, state.revision, "act", data)

    @staticmethod
    def _add_ax_effect_receipts(
        state: SurfaceState, adapter: SurfaceAdapter, spec: dict[str, Any], before_page: Page, page: Page,
        data: dict[str, Any], *, deferred: bool,
    ) -> None:
        """Cross-app effects a surface-scoped receipt cannot show: new windows/apps, and no-op pastes."""
        opened_since = getattr(adapter, "opened_since_dispatch", None)
        opened = opened_since(state.id) if callable(opened_since) else []
        if opened:
            data["opened"] = opened
        chord = str(spec.get("chord") or "").casefold().replace(" ", "")
        if (
            not deferred and not opened and spec.get("op") == "key"
            and chord in {"cmd+v", "command+v", "cmd+opt+v", "cmd+option+v", "cmd+alt+v"}
            and fingerprint_page(before_page) == fingerprint_page(page)
        ):
            note = "the paste changed nothing on this surface: nothing was pasted here"
            app = str(getattr(adapter, "_surfaces", {}).get(state.id, {}).get("app") or "")
            if app == "Finder":
                note += "; Finder cannot cut files (CMD+X does nothing); use move_files/copy_files"
            data["paste_effect"] = note

    def _remember_save_as_extension(self, state: SurfaceState, page: Page, node: str | None, spec: dict[str, Any]) -> None:
        if state.adapter != "uia" or spec.get("op") not in {"type", "replace_text", "fill"} or not node:
            return
        try:
            import re
            from grounder_tool.server.desktop_file_panel import windows_file_dialog_field

            pair = windows_file_dialog_field(page)
            if pair is None or pair[0].node_id != node:
                return
            path = str(spec.get("text") or "")
            name = re.split(r"[\\/]", path)[-1]
            extension = name.rsplit(".", 1)[-1] if "." in name else ""
            if extension and extension.isalnum() and len(extension) <= 8:
                self._save_as_requested_extension[state.id] = "." + extension.casefold()
        except Exception:
            return

    def _act_target(self, surface: str, revision: int, action: dict[str, Any]) -> dict[str, Any]:
        return self._call(
            surface,
            lambda: self._execute_action(surface, revision, action),
            tool="act",
            arguments={"action": action},
        )

    def _retry_row_resolution_offscreen(self, row_state: SurfaceState, resolution_error: ServerError) -> bool:
        """One-shot virtualization retry: when row resolution fails for want of a backing control on a
        direct-read row, scroll that row into view through the owning listview and refresh the page."""
        if resolution_error.code not in {"unknown_control", "unknown_row"}:
            return False
        details = resolution_error.recovery if isinstance(resolution_error.recovery, dict) else {}
        row_info = details.get("row") or {}
        row_key = str(row_info.get("row_key") or "")
        match = re.search(r"(\d+)$", row_key)
        if not match:
            return False
        adapter = self._adapter(row_state)
        ensure = getattr(adapter, "ensure_row_visible", None)
        if not callable(ensure):
            return False
        collection_id = str(row_info.get("collection") or "")
        page = row_state.page
        label = ""
        if page is not None:
            collection = next((item for item in page.collections if item.id == collection_id), None)
            if collection is not None:
                label = collection.label or ""
        try:
            if not ensure(row_state.id, label, int(match.group(1))):
                return False
        except Exception:
            return False
        ax_rows = getattr(row_state, "adapter", "") == "ax"
        if not ax_rows:
            time.sleep(0.4)
        try:
            # The AX adapter scrolls outside dispatch accounting, so its committed page is stale by
            # construction; walk again instead of serving it.
            if ax_rows:
                self._extract(row_state, allow_cache=False)
            else:
                self._extract(row_state)
        except Exception:
            return False
        return True

    def _validate_action_refs_platform(self, action: dict[str, Any], platform: str | None) -> None:
        """Fail before dispatch when a tool-level platform contradicts any ref carried by an action."""
        if platform is None:
            return
        refs = []
        if action.get("ref"):
            refs.append(str(action["ref"]))
        fields = action.get("fields")
        if isinstance(fields, list):
            refs.extend(str(item["ref"]) for item in fields if isinstance(item, dict) and item.get("ref"))
        for ref in refs:
            surface_id, _revision, _node = parse_ref(ref)
            state = self._state(surface_id)
            self._validate_state_platform(state, platform, ref=ref)

    def _batch_step_route(
        self,
        raw: dict[str, Any],
        pinned_surface: str | None,
        index: int,
        platform: str | None = None,
    ) -> tuple[str, int, dict[str, Any]]:
        """Canonicalize one batch step and decide its surface/revision at step time.

        Steps are pinned to the first step's surface: ref-less later steps without an explicit surface
        inherit it instead of recomputing active focus, and any step resolving elsewhere is a wrong_surface
        step error before dispatch.
        """
        if action_needs_row_resolution(raw):
            # Resolve row shorthand to concrete backing refs at batch-step time, same as single acts:
            # agents think in rows because find/read_rows teach rows, and rejecting the shorthand
            # here just costs an error turn plus a retry cycle.
            row_state = self.states.get(pinned_surface) if pinned_surface else None
            if row_state is None and raw.get("surface"):
                row_state = self.states.get(str(raw["surface"]))
            if row_state is None:
                row_state = self._resolve_surface(raw.get("surface"))
            # Prefer the committed page — the previous step's post-extraction already refreshed it in
            # the structure-mutating cases that matter; a forced re-walk here would double extraction cost.
            page = row_state.page if row_state.page is not None else self._extract(row_state)
            try:
                rewritten, _notes = resolve_row_scoped_action(raw, page, row_state)
            except ServerError as resolution_error:
                # Virtualized direct-read rows (MMC services, big SysListView32 kin) exist in the row
                # data without any realized UIA backing until they scroll into the viewport. Before
                # failing the step, force the row visible once, re-extract and re-resolve.
                if not self._retry_row_resolution_offscreen(row_state, resolution_error):
                    raise
                page = row_state.page if row_state.page is not None else self._extract(row_state)
                rewritten, _notes = resolve_row_scoped_action(raw, page, row_state)
            raw = rewritten
        payload = {key: value for key, value in raw.items() if key not in {"surface", "revision"}}
        surface_id = revision = None
        try:
            clean = normalise_action(payload)
        except ServerError as validation_error:
            # Validation precedes routing on the public web contract. Ref-less type is the one desktop-only
            # exception, and only when the missing ref is the sole schema violation; every other batch error
            # keeps origin/main's exact validation-first behavior.
            probe = dict(payload)
            probe["ref"] = "__batch_ref_probe__"
            try:
                probe_clean = normalise_action(probe)
            except ServerError:
                raise validation_error
            if probe_clean.get("op") != "type" or "ref" in payload:
                raise validation_error
            routed_raw = dict(payload)
            for key in ("surface", "revision"):
                if raw.get(key) is not None:
                    routed_raw[key] = raw[key]
            if routed_raw.get("surface") is None and pinned_surface is not None:
                routed_raw["surface"] = pinned_surface
            try:
                _payload, surface_id, revision = self._action_target(routed_raw, platform=platform)
            except ServerError:
                raise validation_error
            state = self._state(surface_id)
            if not isinstance(self._adapter(state), DesktopAdapter):
                raise validation_error
            clean = normalise_action(payload, allow_focused_type=True)
        if clean.get("app") or clean.get("target_app"):
            raise ServerError(
                "invalid_argument",
                "explicit app/target_app routing is not supported in action batches; perform cross-app actions as individual actions",
            )
        if clean.get("op") == "fill":
            fields = clean.get("fields") or []
            if any(not isinstance(item, dict) or not item.get("ref") for item in fields):
                raise ServerError(
                    "invalid_argument",
                    "batch fill fields must each name a ref; use a ref from a snapshot for each target",
                )
        routed = dict(clean)
        for key in ("surface", "revision"):
            if raw.get(key) is not None:
                routed[key] = raw[key]
        explicit_ref_surface = None
        primary_ref = clean.get("ref")
        if isinstance(primary_ref, str) and primary_ref:
            try:
                explicit_ref_surface = parse_ref(primary_ref)[0]
            except Exception:
                explicit_ref_surface = None
        rebound_info = None
        if explicit_ref_surface is not None and str(explicit_ref_surface).startswith("uia-"):
            rebound_info = self._dead_surface_rebind(primary_ref)
            if rebound_info is not None:
                # Route to the proven recreation target. The ref keeps its uniform shape — only the
                # dead surface prefix is rewritten to the proven live one — and the step receipt
                # carries one uniform rebound line so the rewrite is never invisible.
                routed["surface"] = rebound_info["surface"]
                rewritten = str(primary_ref).replace(f"{rebound_info['from']}:", f"{rebound_info['surface']}:", 1)
                routed["ref"] = rewritten
                clean["ref"] = rewritten
                clean["_surface_rebound"] = {"from": rebound_info["from"], "to": rebound_info["surface"]}
        if routed.get("surface") is None:
            first_field = (clean.get("fields") or [{}])[0] if clean.get("op") == "fill" else {}
            if isinstance(first_field, dict) and first_field.get("ref"):
                field_surface, _field_revision, _field_node = parse_ref(str(first_field["ref"]))
                routed["surface"] = field_surface
            elif (
                explicit_ref_surface is not None
                and pinned_surface is not None
                and explicit_ref_surface != pinned_surface
                and explicit_ref_surface in self.states
                and isinstance(self._adapter(self.states[explicit_ref_surface]), DesktopAdapter)
            ):
                # Multi-window workflows legitimately batch steps across surfaces (copy in the source
                # window, paste in the target). The pin exists to keep ref-less steps coherent, not to
                # reject refs that explicitly name their window — route those where they point.
                routed["surface"] = explicit_ref_surface
            elif pinned_surface is not None:
                routed["surface"] = pinned_surface
        if surface_id is None or revision is None:
            _payload, surface_id, revision = self._action_target(routed, platform=platform)
        cross_surface_desktop = (
            surface_id in self.states
            and isinstance(self._adapter(self.states[surface_id]), DesktopAdapter)
        )
        if pinned_surface is not None and surface_id != pinned_surface and not (cross_surface_desktop and explicit_ref_surface == surface_id) and not clean.get("_surface_rebound"):
            raise ServerError(
                "wrong_surface",
                f"batch step {index} targets surface {surface_id!r} but the batch is pinned to {pinned_surface!r}",
            )
        return surface_id, revision, clean

    def _row_backed_ref(self, surface_id: str, ref: str | None) -> bool:
        """True when the ref targets an element backing a collection row (Explorer file rows and
        kin). Such rows multi-select with ctrl+click in every desktop shell."""
        if not ref:
            return False
        parts = str(ref).split(":", 2)
        if len(parts) < 3:
            return False
        node_id = parts[2]
        state = self.states.get(surface_id)
        page = state.page if state is not None else None
        if page is None:
            return False
        element = next((el for el in page.elements if el.node_id == node_id), None)
        if element is None:
            return False
        return any(element.id in row.actions for collection in page.collections for row in collection.rows)

    @staticmethod
    def _slim_batch_step(step: dict[str, Any], uia: bool = False) -> dict[str, Any]:
        """Strip per-step receipt noise that echoes the input or restates defaults. What survives is
        what an agent cannot already know: failures, closures, readback facts and evidence outcomes."""
        slim: dict[str, Any] = {}
        if not uia:
            slim["index"] = step.get("index")
        slim["op"] = step.get("action")
        if step.get("status") is not None and (not uia or step["status"] != "settled"):
            slim["status"] = step["status"]
        if step.get("error") is not None:
            slim["error"] = step["error"]
        for key in ("verification", "field_receipts", "text", "readback", "focus_readback", "clipboard", "selected", "missing", "verified", "unverified", "transferred", "destination", "no_progress", "surface_switch", "stuck", "wait_matched", "wait_timeout", "ends_with_newline", "dialog_closed", "file_type", "file_type_mismatch", "requested_extension", "opened", "paste_effect", "file_op"):
            value = step.get(key)
            if value:
                slim[key] = value
        if step.get("surface_closed"):
            slim["surface_closed"] = True
        if step.get("surface_rebound"):
            slim["surface_rebound"] = step["surface_rebound"]
        if step.get("re_resolved"):
            slim["re_resolved"] = True
        return slim

    def _check_batch_crop(self, surface: str | None, ref: str) -> str:
        """Reject known-invalid crop targets before a write. The capture still checks the live tree."""
        identity = revision = None
        if SHORT_UIA_REF_RE.fullmatch(ref):
            target, node, identity = self._uia_ref_registry.resolve(ref)
        else:
            if COMPACT_REF_RE.fullmatch(ref) and not REF_RE.fullmatch(ref):
                ref = expand_ref(ref, self._resolve_surface(surface, read_only=True, platform="desktop").id)
            target, revision, node = parse_ref(ref)
        state = self._resolve_surface(surface or target, read_only=True, platform="desktop")
        if state.id != target:
            raise ServerError("invalid_argument", "read ref and surface must target the same surface")
        if identity is not None:
            element = state.refs.get(make_ref(target, state.revision, node))
            current = element is not None and uia_identity_matches(identity, state.page, element)
        else:
            current = ref in state.refs and revision == state.revision
        if not current:
            raise ServerError("stale_ref", "read ref must belong to the current desktop revision")
        return target

    def _act_batch(self, actions: list[dict[str, Any]], detail: str = "full", platform: str | None = None) -> dict[str, Any]:
        """Run an ordered batch of 1-16 actions on one pinned surface, stopping at the first failure or
        target change. Steps validate refs strictly: a batch never rebinds to a lookalike element."""
        if not 1 <= len(actions) <= 16 or any(not isinstance(item, dict) for item in actions):
            raise ServerError("invalid_argument", "action list must contain 1 to 16 action objects")
        validated_platform = self._validate_platform(platform)
        if validated_platform is not None:
            for raw_action in actions:
                self._validate_action_refs_platform(raw_action, validated_platform)
            self._require_platform_available(validated_platform)

        read_indices = [
            index for index, item in enumerate(actions)
            if str(item.get("op") or item.get("type") or "").casefold() in {"snapshot", "find", "screenshot", "ocr"}
        ]
        trailing_read: dict[str, Any] | None = None
        if read_indices and (
            self._batch_read_adapter(actions, platform=validated_platform) in {"ax", "uia"}
            or self._desktop_only()
        ):
            if len(read_indices) != 1 or read_indices[0] != len(actions) - 1:
                raise ServerError(
                    "invalid_argument",
                    "read steps (snapshot/find/screenshot/ocr) are allowed only as the last step of a batch",
                    {"dispatched": False},
                )
            trailing_read = dict(actions[-1])
            actions = actions[:-1]
            read_op = str(trailing_read.get("op") or trailing_read.get("type") or "").casefold()
            if read_op == "snapshot":
                if set(trailing_read) - {"op", "type", "budget", "surface"}:
                    raise ServerError("invalid_argument", "snapshot read step accepts only budget and surface", {"dispatched": False})
                budget = trailing_read.get("budget")
                if budget is not None and (isinstance(budget, bool) or not isinstance(budget, int) or budget <= 0):
                    raise ServerError("invalid_argument", "budget must be a positive integer", {"dispatched": False})
            elif read_op == "find":
                if set(trailing_read) - {"op", "type", "text", "query", "surface"}:
                    raise ServerError("invalid_argument", "find read step accepts text/query and surface", {"dispatched": False})
                query = trailing_read.get("text", trailing_read.get("query"))
                if not isinstance(query, str) or not query.strip():
                    raise ServerError("invalid_argument", "find read step requires non-empty text or query", {"dispatched": False})
            elif read_op == "screenshot":
                if set(trailing_read) - {"op", "type", "surface", "ref", "max_side"}:
                    raise ServerError("invalid_argument", "screenshot read step accepts surface, ref and max_side", {"dispatched": False})
                max_side = trailing_read.get("max_side", 1024)
                try:
                    validate_mcp_max_side(max_side)
                except AdapterError as exc:
                    raise ServerError(exc.code, exc.detail, {"dispatched": False}) from exc
            elif set(trailing_read) - {"op", "type", "surface", "ref"}:
                raise ServerError("invalid_argument", "ocr read step accepts surface and ref", {"dispatched": False})
            read_hint = trailing_read.get("surface")
            read_ref = trailing_read.get("ref")
            if read_hint is not None and (not isinstance(read_hint, str) or not read_hint.strip()):
                raise ServerError("invalid_argument", "read surface must be a non-empty string", {"dispatched": False})
            read_ref_surface = None
            if read_ref is not None:
                if not isinstance(read_ref, str) or not read_ref:
                    raise ServerError("invalid_argument", "read ref must be a non-empty string", {"dispatched": False})
                try:
                    read_ref_surface = self._check_batch_crop(read_hint, read_ref)
                except ServerError as exc:
                    raise self._undispatched_error(exc) from exc
            elif read_hint is not None:
                self._resolve_surface(read_hint, read_only=True, platform="desktop")

        steps: list[dict[str, Any]] = []
        pinned_surface: str | None = None
        identity: tuple[str, str] | None = None
        first_before: Page | None = None
        first_before_meta: dict[str, Any] | None = None
        last_after_meta: dict[str, Any] | None = None
        initial_page: Page | None = None
        stopped_at: int | None = None
        diff_complete = True
        deferred_extract = False
        final_extraction_error: dict[str, str] | None = None
        batch_started = time.monotonic()

        try:
            sync_out = self._sync_surfaces()
            windows_before = {str(info.get("id") or "") for info in sync_out}
            self._rebind_live_scan = [dict(info) for info in sync_out if info.get("adapter") == "uia"]
            proc_index = getattr(self, "_surface_process_index", None)
            if proc_index is None:
                proc_index = self._surface_process_index = {}
            for info in self._rebind_live_scan:
                proc_index[str(info.get("id"))] = {key: info.get(key) for key in ("pid", "app", "exe_base") if info.get(key)}
        except Exception:
            windows_before = set()
            self._rebind_live_scan = None

        for index, raw in enumerate(actions):
            details: dict[str, Any] = {}
            routing: dict[str, Any] = {}
            raw = dict(expand_wait_step(raw))
            opname = str(raw.get("op") or raw.get("type") or "")
            if opname in {"select", "click"} and "additive" not in raw:
                # A batch of back-to-back plain selects or row clicks is otherwise nonsensical — each
                # would replace the selection the previous step built — so batching them can only mean
                # ctrl+click accumulation, which is exactly what a user does to multi-select rows.
                prior_row_ops = sum(
                    1 for i in range(len(steps))
                    if str(steps[i].get("action") or "") == "select" or steps[i].get("row_click")
                )
                if opname == "select" and prior_row_ops:
                    raw["additive"] = True
                elif opname == "click" and prior_row_ops and pinned_surface:
                    state = self.states.get(pinned_surface)
                    adapter = self._adapter(state) if state is not None else None
                    if isinstance(adapter, DesktopAdapter) and self._row_backed_ref(pinned_surface, raw.get("ref")):
                        raw["additive"] = True
            if opname == "click":
                # The first step is not pinned yet, but its ref names its own surface.
                ref_surface = pinned_surface or str(raw.get("ref") or "").split(":", 1)[0]
                if ref_surface and self._row_backed_ref(ref_surface, raw.get("ref")):
                    details["row_click"] = True

            if opname == "wait":
                # Batch-inline wait: agents otherwise screenshot-poll while apps settle (save dialogs,
                # services starting, repaint after theme changes). Not part of the advertised op enum —
                # the schema stays byte-identical; the desktop act description teaches the shape.
                wait_error = None
                matched = None
                try:
                    state = self.states.get(pinned_surface) if pinned_surface else None
                    if state is None:
                        state = self._resolve_surface(raw.get("surface"), platform=validated_platform)
                        if pinned_surface is None:
                            pinned_surface = state.id
                    adapter = self._adapter(state)
                    ms = raw.get("ms")
                    timeout_ms = raw.get("timeout_ms", 3000)
                    for value, name in ((timeout_ms, "timeout_ms"),):
                        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 30000:
                            raise ServerError("invalid_argument", f"wait {name} must be a number 0-30000")
                    if isinstance(ms, bool) or (ms is not None and not isinstance(ms, (int, float))):
                        raise ServerError("invalid_argument", "wait ms must be a number")
                    if ms is not None and not 0 <= ms <= 30000:
                        raise ServerError("invalid_argument", "wait ms must be a number 0-30000")
                    text = raw.get("text")
                    if ms is not None and text in (None, ""):
                        import time as _t
                        _t.sleep(min(float(ms), 30000) / 1000.0)
                        matched = True
                    elif isinstance(text, str) and text:
                        gone = bool(raw.get("gone"))
                        pred = {"type": "text_gone" if gone else "text_present", "text": text}
                        initial_page = state.page or self._extract(state)
                        last_page = initial_page

                        def matched_now() -> bool:
                            nonlocal last_page
                            last_page = adapter.extract(state.id)
                            # Match against the extracted page text rather than adapter.body_text:
                            # the extraction is already paid for inside the poll loop, and page text
                            # is uniform across adapters that have no body_text fast path.
                            haystack = " ".join(
                                " ".join(filter(None, (el.text, el.value or "", el.context)))
                                for el in last_page.elements
                            )
                            needle = str(pred.get("text", ""))
                            return (needle not in haystack) if pred["type"] == "text_gone" else (needle in haystack)

                        matched = bool(wait_until(matched_now, float(timeout_ms) / 1000.0))
                        commit_page(state, last_page)
                    else:
                        raise ServerError("invalid_argument", 'wait needs ms (plain settle) or text (poll until present; add "gone":true to wait for disappearance)')
                except ServerError as exc:
                    wait_error = {"code": exc.code, "detail": exc.detail}
                if wait_error is not None:
                    steps.append({"index": index, "revision": 0, "action": "wait", "status": "failed", "error": wait_error})
                    stopped_at = index
                    break
                steps.append({
                    "index": index,
                    "revision": self.states.get(pinned_surface).revision if self.states.get(pinned_surface) else 0,
                    "action": "wait",
                    "status": "settled",
                    **({"wait_matched": True} if matched is True else {}),
                    **({"wait_timeout": True} if matched is False else {}),
                })
                continue

            def run_step(raw=raw, index=index, details=details, routing=routing):
                surface_id, revision, clean = self._batch_step_route(raw, pinned_surface, index, platform=validated_platform)
                state = self.states.get(surface_id)
                if detail == "full" and state is not None and state.adapter == "uia":
                    clean["_include_uia_diagnostics"] = True
                routing["surface"] = surface_id
                if clean.get("_surface_rebound") is not None:
                    routing["_surface_rebound"] = clean.pop("_surface_rebound")
                if clean.get("dropped_keys"):
                    routing["dropped_keys"] = clean["dropped_keys"]
                if index == 0:
                    state = self.states.get(surface_id)
                    routing["initial_page"] = state.page if state is not None else None
                return self._execute_action(
                    surface_id, revision, clean, step=details,
                    window_identity=identity if index > 0 else None,
                )

            out = self._call(pinned_surface or "", run_step, tool="act", arguments={"action": raw})
            if pinned_surface is None and routing.get("surface"):
                pinned_surface = str(routing["surface"])
                initial_page = routing.get("initial_page")

            if "error" in out:
                steps.append({
                    "index": index,
                    "revision": out.get("revision", 0),
                    "status": "failed",
                    "error": out["error"],
                })
                stopped_at = index
                recovery = out["error"].get("recovery") if isinstance(out["error"], dict) else None
                undispatched = isinstance(recovery, dict) and recovery.get("dispatched") is False
                if not undispatched and details.get("dispatch_started"):
                    diff_complete = False
                break

            data = out["data"]
            if trailing_read is not None and out.get("surface"):
                pinned_surface = str(out["surface"])
            popup_owner = self._closed_popup_owner(pinned_surface) if pinned_surface else None
            if popup_owner:
                # The step closed the popup it acted in (a menu item or flyout button): the remaining
                # steps and the batch's final read continue on the owner window.
                data = dict(data)
                data["popup_closed"] = {"surface": pinned_surface, "continues_on": popup_owner}
                data.pop("surface_closed", None)
                pinned_surface = popup_owner
            steps.append({"index": index, "revision": out.get("revision", 0), **data})
            if data.get("verified") is not None:
                steps[-1]["verified"] = data["verified"]
            rebound = routing.pop("_surface_rebound", None)
            if rebound is not None:
                steps[-1]["surface_rebound"] = rebound
            ignored = routing.pop("dropped_keys", None)
            if ignored:
                steps[-1]["ignored_keys"] = ignored
            if details.get("row_click"):
                steps[-1]["row_click"] = True
            if first_before is None and details.get("before") is not None:
                first_before = details["before"]
                first_before_meta = details.get("before_meta")
            if details.get("after_meta") is not None:
                last_after_meta = details["after_meta"]
            deferred_extract = bool(details.get("deferred_extract"))
            if index == 0 and identity is None and details.get("before") is not None:
                before = details["before"]
                identity = (before.url, before.title)

            if data.get("result_pending") or data.get("status") == "sent_result_pending":
                diff_complete = False
                deferred_extract = False
                stopped_at = index
                break
            verification = data.get("verification")
            if isinstance(verification, dict) and (verification.get("ok") is False or verification.get("satisfied") is False):
                stopped_at = index
                break
            receipts = data.get("field_receipts")
            if isinstance(receipts, list) and any(isinstance(item, dict) and item.get("ok") is False for item in receipts):
                stopped_at = index
                break
            if data.get("surface_closed"):
                # The window is gone: a deferred final extraction would only be a redundant failing read.
                deferred_extract = False
                if index < len(actions) - 1:
                    stopped_at = index
                    break

        if deferred_extract and pinned_surface:
            state_for_extract = self.states.get(pinned_surface)
            if state_for_extract is not None:
                try:
                    self._extract(state_for_extract)
                except AdapterError as exc:
                    diff_complete = False
                    final_extraction_error = {"code": exc.code, "detail": exc.detail}

        # Non-UIA coordinate tokens die with the batch. UIA retains the pixel frame only; a later
        # click_at must revalidate its captured HWND, process and bounds before using those pixels.
        for touched in {str(step.get("surface") or "") for step in steps if isinstance(step, dict)}:
            touched_state = self.states.get(touched) if touched else None
            if touched_state is not None:
                touched_state.image_revision = None
                if touched_state.adapter != "uia":
                    touched_state.image_frame = None
        state = self.states.get(pinned_surface) if pinned_surface else None
        last_committed = state.page if state is not None else None
        base_page = first_before if first_before is not None else initial_page
        final_diff = None
        if base_page is not None and last_committed is not None:
            adapter_for_diff = self._adapter(state) if state is not None else None
            final_diff = diff_pages(
                base_page, last_committed,
                before_meta=first_before_meta, after_meta=last_after_meta,
                semantic_elements=getattr(adapter_for_diff, "name", "") == "ax",
            )
        uia_batch = bool(state is not None and state.adapter == "uia")
        slim_steps = [self._slim_batch_step(step, uia=uia_batch) for step in steps]
        data: dict[str, Any] = {
            "status": "stopped" if stopped_at is not None else "completed",
            "steps": slim_steps,
            "record_diff": final_diff,
        }
        if uia_batch:
            # Decisive commit lines, evidence-graded per action: "(committed)" only when the final
            # extraction reads back the new value — a settled dispatch is not evidence on Windows,
            # where Qt providers silently discard toggles and combo selections.
            committed_lines = uia_committed_lines(state, last_committed, steps, actions)
            if committed_lines:
                data["committed"] = committed_lines
                unapplied = [line for line in committed_lines if "(not applied" in line]
                # The desktop done self-check reads exactly this: the most recent mutation evidence
                # either still reports a discarded write or it does not. A later clean commit clears it.
                self._last_unapplied_mutations = unapplied
            closed = next((step.get("dialog_closed") for step in reversed(steps) if step.get("dialog_closed")), None)
            if closed:
                data["dialog_closed"] = closed
        if last_committed is not None and isinstance(state.adapter, str) and state.adapter in {"ax", "uia"}:
            # The batch end-state is what the agent would otherwise screenshot to verify: confirm the
            # final mutation step's target plainly against the last extraction.
            for step in reversed(steps):
                if step.get("status") == "failed":
                    continue
                confirm_spec = step.get("confirm_spec") or {}
                if confirm_spec.get("op") in {"type", "replace_text", "set_checked", "select_option", "expand", "click", "click_at", "key", "select", "menu", "scroll", "check", "toggle"}:
                    confirmations = self._state_confirmations(
                        confirm_spec, step.get("confirm_node"), last_committed, uia=state.adapter == "uia",
                    )
                    if confirmations:
                        data["confirmed"] = confirmations
                    break
        # Flail governor for the batch path: single actions track change-free repetition in
        # _act_receipt, but agents batch nearly everything, and a batch whose end-state matches
        # its start state is the same stuck signal. Count consecutive change-free batches per
        # surface and escalate exactly once per threshold crossing.
        if pinned_surface and steps and not any("error" in step for step in steps):
            batch_changed = bool(final_diff and final_diff.get("changed"))
            pinned_state = self.states.get(pinned_surface)
            uia_batch = pinned_state is not None and pinned_state.adapter == "uia"
            pixels = None
            if uia_batch and final_diff is not None and not batch_changed:
                try:
                    pixels = self._pixels_changed(pinned_surface, self._adapter(pinned_state))
                except Exception:
                    pixels = None
            if batch_changed or pixels:
                self._surface_stuck.pop(pinned_surface, None)
                if batch_changed:
                    self._digest_store().pop(pinned_surface, None)
            elif final_diff is not None:
                stuck = self._surface_stuck.get(pinned_surface, 0) + 1
                self._surface_stuck[pinned_surface] = stuck
                if stuck >= 3:
                    data["no_progress"] = {
                        "count": stuck,
                        "warning": (
                            f"after {stuck} consecutive batches on this surface {self._unchanged_evidence(pixels)}. "
                            "Check the current state with screenshot (or ocr/read) before retrying, and try a different input method or control."
                        ) if uia_batch else f"{stuck} consecutive batches on this surface produced no visible state change. The surface is not responding to the input methods tried so far — change strategy fundamentally or declare the task blocked instead of retrying.",
                    }
        if stopped_at is not None:
            data["stopped_at"] = stopped_at
        if not diff_complete:
            data["diff_complete"] = False
        if final_extraction_error is not None:
            data["final_extraction_error"] = final_extraction_error
        detail_value, detail_note = self._detail_value(detail)
        if detail_note is not None:
            data["interpreted_as"] = [detail_note]
        if state is not None and last_committed is not None:
            adapter = self._adapter(state)
            if isinstance(adapter, DesktopAdapter):
                # Desktop trees churn constantly (navigation pane expansion states, focus rectangle
                # items): node-level diff entries are noise the agent cannot act on, and they dominated
                # real batch receipts. The counts stay as a change signal; the facts an agent actually
                # verifies — rows, selection, focus — are carried by post_state below.
                if isinstance(final_diff, dict):
                    data["record_diff"] = {
                        "changed": final_diff.get("changed"),
                        "counts": final_diff.get("counts"),
                        "page_replaced": final_diff.get("page_replaced"),
                    }
                    state.last_diff_entries = final_diff.get("entries")
                    if state.adapter == "uia":
                        # uia keeps the r24-measured shape overall, but state_changes is additive
                        # evidence the receipt otherwise never states: what a display now reads, what
                        # a toggle flipped to. Without it agents re-find or re-snapshot state the diff
                        # already knows — the verification-distrust turn sink. Nothing is dropped.
                        changes = desktop_state_changes(state, last_committed, {"entries": final_diff.get("entries") or []})
                        if changes:
                            data["state_changes"] = changes
            # The batch end-state summary single actions already carry: without it agents verify
            # every batch with a screenshot, and a screenshot costs a full model turn plus permanent
            # image tokens in the growing conversation.
            if isinstance(adapter, DesktopAdapter):
                data["post_state"] = self._desktop_post_state_deduped(state, last_committed)
            else:
                form_controls = receipt_form_controls(state, last_committed)
                if form_controls:
                    data["form"] = form_controls
                if detail_value == "compact" and self._web_batch_navigated(final_diff):
                    self._compact_web_batch_arrival(data, state, base_page, last_committed, final_diff)
            # ax keeps the enriched compact batch receipt measured on macOS. uia keeps the r24-measured
            # branch shape: slim record_diff + post_state + plain confirmations, which is what Windows
            # agents actually trust — the enriched compact shape drops confirmed/windows_opened and
            # pushed agents back to per-act verification screenshots.
            if state.adapter in {"ax", "uia"}:
                last_node = next(
                    (
                        str((step.get("target") or {}).get("node_id"))
                        for step in reversed(steps)
                        if isinstance(step.get("target"), dict) and (step.get("target") or {}).get("node_id")
                    ),
                    None,
                )
                if last_node:
                    readback = self._action_readback(adapter, state, last_node, last_committed, False)
                    if readback:
                        data["readback"] = readback
                if state.adapter == "ax" and detail_value == "compact" and isinstance(adapter, DesktopAdapter):
                    # The step's original verb is part of main's AX batch contract. Some newer
                    # action receipt paths omit it from the per-step data, so restore it from input.
                    for index, step in enumerate(data.get("steps") or []):
                        if index < len(actions) and isinstance(step, dict) and step.get("status") == "settled" and step.get("action") is None:
                            raw_action = actions[index]
                            if isinstance(raw_action, dict):
                                step["action"] = raw_action.get("op") or raw_action.get("type")
                    post = compact_post_state(state, last_committed, base_page)
                    data = compact_desktop_batch_receipt(data, state, last_committed, post, self.session_context.goal)
        elif detail_value == "compact" and self.adapters and all(isinstance(item, DesktopAdapter) and item.name == "ax" for item in self.adapters.values()):
            # Validation can fail before the first step routes to a surface. Desktop-only batches still owe
            # the agent a small actionable error rather than the static operation schema.
            for step in data.get("steps", []):
                if isinstance(step, dict) and isinstance(step.get("error"), dict):
                    step["error"] = compact_desktop_error(step["error"], uia=state is not None and state.adapter == "uia")
        # A batch that opens a window (CTRL+O file dialogs, CTRL+N windows, double-clicked folders)
        # otherwise leaves agents blind to where their input now goes: they keep acting on the old
        # surface or burn a snapshot to discover the new one. Disclose arrivals directly.
        opened = self.windows_opened_since(windows_before, parent_surface=pinned_surface)
        if opened:
            data["windows_opened"] = opened
        if state is not None and state.adapter == "uia":
            typed_action = next((item for item in reversed(actions) if item.get("op") in {"type", "fill"}), None)
            if typed_action is not None:
                pending_dialog = self._pending_dialog_receipt(state, typed_action, None, last_committed or state.page)
                if pending_dialog is not None:
                    data["pending_dialog"] = pending_dialog
            data = compact_uia_act_receipt(data, state.id)
        result_surface = state.id if state is not None else (pinned_surface or "")
        result_revision = state.revision if state is not None else 0
        if trailing_read is not None:
            if stopped_at is not None:
                data["then"] = {"skipped": "batch stopped"}
            else:
                def run_read():
                    read_surface = str(trailing_read.get("surface") or read_ref_surface or result_surface or "") or None
                    if not trailing_read.get("surface") and not read_ref_surface:
                        # Use raw surface ids before UIA receipt compaction, and keep unrelated
                        # browser arrivals as evidence without routing a desktop read to them.
                        opened_windows = opened
                        if isinstance(opened_windows, list) and opened_windows:
                            desktop_windows = [
                                item for item in opened_windows
                                if isinstance(item, dict)
                                and self.states.get(str(item.get("surface") or item.get("id") or "")) is not None
                                and self.states[str(item.get("surface") or item.get("id"))].adapter in {"ax", "uia"}
                            ]
                            target = next((item for item in desktop_windows if item.get("active") is True), None)
                            target = target or next(iter(reversed(desktop_windows)), None)
                            if target is not None:
                                read_surface = str(target.get("surface") or target.get("id") or read_surface)
                    read_state = self._resolve_surface(
                        read_surface, read_only=True, attach_frontmost=True, platform=validated_platform,
                    )
                    if read_state.adapter not in {"ax", "uia"}:
                        raise ServerError("wrong_surface", "desktop batch reads require a desktop surface")
                    read_surface = read_state.id
                    read_op = str(trailing_read.get("op") or trailing_read.get("type") or "").casefold()
                    if read_op == "snapshot":
                        kwargs: dict[str, Any] = {"surface": read_surface}
                        if "budget" in trailing_read:
                            kwargs["budget"] = trailing_read["budget"]
                        if (
                            read_state is state and state is not None and state.adapter == "ax"
                            and state.page is last_committed and last_committed is not None
                            and state.extracted_at >= batch_started
                            and state.extracted_at_mutation == state.mutations
                            and self._ax_page_settled(state)
                            and actions and str(actions[-1].get("op") or actions[-1].get("type") or "").casefold() != "wait"
                            and final_extraction_error is None
                        ):
                            read_envelope = self._snapshot_from_page(state, last_committed, budget=trailing_read.get("budget"))
                        else:
                            read_envelope = self.snapshot(**kwargs)
                    elif read_op == "find":
                        read_envelope = self.find_text(text=str(trailing_read.get("text", trailing_read.get("query"))), surface=read_surface)
                    elif read_op == "ocr":
                        read_envelope = self.ocr(read_surface, trailing_read.get("ref"))
                    else:
                        capture = self.screenshot_image(
                            read_surface,
                            trailing_read.get("ref"),
                            max_side=trailing_read.get("max_side", 1024),
                        )
                        if isinstance(capture, tuple) and len(capture) == 3:
                            screenshot_envelope, image_bytes, mime_type = capture
                            read_envelope = screenshot_envelope
                            data["_then_image_payload"] = {"data": image_bytes, "mime_type": mime_type}
                        else:
                            read_envelope = capture
                    return read_envelope

                read_envelope = self._call(result_surface, run_read, tool="act_read", arguments=trailing_read)
                if "error" in read_envelope:
                    data["then"] = {"kind": read_op, "error": read_envelope.get("error")}
                else:
                    data["then"] = {
                        "kind": read_envelope.get("kind"),
                        "surface": read_envelope.get("surface"),
                        "revision": read_envelope.get("revision"),
                        "data": read_envelope.get("data"),
                    }
                    result_surface = str(read_envelope.get("surface") or result_surface)
                    result_revision = int(read_envelope.get("revision") or result_revision)
        image_payload = data.pop("_then_image_payload", None)
        envelope = self._envelope(result_surface, result_revision, "act", data)
        if isinstance(image_payload, dict):
            envelope["_then_image_payload"] = image_payload
        return envelope

    def _batch_read_adapter(self, actions: list[dict[str, Any]], platform: str | None = None) -> str | None:
        """Resolve a batch's starting adapter without dispatching a step."""
        if not actions:
            return None
        first = actions[0]
        hint = first.get("surface")
        ref = first.get("ref")
        if not isinstance(ref, str):
            fields = first.get("fields") if isinstance(first.get("fields"), list) else []
            ref = next((item.get("ref") for item in fields if isinstance(item, dict) and isinstance(item.get("ref"), str)), None)
        if not hint and isinstance(ref, str):
            try:
                hint = self._uia_ref_registry.surface_for_ref(ref) if SHORT_UIA_REF_RE.fullmatch(ref) else parse_ref(ref)[0]
            except Exception:
                pass
        try:
            return self._resolve_surface(str(hint) if hint else None, read_only=True, attach_frontmost=True, platform=platform).adapter
        except ServerError:
            return None

    def windows_opened_since(self, before_ids: set[str], *, parent_surface: str | None = None) -> list[dict[str, Any]]:
        """Titled surfaces present now that were absent when the caller captured `before_ids`."""
        if not before_ids:
            return []
        try:
            opened = []
            parent = self.states.get(str(parent_surface or ""))
            parent_adapter = self.adapters.get(parent.adapter) if parent else None
            parent_info = getattr(parent_adapter, "_surfaces", {}).get(parent_surface, {}) if parent_adapter else {}
            parent_pid = str(parent_info.get("app") or parent_info.get("pid") or "")
            parent_handle = int(parent_info.get("handle") or 0)
            # Windows-key shell chords (WIN+E, WIN+I) open a window in another process on purpose; the
            # adapter names those surfaces so the process filter below does not hide them.
            shell_opened = set(getattr(parent_adapter, "shell_opened_surfaces", None) or ()) if parent_adapter else set()
            for info in self._sync_surfaces():
                sid = str(info.get("id") or "")
                if sid and sid not in before_ids and str(info.get("title") or "").strip():
                    same_process = bool(parent_pid and str(info.get("app") or info.get("pid") or "") == parent_pid)
                    owner_match = bool(parent_handle and int(info.get("owner_handle") or 0) == parent_handle)
                    if parent and parent.adapter == "uia" and not (same_process or owner_match or sid in shell_opened):
                        continue
                    item: dict[str, Any] = {"surface": sid, "title": str(info.get("title") or "")}
                    if info.get("active") is True:
                        item["active"] = True
                    if info.get("path"):
                        item["path"] = str(info["path"])[:160]
                    rect = info.get("rect") if isinstance(info.get("rect"), list) else []
                    small_window = len(rect) == 4 and 0 < int(rect[2]) - int(rect[0]) <= 900 and 0 < int(rect[3]) - int(rect[1]) <= 700
                    small_dialog = small_window and (owner_match or str(info.get("class_name") or "").casefold() == "#32770")
                    if parent and parent.adapter == "uia" and small_dialog:
                        new_state = self.states.get(sid)
                        if new_state is not None:
                            page = new_state.page
                            if page is None:
                                try:
                                    page = parent_adapter.extract(sid)
                                except Exception:
                                    LOGGER.debug("UIA dialog extraction failed for %s", sid, exc_info=True)
                                if page is not None:
                                    commit_page(new_state, page)
                            if page is not None and len(page.elements) <= 100:
                                def dialog_priority(element: Element) -> tuple[int, int, str]:
                                    label = str(element.text or "").strip().casefold().replace("&", "")
                                    if element.role == "button" and label in {"ok", "save", "apply", "yes", "continue"}:
                                        rank = 0
                                    elif element.role in {"textbox", "searchbox", "combobox"}:
                                        rank = 1
                                    elif element.role == "button" and label in {"cancel", "no"}:
                                        rank = 2
                                    elif element.chrome:
                                        rank = 4
                                    elif element.role == "button":
                                        rank = 3
                                    else:
                                        rank = 2
                                    return rank, element.id, label

                                dialog_elements = sorted(
                                    (element for element in page.elements if element.node_id and not element.chrome and element.role in {
                                        "textbox", "searchbox", "combobox", "checkbox", "radio"
                                    }),
                                    key=dialog_priority,
                                )[:12]
                                controls = []
                                for element in dialog_elements:
                                    control = {
                                        "ref": ref_for_element(new_state, element),
                                        "role": element.role,
                                        "label": element.text[:72],
                                    }
                                    if not element.enabled:
                                        control["enabled"] = False
                                    for key in ("value", "checked", "selected", "expanded"):
                                        value = getattr(element, key)
                                        if value not in (None, ""):
                                            control[key] = str(value)[:100] if key == "value" else value
                                    controls.append(control)
                                buttons = [
                                    {"ref": ref_for_element(new_state, element), "role": element.role, "label": element.text[:72]}
                                    for element in sorted(page.elements, key=dialog_priority)
                                    if element.role == "button" and element.node_id and element.text
                                ]
                                requested_extension = getattr(self, "_save_as_requested_extension", {}).get(str(parent_surface or ""))
                                if requested_extension:
                                    from grounder_tool.server.desktop_file_panel import windows_save_format_buttons

                                    buttons, format_next_call = windows_save_format_buttons(buttons, requested_extension)
                                    if format_next_call is not None:
                                        item["next_call"] = format_next_call
                                        self._save_as_requested_extension.pop(str(parent_surface or ""), None)
                                if controls:
                                    item["controls"] = controls
                                if buttons:
                                    item["buttons"] = buttons
                    opened.append(item)
            if parent and parent.adapter == "uia":
                # A modal dialog the listing filter has not surfaced yet (or never lists) still owns the
                # input now: disclose it from the owner's blocked state.
                probe = getattr(parent_adapter, "modal_dialog_for", None)
                modal = probe(str(parent_surface)) if callable(probe) else None
                if isinstance(modal, dict) and modal.get("surface") and modal["surface"] not in before_ids:
                    if not any(entry.get("surface") == modal["surface"] for entry in opened):
                        opened.insert(0, {key: value for key, value in modal.items() if value not in (None, "", [])})
            return opened[:3]
        except Exception:
            return []

    def current_window_ids(self) -> set[str]:
        try:
            return {str(info.get("id") or "") for info in self._sync_surfaces()}
        except Exception:
            return set()

    # ---- wait ----------------------------------------------------------------------------

    def wait_for(self, surface: str, predicate: dict[str, Any], timeout_ms: int = 3000) -> dict[str, Any]:
        def impl():
            state = self._state(surface)
            pred = normalise_predicate(predicate)
            if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or timeout_ms < 0 or timeout_ms > 120_000:
                raise ServerError("invalid_argument", "timeout_ms must be an integer between 0 and 120000")
            adapter = self._adapter(state)
            if not adapter.capabilities.get("wait"):
                raise ServerError("unsupported", f"adapter {adapter.name} does not implement waiting")
            initial_page = state.page or self._extract(state)
            initial_fp = fingerprint_page(initial_page)
            initial_surfaces = {item["id"] for item in self._sync_surfaces()}
            last_page = initial_page

            def matched() -> bool:
                nonlocal last_page
                last_page = adapter.extract(state.id)
                return wait_match(state, adapter, last_page, pred, initial_fp, initial_surfaces, self._sync_surfaces)

            matched_value = bool(wait_until(matched, timeout_ms / 1000))
            commit_page(state, last_page)
            text, tokens = self.views.short_view(state, last_page, budget=120)
            data = {"matched": matched_value, "timeout": not matched_value, "predicate": pred, "view": text, "view_tokens": tokens}
            return self._envelope(surface, state.revision, "wait_for", data)

        return self._call(surface, impl)

    # ---- sandboxed code mode ------------------------------------------------------------------

    def run(self, script: str) -> dict[str, Any]:
        return self._call("", lambda: run_script(self, script), tool="run", arguments={"script": script})

    # ---- typed completion --------------------------------------------------------------------

    def _desktop_uncommitted_issues(self, state: SurfaceState, active: dict[str, Any] | None) -> list[dict[str, Any]]:
        """Observable uncommitted state at done time, in what the GUI itself already shows.

        Three honest signals, all visible facts rather than task knowledge: the document carries a
        dirty marker, a confirmation prompt is still open, or the most recent mutation evidence
        reported the write discarded with no recovery since. Blocking at most once is enforced by
        the caller's _done_check_blocked latch, exactly like the web checks.
        """
        issues: list[dict[str, Any]] = []
        page = state.page
        title = str((active or {}).get("title") or (page.title if page else "") or "")
        if page is not None and getattr(page, "document_edited", None) is True:
            issues.append({"kind": "dirty_document", "detail": "the document is marked edited; save or deliberately discard it before finishing"})
        elif title.lstrip().startswith(("*", "\u2022")):
            issues.append({"kind": "dirty_document", "detail": f"the window title {title[:60]!r} carries a dirty marker; save or deliberately discard before finishing"})
        elif state.adapter == "uia" and uia_title_marks_unsaved(title):
            issues.append({"kind": "dirty_document", "detail": f"the window title {title[:60]!r} shows the document is unsaved; save it (or deliberately discard) before finishing"})
        elif state.adapter == "uia" and page is not None and any(uia_text_marks_unsaved(el.text) for el in page.elements):
            issues.append({"kind": "dirty_document", "detail": "the window's status shows the document has unsaved changes; save it (or deliberately discard) before finishing"})
        if page is not None:
            confirm_labels = {"save", "don't save", "dont save", "yes", "no", "cancel", "discard", "keep"}
            buttons = [str(el.text or "").strip().casefold() for el in page.elements if el.role == "button"]
            hits = sorted({label for label in buttons if label in confirm_labels})
            edits = [el for el in page.elements if el.role in {"edit", "document", "combobox"}]
            # A small dialog whose entire content is a prompt plus confirmation buttons is an
            # unanswered commit decision — the classic unsaved-changes modal. File save/open dialogs
            # carry edit fields and are ordinary workflow, never this.
            if len(hits) >= 2 and not edits:
                issues.append({"kind": "modal_open", "detail": f"a confirmation prompt is still open ({', '.join(hits[:4])}); answer it before finishing"})
        unapplied = getattr(self, "_last_unapplied_mutations", None) or []
        if unapplied:
            issues.append({"kind": "mutation_not_applied", "detail": f"the last mutation evidence reported the write did not land: {unapplied[0][:120]}"})
        return issues[:3]

    def done(self, result: dict[str, Any], schema: dict[str, Any] | None = None, check: bool = False) -> dict[str, Any]:
        def impl():
            if not isinstance(check, bool):
                raise ServerError("invalid_argument", "check must be a boolean")
            embedded_schema = result.get("schema") if isinstance(result, dict) else None
            answer_schema = schema if schema is not None else embedded_schema
            _, interpretation_note = interpret_common_done_shape(result)
            validated = normalise_done(result)
            corrected = False
            field_errors: list[dict[str, Any]] = []
            schema_notes: list[dict[str, Any]] = []
            if answer_schema is not None and validated["type"] == "completed" and not self._untyped_done_rejected:
                # The caller's contract needs a typed object; a bare `completed` would be recorded as no answer at all.
                self._untyped_done_rejected = True
                properties = answer_schema.get("properties") if isinstance(answer_schema, dict) else None
                fields = list(properties) if isinstance(properties, dict) else []
                detail = (
                    "not submitted yet: this task requires a typed answer object, also for a navigation outcome; "
                    "call done with result={\"answered\": {...}}" + (f" and fields {', '.join(fields[:12])}" if fields else "")
                )
                # A blocked receipt, not an error: hosts end the session on a done error, which recorded the bare
                # `completed` as the final (empty) answer although this receipt says nothing was submitted.
                return self._envelope("", 0, "done", {
                    "acknowledged": False,
                    "check": {"ok": False, "issues": [{
                        "kind": "typed_answer_required", "severity": "block", "detail": detail,
                        "required_fields": fields[:12],
                    }]},
                    "message": detail,
                    "next": "Not submitted yet. Call done again with the typed answer.",
                })
            if answer_schema is not None and validated["type"] == "answered":
                given_value = validated["value"]
                lenient_value, schema_notes = lenient_answer_value(validated["value"], answer_schema)
                value, field_errors, corrected = validate_answer_schema(lenient_value, answer_schema)
                corrected = corrected or lenient_value != validated["value"]
                validated["value"] = value
                if field_errors:
                    exact = "; ".join(
                        f"{item.get('path', '$')} {item.get('message', 'is invalid')}"
                        for item in field_errors[:4]
                    )
                    example = corrected_answer_example(value, answer_schema, field_errors)
                    example = nest_bare_answer_example(lenient_answer_value(given_value, {})[0], example, answer_schema)
                    if not self._schema_done_rejected:
                        # Once per session the rejection is a blocked receipt: hosts end the session on a done
                        # error, and every recorded schema error was scored as a failed attempt.
                        self._schema_done_rejected = True
                        detail = f"not submitted yet: the typed answer does not satisfy the task schema: {exact}"
                        return self._envelope("", 0, "done", {
                            "acknowledged": False,
                            "check": {"ok": False, "issues": [{
                                "kind": "answer_schema", "severity": "block", "detail": detail,
                                "field_errors": field_errors[:6],
                            }]},
                            "message": detail,
                            "corrected_call": {"tool": "done", "arguments": {"result": {"answered": example}}},
                            "next": "Not submitted yet. Call done again with an answer that fits the schema.",
                        })
                    raise ServerError(
                        "invalid_result",
                        f"the typed answer does not satisfy the task schema: {exact}",
                        {
                            "reason": exact,
                            "field_errors": field_errors,
                            "corrected_value": value,
                            "corrected_call": {"tool": "done", "arguments": {"result": {"answered": example}}},
                            "valid_options": {"done_kinds": ["answered", "completed", "blocked", "not_found"]},
                        },
                    )
            surfaces = self._sync_surfaces()
            primary = [item for item in surfaces if not item.get("auxiliary")]
            active = next((item for item in surfaces if item.get("active")), (primary or surfaces)[0] if surfaces else None)
            surface = active["id"] if active else ""
            state = self.states.get(surface) if active else None
            check_payload = None
            pending_dialog_warning = self._pending_dialog_warning(state)
            desktop = state is not None and isinstance(self._adapter(state), DesktopAdapter)
            web = state is not None and not desktop
            contract_schema = answer_schema if answer_schema is not None else self.session_context.output_schema
            if check:
                page = state.page if state is not None else None
                if page is None and state is not None:
                    try:
                        page = self._extract(state)
                    except Exception:
                        page = None
                check_payload = done_check_payload(
                    validated, page, state, self._evidence_index, self._detail_navigation,
                    answer_schema=contract_schema, web=web,
                    goal=str(self.session_context.goal or ""),
                )
            else:
                duplicate = duplicate_answer_issue(validated, self._evidence_index)
                if duplicate is not None:
                    check_payload = {"ok": False, "issues": [duplicate]}
                elif web and not self._done_check_blocked:
                    not_found = not_found_status_issue(validated, contract_schema)
                    if not_found is None:
                        page = state.page if state is not None else None
                        not_found = navigation_not_found_issue(
                            validated, page, state, self._detail_navigation, str(self.session_context.goal or ""),
                        )
                    if not_found is not None:
                        check_payload = {"ok": False, "issues": [not_found]}
            # Run this after the optional page extraction. A generic check may add
            # warnings or blockers, but must never clear a pending desktop edit.
            if desktop:
                desktop_issues = self._desktop_uncommitted_issues(state, active)
                if desktop_issues:
                    check_payload = check_payload or {}
                    check_payload.update(
                        ok=False, desktop=True,
                        issues=desktop_issues + check_payload.get("issues", []),
                    )
            revision = state.revision if state is not None else 0
            blocked = bool(check_payload and check_payload.get("ok") is False)
            already_blocked = self._done_check_blocked
            if blocked and not already_blocked:
                self._done_check_blocked = True
                data = {
                    "acknowledged": False,
                    "check": check_payload,
                    "next": "Not submitted yet. Fix the issues or keep your answer, then call done again; the next done is always accepted.",
                }
                if pending_dialog_warning is not None:
                    data["warnings"] = [pending_dialog_warning]
                for issue in check_payload.get("issues", []):
                    if issue.get("kind") == "page_transcription":
                        data["message"] = PAGE_TRANSCRIPTION_MESSAGE
                        break
                    if issue.get("kind") in {"duplicate_answer_items", "wrong_final_page", "not_found_status", "confirm_final_page", "navigation_not_found"}:
                        data["message"] = issue.get("detail")
                        break
                return self._envelope(surface, revision, "done", data)
            self.done_result = validated
            data = {"acknowledged": True, "result": validated}
            if pending_dialog_warning is not None:
                data["warnings"] = [pending_dialog_warning]
            if check_payload is not None:
                if blocked and already_blocked:
                    check_payload = {**check_payload, "enforced": False}
                data["check"] = check_payload
            notes = [interpretation_note] if interpretation_note is not None else []
            notes.extend(schema_notes)
            if notes:
                data["interpreted_as"] = notes
            if answer_schema is not None:
                data["schema_validated"] = validated["type"] == "answered"
                data["corrected"] = corrected
                data["field_errors"] = field_errors
            if self.answer_format_enabled and validated["type"] == "answered":
                schema_for_cues = answer_schema if answer_schema is not None else self.session_context.output_schema
                format_notes = answer_format_notes(
                    validated["value"], schema_for_cues, self.session_context.goal, self._answer_format_analyses,
                )
                if format_notes:
                    data["answer_format_notes"] = format_notes
            return self._envelope(surface, revision, "done", data)

        return self._call("", impl)


__all__ = ["GrounderCore", "Safety", "SafetyPolicy", "ServerError", "SurfaceState"]
