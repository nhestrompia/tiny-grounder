"""Platform-neutral orchestration for the revisioned tiny-grounder MCP contract."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import replace
from typing import Any
from urllib.parse import urlparse

from grounder.records import Element, Page
from grounder_tool.query import QueryError
from grounder_tool.rankers import ExactRanker, Ranker
from grounder_tool.server.actions import action_alternatives, REF_ACTION_KEYS, normalise_action
from grounder_tool.server.answer_format import analyze_collection, compact_answer_format, result_row_keys
from grounder_tool.server.answer_notes import answer_format_notes
from grounder_tool.server.adapter import AdapterError, SurfaceAdapter
from grounder_tool.server.binder import BINDER_ROW_BATCH, Binder, BindingRequest, GoalContext, compact_binding, merge_binding_results
from grounder_tool.server.collection_identity import remember_collection_aliases
from grounder_tool.server.code_mode import run_script
from grounder_tool.server.completion import corrected_answer_example, interpret_common_done_shape, lenient_answer_value, normalise_done, validate_answer_schema
from grounder_tool.server.snapshot import compact_post_state
from grounder_tool.server.snapshot_first import SnapshotOperationsMixin
from grounder_tool.server.population_cache import StaticPopulationCache
from grounder_tool.server.query_api import QueryOperationsMixin
from grounder_tool.server.diff import diff_pages
from grounder_tool.server.errors import ServerError
from grounder_tool.server.find import FindService
from grounder_tool.server.form_fill import resolve_fill_fields
from grounder_tool.server.refs import (
    SurfaceState,
    ref_for_element,
    commit_page,
    fingerprint_page,
    stale_recovery,
    validate_ref,
)
from grounder_tool.server.recovery import enrich_error_payload
from grounder_tool.server.redaction import Safety
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.serialization import jsonable
from grounder_tool.server.traverse import CursorStore
from grounder_tool.server.view import ViewService
from grounder_tool.server.waitops import normalise_predicate, wait_match
from grounder_tool.server.waits import wait_until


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
        self.code_timeout_seconds = None if code_timeout_seconds is None else float(code_timeout_seconds)
        self.states: dict[str, SurfaceState] = {}
        self.cursors = CursorStore(max_size=max_cursors)
        self.population_captures: dict[str, tuple[Collection, dict[str, Any]]] = {}
        self.static_population_cache = StaticPopulationCache()
        self.max_population_captures = 16
        self.done_result: dict[str, Any] | None = None
        self._action_failures: dict[tuple[str, int, str], dict[str, Any]] = {}
        self.views = ViewService(self._extract, instrument_timing=instrument_timing)
        self.finder = FindService(self._extract, self.views, self.ranker)
        self.binder = binder
        self.session_context = session_context or GoalContext()
        self.answer_format_enabled = bool(answer_format)
        self._answer_format_analyses: list[dict[str, Any]] = []

    # ---- goal context and evidence binding --------------------------------------------

    def context(self, goal: str | None = None, output_schema: dict[str, Any] | None = None,
                current_date: str | None = None, clear: bool = False) -> dict[str, Any]:
        def impl():
            try:
                self.session_context.update(
                    goal=goal, output_schema=output_schema, current_date=current_date, clear=bool(clear),
                )
            except ValueError as exc:
                raise ServerError("invalid_argument", str(exc)) from exc
            data = self.session_context.to_dict()
            data["binder_configured"] = self.binder is not None
            data["storage_only_without_binder"] = self.binder is None
            return self._envelope("", 0, "context", data)

        return self._call("", impl, tool="context", arguments={
            "goal": goal, "output_schema": output_schema, "current_date": current_date, "clear": clear,
        })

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
        out = {"surface": surface, "revision": revision, "kind": kind, "data": self.safety.redact(jsonable(data))}
        if next_ is not None:
            out["next"] = next_
        return out

    def _error_envelope(self, surface: str, error: ServerError, *, tool: str = "", arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        revision = self.states.get(surface, SurfaceState(surface, "", "")).revision if surface else 0
        payload = {
            "code": error.code,
            "detail": error.detail,
            **({"recovery": error.recovery} if error.recovery is not None else {}),
        }
        payload = enrich_error_payload(payload, tool=tool, arguments=arguments)
        return {
            "surface": surface,
            "revision": revision,
            "error": self.safety.redact(jsonable(payload)),
        }

    def _call(self, surface: str, fn, *, tool: str = "", arguments: dict[str, Any] | None = None):
        try:
            return fn()
        except ServerError as exc:
            return self._error_envelope(surface, exc, tool=tool, arguments=arguments)
        except AdapterError as exc:
            return self._error_envelope(surface, ServerError(exc.code, exc.detail), tool=tool, arguments=arguments)
        except QueryError as exc:
            recovery = {"available_columns": exc.available_columns} if exc.available_columns else None
            return self._error_envelope(surface, ServerError(exc.code, exc.detail, recovery), tool=tool, arguments=arguments)
        except Exception as exc:  # keep one bad tool call from killing the stdio server
            return self._error_envelope(surface, ServerError("internal_error", f"{type(exc).__name__}: {exc}"), tool=tool, arguments=arguments)

    # ---- surfaces and revisions ------------------------------------------------------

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
                    self.states[sid] = SurfaceState(sid, adapter.name, str(info.get("kind", "surface")))
        return out

    def _state(self, surface: str) -> SurfaceState:
        self._sync_surfaces()
        state = self.states.get(surface)
        if state is None or state.adapter not in self.adapters:
            known = sorted(self.states)
            raise ServerError("unknown_surface", f"unknown surface {surface!r}; known surfaces: {known}")
        return state

    def _adapter(self, state: SurfaceState) -> SurfaceAdapter:
        return self.adapters[state.adapter]

    def _extract(self, state: SurfaceState, *, commit: bool = True) -> Page:
        page = self._adapter(state).extract(state.id)
        if commit:
            commit_page(state, page)
            remember_collection_aliases(state, page)
        return page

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
        present = [(key, value) for key, value in target.items() if value not in (None, "")]
        if len(present) != 1 or present[0][0] not in {"url", "surface", "app", "document", "window", "menu"}:
            raise ServerError("invalid_argument", "target must contain exactly one of url, surface, app, document, window or menu")
        return str(present[0][0]), str(present[0][1])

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
            return self._envelope(sid, state.revision, "open", {"surface": surface_info, "destination": destination, "view": view})

        return self._call("", impl)

    # ---- observe/find -----------------------------------------------------------------

    def observe(self, surface: str, goal: str = "", view: str = "auto", root: str | None = None, budget: int = 400, next: str | None = None) -> dict[str, Any]:
        def impl():
            state = self._state(surface)
            data = self.views.observe_data(state, self._adapter(state), goal, view, root, budget, next)
            return self._envelope(surface, state.revision, "observe", data)

        return self._call(surface, impl)

    def find(self, surface: str, subgoal: str, root: str | None = None, k: int = 5) -> dict[str, Any]:
        def impl():
            state = self._state(surface)
            data = self.finder.find_data(state, self._adapter(state), subgoal, root, k)
            return self._envelope(surface, state.revision, "find", data)

        return self._call(surface, impl)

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

    def _record_validation_failure(self, surface: str, revision: int, action: dict[str, Any], exc: ServerError) -> ServerError:
        key = self._validation_failure_key(surface, revision, action)
        previous = self._action_failures.get(key)
        count = int((previous or {}).get("count", 0)) + 1
        self._action_failures[key] = {"code": exc.code, "count": count}
        if count < 2 or not previous or previous.get("code") != exc.code:
            return exc
        recovery = dict(exc.recovery) if isinstance(exc.recovery, dict) else {}
        base_action = str(recovery.get("action") or "change strategy or report the step blocked")
        recovery.update({
            "repeated_failure": True,
            "failure_count": count,
            "action": f"{base_action}; the same validated action has already failed without dispatch, so do not retry it unchanged",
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

    def _resolve_action_target(
        self,
        state: SurfaceState,
        adapter: SurfaceAdapter,
        before_page: Page,
        spec: dict[str, Any],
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
            )
            spec = dict(spec)
            spec["fields"] = resolved_fields
        elif spec.get("ref"):
            target_element, resolution, node = validate_ref(
                state,
                adapter,
                str(spec["ref"]),
                lambda stale: self._stale_recovery(state, stale),
            )
            if resolution.get("re_resolved"):
                spec = dict(spec)
                spec["ref"] = ref_for_element(state, target_element)
                spec["re_resolved"] = True
        elif spec["op"] in REF_ACTION_KEYS:
            raise ServerError("invalid_argument", f"{spec['op']} requires a ref")
        return spec, node, resolution

    @staticmethod
    def _validate_click_at(state: SurfaceState, revision: int, spec: dict[str, Any]) -> None:
        if state.image_revision != revision:
            raise ServerError(
                "unsupported",
                "coordinate actions require the revision returned by observe(view=image)",
                {"action": "capture a fresh image and click within that revision"},
            )
        frame = state.image_frame or {}
        viewport = frame.get("viewport") or []
        x, y = float(spec["x"]), float(spec["y"])
        if len(viewport) == 2 and not (0 <= x < float(viewport[0]) and 0 <= y < float(viewport[1])):
            raise ServerError(
                "invalid_bounds",
                f"coordinates ({x:g}, {y:g}) are outside the image viewport {viewport}",
                {"action": "capture a fresh image and choose coordinates inside its viewport"},
            )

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

    def _prepare_action(self, surface: str, revision: int, action: dict[str, Any]):
        state = self._state(surface)
        spec = normalise_action(action)
        self._validate_revision_type(revision)
        adapter = self._adapter(state)
        before_page = self._refresh_action_page(state, adapter)
        self._validate_committed_revision(revision, state)
        if not adapter.capabilities.get(spec["op"]):
            raise ServerError("unsupported", f"adapter {adapter.name} does not implement {spec['op']}")
        spec, node, resolution = self._resolve_action_target(state, adapter, before_page, spec)
        if spec["op"] == "click_at":
            self._validate_click_at(state, revision, spec)
        self._validate_action_target(spec, resolution)
        self._remember_action_secrets(state, adapter, spec, resolution)
        return state, spec, before_page, adapter, node, resolution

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
    def _relevant_collections(state: SurfaceState, page: Page, record_diff: dict[str, Any]) -> list[dict[str, Any]]:
        changed_ids = {
            str(entry.get("collection"))
            for entry in record_diff.get("entries", [])
            if entry.get("collection") and entry.get("type") in {"added", "changed"}
        }
        if record_diff.get("page_replaced"):
            changed_ids.update(collection.id for collection in page.collections)
        handles = {collection_id: handle for handle, collection_id in state.handles.items()}
        relevant = []
        for collection in page.collections:
            if collection.id not in changed_ids:
                continue
            coverage = collection.coverage or {}
            relevant.append({
                "handle": handles.get(collection.id, collection.id),
                "id": collection.id,
                "label": collection.label,
                "kind": collection.kind,
                "state": coverage.get("state", "loaded"),
                "rows_visible": len(collection.rows),
                "total": coverage.get("total"),
                "complete": bool(coverage.get("complete", True)),
            })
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
        try:
            outcome = adapter.dispatch(state.id, spec, node)
        except AdapterError as exc:
            previous = self._action_failures.get(failure_key)
            count = int((previous or {}).get("count", 0)) + 1
            self._action_failures[failure_key] = {"code": exc.code, "count": count}
            recovery: dict[str, Any] = {
                "dispatched": "unknown",
                "outcome": "outcome unknown; refresh the surface without repeating the action",
            }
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
    ) -> tuple[Page | None, bool, dict[str, Any] | None]:
        try:
            return self._extract(state), False, None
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
    def _action_readback(adapter: SurfaceAdapter, state: SurfaceState, node: str | None, surface_closed: bool) -> dict[str, Any]:
        readback: dict[str, Any] = {}
        if node and not surface_closed:
            now = adapter.resolve(state.id, node)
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
            "readback": self._action_readback(adapter, state, node, surface_closed),
            "selected_elements": self._selected_elements(state, page),
            "view": text,
            "view_tokens": tokens,
        }

    @staticmethod
    def _add_outcome_receipts(data: dict[str, Any], outcome: dict[str, Any], spec: dict[str, Any], node: str | None) -> None:
        if outcome.get("verification") is not None:
            data["verification"] = outcome["verification"]
        if outcome.get("field_receipts") is not None:
            data["field_receipts"] = outcome["field_receipts"]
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
    ) -> dict[str, Any]:
        before_meta, after_meta = outcome.get("before", {}), outcome.get("after", {})
        record_diff = diff_pages(before_page, page, before_meta=before_meta, after_meta=after_meta)
        data = self._base_action_receipt(state, adapter, spec, node, page, record_diff, surface_closed)
        self._add_outcome_receipts(data, outcome, spec, node)
        self._add_change_receipts(data, before_page, page, before_meta, after_meta, record_diff)
        collections = self._relevant_collections(state, page, record_diff)
        if collections:
            data["collections"] = collections
            data["collection"] = collections[0]
        data["post_state"] = compact_post_state(state, page, before_page)
        return data

    def _act_target(self, surface: str, revision: int, action: dict[str, Any]) -> dict[str, Any]:
        def impl():
            try:
                state, spec, before_page, adapter, node, resolution = self._prepare_action(surface, revision, action)
            except ServerError as exc:
                undispatched = self._undispatched_error(exc)
                raise self._record_validation_failure(surface, revision, action, undispatched) from exc
            except AdapterError as exc:
                raise ServerError(exc.code, exc.detail, {"dispatched": False}) from exc
            outcome = self._dispatch_with_failure_accounting(state, adapter, spec, node, resolution)
            self._action_failures.pop(self._validation_failure_key(surface, revision, action), None)
            page, surface_closed, pending = self._post_dispatch_page(surface, state, before_page, spec["op"])
            if pending is not None:
                return pending
            data = self._act_receipt(state, adapter, spec, node, before_page, page, outcome, surface_closed)
            if resolution and resolution.get("re_resolved"):
                data["resolution"] = {
                    "re_resolved": True,
                    "identity_match": resolution.get("identity_match"),
                    "original_ref": resolution.get("original_ref"),
                }
            return self._envelope(surface, state.revision, "act", data)

        return self._call(surface, impl, tool="act", arguments={"action": action})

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

    def done(self, result: dict[str, Any], schema: dict[str, Any] | None = None) -> dict[str, Any]:
        def impl():
            embedded_schema = result.get("schema") if isinstance(result, dict) else None
            answer_schema = schema if schema is not None else embedded_schema
            _interpreted_shape, interpretation_note = interpret_common_done_shape(result)
            validated = normalise_done(result)
            corrected = False
            field_errors: list[dict[str, Any]] = []
            schema_notes: list[dict[str, Any]] = []
            if answer_schema is not None and validated["type"] == "answered":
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
            self.done_result = validated
            surfaces = self._sync_surfaces()
            active = next((item for item in surfaces if item.get("active")), surfaces[0] if surfaces else None)
            surface = active["id"] if active else ""
            revision = self.states.get(surface, SurfaceState(surface, "", "")).revision if active else 0
            data = {"acknowledged": True, "result": validated}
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
