"""Wait-predicate normalization and evaluation."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from grounder.records import Page
from grounder_tool.server.adapter import SurfaceAdapter
from grounder_tool.server.errors import ServerError
from grounder_tool.server.refs import SurfaceState, fingerprint_page, parse_ref


def normalise_predicate(predicate: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(predicate, dict):
        raise ServerError("invalid_argument", "predicate must be an object")
    if "type" in predicate:
        return dict(predicate)
    aliases = [
        ("text_present", "text_present"), ("text_gone", "text_gone"),
        ("ref_state", "ref_state"), ("new_window", "new_window"), ("revision_changed", "revision_changed"),
    ]
    present = [(key, alias) for key, alias in aliases if key in predicate]
    if len(present) != 1:
        raise ServerError("invalid_argument", "predicate must be text_present, text_gone, ref_state, new_window or revision_changed")
    key, alias = present[0]
    value = predicate[key]
    if alias in {"text_present", "text_gone"}:
        return {"type": alias, "text": str(value)}
    if alias in {"new_window", "revision_changed"}:
        return {"type": alias}
    if not isinstance(value, dict):
        raise ServerError("invalid_argument", "ref_state requires ref, state and value")
    return {"type": alias, **value}


def wait_match(
    state: SurfaceState,
    adapter: SurfaceAdapter,
    page: Page,
    pred: dict[str, Any],
    initial_fp: str,
    initial_surfaces: set[str],
    sync_surfaces: Callable[[], list[dict[str, Any]]],
) -> bool:
    kind = pred.get("type")
    if kind == "text_present":
        return str(pred.get("text", "")) in adapter.body_text(state.id)
    if kind == "text_gone":
        return str(pred.get("text", "")) not in adapter.body_text(state.id)
    if kind == "new_window":
        return {item["id"] for item in sync_surfaces()} != initial_surfaces
    if kind == "revision_changed":
        return fingerprint_page(page) != initial_fp
    if kind == "ref_state":
        try:
            _surface, _rev, node = parse_ref(str(pred.get("ref", "")), state)
        except ServerError:
            return False
        current = adapter.resolve(state.id, node)
        return bool(current is not None and current.get(str(pred.get("state", "checked"))) == pred.get("value"))
    raise ServerError("invalid_argument", f"unknown wait predicate {kind!r}")
