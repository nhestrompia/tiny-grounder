"""Desktop batch reads are validated before dispatch and executed after the mutation receipt.

A trailing read can fail independently. Only a snapshot of the same, settled AX
page can skip extraction. Standalone reads keep their ordinary freshness rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from grounder.records import Page
from grounder_tool.server.actions import normalise_action
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.errors import ServerError
from grounder_tool.server.refs import (
    COMPACT_REF_RE, REF_RE, SHORT_UIA_REF_RE, SurfaceState, expand_ref, make_ref, parse_ref, uia_identity_matches,
)
from grounder_tool.server.snapshot import validate_snapshot_budget
from grounder_tool.server.visual import validate_mcp_max_side

_READ_OPS = frozenset({"snapshot", "find", "screenshot", "ocr"})


@dataclass(frozen=True, slots=True)
class BatchSnapshot:
    """Identity and generation of an AX page committed during a completed batch."""

    state: SurfaceState
    page: Page
    revision: int
    mutations: int
    extracted_at: float
    walk_generation: int

    @classmethod
    def capture(
        cls, state: SurfaceState | None, page: Page | None, initial_ax_walk: int,
        actions: list[dict[str, Any]], extraction_error: dict[str, str] | None,
    ) -> BatchSnapshot | None:
        if state is None or state.adapter != "ax" or page is None or page is not state.page:
            return None
        if not actions or extraction_error is not None or state.ax_walk_generation <= initial_ax_walk:
            return None
        # A wait can change the observed UI without updating the mutation count.
        if _operation(actions[-1]) == "wait" or state.extracted_at_mutation != state.mutations:
            return None
        return cls(state, page, state.revision, state.mutations, state.extracted_at, state.ax_walk_generation)

    def matches(self, target: SurfaceState, latest_ax_walk: int) -> bool:
        """Surface resolution can refresh the inventory or invalidate the captured page."""
        return (
            target is self.state and target.page is self.page and target.revision == self.revision
            and latest_ax_walk == self.walk_generation == target.ax_walk_generation
            and target.extracted_at == self.extracted_at
            and target.mutations == target.extracted_at_mutation == self.mutations
        )


def _operation(item: dict[str, Any]) -> str:
    return str(item.get("op") or item.get("type") or "").casefold()


def read_surface(
    explicit: str | None, batch_surface: str, opened: list[dict[str, Any]], states: dict[str, SurfaceState],
) -> str | None:
    """Only a uniquely active desktop arrival may override the implicit batch target."""
    if explicit:
        return explicit
    active = set()
    for item in opened or []:
        if not isinstance(item, dict) or item.get("active") is not True:
            continue
        target = states.get(str(item.get("surface") or item.get("id") or ""))
        if target is not None and target.adapter in {"ax", "uia"}:
            active.add(target.id)
    if len(active) == 1:
        return next(iter(active))
    return batch_surface or None


class DesktopBatchReadsMixin:
    """Routing and receipt handling shared by macOS and Windows act batches."""

    def _probe_batch_surface(self, surface: str | None, platform: str | None = "desktop") -> SurfaceState:
        """Inspect existing surfaces without attaching a window or changing the mutation target."""
        return self._resolve_surface(surface, read_only=True, platform=platform, remember_selection=False)

    def _batch_surface_hint(self, first: dict[str, Any]) -> str | None:
        """A concrete surface takes priority. A qualified ref overrides a focus alias."""
        hint = first.get("surface")
        if hint not in (None, "current", "active"):
            return str(hint)
        # Match _batch_step_route's canonicalization, including nested/scalar click aliases.
        action = first
        op = _operation(first)
        if op not in _READ_OPS and op != "wait":
            payload = {key: value for key, value in first.items() if key not in {"surface", "revision"}}
            try:
                action = normalise_action(payload, allow_focused_type=True)
            except ServerError:
                # Row shorthand cannot be expanded until the surface is known.
                pass
        ref = action.get("ref")
        if not isinstance(ref, str):
            fields = action.get("fields") if isinstance(action.get("fields"), list) else []
            ref = next((item.get("ref") for item in fields if isinstance(item, dict) and isinstance(item.get("ref"), str)), None)
        if isinstance(ref, str) and (SHORT_UIA_REF_RE.fullmatch(ref) or REF_RE.fullmatch(ref)):
            return self._action_ref_surface(ref)
        return hint

    def _batch_read_adapter(self, actions: list[dict[str, Any]], platform: str | None = None) -> str | None:
        """Resolve a batch's starting adapter without dispatching a step."""
        if not actions:
            return None
        try:
            return self._probe_batch_surface(self._batch_surface_hint(actions[0]), platform).adapter
        except ServerError:
            return None

    def _check_batch_crop(self, surface: str | None, ref: str) -> str:
        """Reject known-invalid crop targets before a write. The capture still checks the live tree."""
        identity = revision = None
        if SHORT_UIA_REF_RE.fullmatch(ref):
            target, node, identity = self._uia_ref_registry.resolve(ref)
        else:
            if COMPACT_REF_RE.fullmatch(ref) and not REF_RE.fullmatch(ref):
                ref = expand_ref(ref, self._probe_batch_surface(surface).id)
            target, revision, node = parse_ref(ref)
        # Match _visual_target: only a concrete surface can contradict a qualified ref.
        state = self._probe_batch_surface(target if surface in (None, "current", "active") else surface)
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

    def _preflight_batch_read(
        self, actions: list[dict[str, Any]], platform: str | None,
    ) -> dict[str, Any] | None:
        """Validate a desktop batch's optional read before the first write, including its target."""
        reads = [
            (index, op) for index, item in enumerate(actions)
            if (op := _operation(item)) in _READ_OPS
        ]
        if not reads:
            return None
        if not self._desktop_only() and self._batch_read_adapter(actions, platform=platform) not in {"ax", "uia"}:
            if not self._multi_platform() or len(actions) == 1:
                return None
            # An ambiguous first step can still become a desktop write at dispatch.
            # Never let a mixed batch fall through to per-step validation after a write.
            raise ServerError("invalid_argument", "batch read steps require a desktop target", {"dispatched": False})
        if len(reads) != 1 or reads[0][0] != len(actions) - 1:
            raise ServerError(
                "invalid_argument", "read steps (snapshot/find/screenshot/ocr) are allowed only as the last step of a batch",
                {"dispatched": False},
            )
        op = reads[0][1]
        read = dict(actions[-1], op=op)
        try:
            if op == "snapshot":
                if set(read) - {"op", "type", "budget", "surface"}:
                    raise ServerError("invalid_argument", "snapshot read step accepts only budget and surface")
                if read.get("budget") is not None:
                    validate_snapshot_budget(read["budget"])
            elif op == "find":
                if set(read) - {"op", "type", "text", "query", "surface"}:
                    raise ServerError("invalid_argument", "find read step accepts text/query and surface")
                query = read.get("text", read.get("query"))
                if not isinstance(query, str) or not query.strip():
                    raise ServerError("invalid_argument", "find read step requires non-empty text or query")
                read["text"] = query
            elif op == "screenshot":
                if set(read) - {"op", "type", "surface", "ref", "max_side"}:
                    raise ServerError("invalid_argument", "screenshot read step accepts surface, ref and max_side")
                validate_mcp_max_side(read.get("max_side", 1024))
            elif set(read) - {"op", "type", "surface", "ref"}:
                raise ServerError("invalid_argument", "ocr read step accepts surface and ref")
            surface, ref = read.get("surface"), read.get("ref")
            if surface is not None and (not isinstance(surface, str) or not surface.strip()):
                raise ServerError("invalid_argument", "read surface must be a non-empty string")
            if ref is not None:
                if not isinstance(ref, str) or not ref:
                    raise ServerError("invalid_argument", "read ref must be a non-empty string")
                read["surface"] = self._check_batch_crop(surface, ref)
            elif surface is not None:
                self._probe_batch_surface(surface)
        except AdapterError as exc:
            raise ServerError(exc.code, exc.detail, {"dispatched": False}) from exc
        except ServerError as exc:
            raise self._undispatched_error(exc) from exc
        return read

    def _run_batch_read(
        self, read: dict[str, Any], batch_surface: str, opened: list[dict[str, Any]],
        platform: str | None, snapshot: BatchSnapshot | None,
    ) -> dict[str, Any] | tuple[dict[str, Any], bytes, str]:
        surface = read_surface(read.get("surface"), batch_surface, opened, self.states)
        state = self._resolve_surface(surface, read_only=True, attach_frontmost=True, platform=platform)
        if state.adapter not in {"ax", "uia"}:
            raise ServerError("wrong_surface", "desktop batch reads require a desktop surface")
        if read["op"] == "snapshot":
            if (snapshot is not None and snapshot.matches(state, getattr(self._adapter(state), "walk_generation", 0))
                    and self._ax_page_settled(state)):
                return self._snapshot_from_page(state, snapshot.page, budget=read.get("budget"))
            return self.snapshot(surface=state.id, budget=read.get("budget"))
        if read["op"] == "find":
            return self.find_text(text=read["text"], surface=state.id)
        if read["op"] == "ocr":
            return self.ocr(state.id, read.get("ref"))
        return self.screenshot_image(state.id, read.get("ref"), max_side=read.get("max_side", 1024))

    def _finish_batch_read(
        self, read: dict[str, Any], data: dict[str, Any], surface: str, revision: int,
        opened: list[dict[str, Any]], platform: str | None, snapshot: BatchSnapshot | None,
    ) -> dict[str, Any]:
        """Keep write outcomes intact on read failure. Image bytes stay outside JSON."""
        result = self._call_read(
            surface, lambda: self._run_batch_read(read, surface, opened, platform, snapshot),
            tool="act_read", arguments=read,
        )
        image = None
        if isinstance(result, tuple):
            result, payload, mime_type = result
            image = {"data": payload, "mime_type": mime_type}
        if "error" in result:
            data["then"] = {"kind": read["op"], "error": result["error"]}
        else:
            data["then"] = {key: result.get(key) for key in ("kind", "surface", "revision", "data")}
            surface = str(result.get("surface") or surface)
            revision = int(result.get("revision") or revision)
        envelope = self._envelope(surface, revision, "act", data)
        if image is not None:
            envelope["_then_image_payload"] = image
        return envelope
