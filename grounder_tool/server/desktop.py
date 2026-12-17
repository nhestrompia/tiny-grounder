"""Shared safety and validation helpers for native desktop actions."""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

from grounder.records import Element, Page
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.safety import (
    CreatedDocumentRegistry,
    SafetyPolicy,
    menu_path_text,
    normalise_app_name,
)

CREATED_DOCUMENT_DISCARD_RULES = {"shared.blocked.delete", "shared.blocked.remove"}
CREATED_DOCUMENT_DISCARD_LABELS = {"delete", "discard", "don't save", "don’t save"}



def _is_created_document_discard(element: Element | None) -> bool:
    if element is None:
        return False
    return " ".join(element.text.casefold().split()) in CREATED_DOCUMENT_DISCARD_LABELS


def enforce_desktop_safety(
    element: Element | None,
    action: dict[str, Any],
    policy: SafetyPolicy | None = None,
    *,
    app: str = "",
    window_title: str = "",
    created_documents: CreatedDocumentRegistry | None = None,
) -> None:
    """Fail closed before a native irreversible, purchase or account-control action is dispatched.

    The one narrow discard exception is explicit ownership: the adapter created the exact unsaved document,
    and the target label is the document-discard button itself. That exception never permits destructive
    labels anywhere else or in user-owned documents.
    """
    policy = policy or SafetyPolicy.default()
    op = str(action.get("op", ""))
    if op in {"click_at", "drag"} and not policy.allow_desktop_click_at:
        raise AdapterError("risky_action", f"desktop {op} is disabled by policy")
    labels: list[str] = []
    if element is not None:
        labels.extend((element.text, element.context))
    if op == "menu":
        labels.append(menu_path_text(action.get("path")))
    text = " | ".join(part for part in labels if part)
    if not text:
        return
    owns_document = bool(created_documents and created_documents.owns(app, window_title))
    discard_requested = action.get("discard_created_document") is True
    discard_exception = discard_requested and owns_document and _is_created_document_discard(element)
    for rule in policy.matching_rules(text, surface_kind="desktop", app=app):
        if discard_exception and rule.id in CREATED_DOCUMENT_DISCARD_RULES:
            continue
        raise AdapterError("risky_action", policy.refusal_detail(op, rule))


def coordinate_target(action: dict[str, Any]) -> tuple[dict[str, Any], float, float]:
    """Extract the internal captured-window frame and a validated finite in-viewport coordinate.

    `_coordinate_frame` is attached by the core exactly once per fresh full-window screenshot; a missing or
    malformed frame means the coordinate token is absent or was never authorized.
    """
    frame = action.get("_coordinate_frame")
    if not isinstance(frame, dict):
        raise AdapterError("invalid_argument", str(action.get("op", "click_at")) + " requires the coordinate frame of a fresh full-window screenshot")
    if frame.get("scope") != "window":
        raise AdapterError("invalid_argument", str(action.get("op", "click_at")) + " requires a full-window coordinate frame; cropped reads never authorize coordinates")
    if action.get("app") or action.get("target_app"):
        raise AdapterError("invalid_argument", str(action.get("op", "click_at")) + " does not accept app overrides; act on the captured window's own surface")
    viewport = frame.get("viewport")
    bounds = frame.get("window_bounds")
    malformed = (
        not isinstance(viewport, list) or len(viewport) != 2
        or not isinstance(bounds, list) or len(bounds) != 4
        or not all(math.isfinite(float(v)) for v in (*viewport, *bounds))
    )
    if malformed:
        raise AdapterError("invalid_argument", "the coordinate frame is malformed")
    op = str(action.get("op", "click_at"))
    keys = ("x", "y") if op != "drag" else ("x", "y", "to_x", "to_y")
    try:
        points = [(key, float(action.get(key))) for key in keys]
    except (TypeError, ValueError, OverflowError) as exc:
        raise AdapterError("invalid_bounds", f"{op} coordinates must be finite numbers") from exc
    if any(not math.isfinite(value) for _key, value in points):
        raise AdapterError("invalid_bounds", f"{op} coordinates must be finite numbers")
    vw, vh = float(viewport[0]), float(viewport[1])
    for key, value in points:
        inside = 0 <= value < (vw if key in {"x", "to_x"} else vh)
        if vw <= 0 or vh <= 0 or not inside:
            raise AdapterError("invalid_bounds", f"coordinates ({key}={value:g}) are outside the captured window viewport")
    x, y = float(action.get("x")), float(action.get("y"))
    return frame, x, y


def frame_screen_point(frame: dict[str, Any], x: float, y: float) -> tuple[float, float]:
    """Map frame viewport coordinates onto the screen point inside the captured window bounds."""
    bx, by, bw, bh = (float(v) for v in frame["window_bounds"])
    vw, vh = (float(v) for v in frame["viewport"])
    return bx + x * (bw / vw), by + y * (bh / vh)


def enforce_coordinate_safety(
    page: Page | None,
    frame: dict[str, Any],
    x: float,
    y: float,
    policy: SafetyPolicy | None = None,
    op: str = "click_at",
    **scope: Any,
) -> None:
    """Apply the label-based desktop refusal rules to every visible element under the coordinate.

    Coordinate input carries no ref identity, so the safety scan uses geometry: any known blocked label
    intersecting the target pixel refuses the click exactly as a referenced click on it would.
    """
    px, py = frame_screen_point(frame, x, y)
    enforce_desktop_safety(None, {"op": op}, policy, **scope)
    if page is None:
        return
    for element in page.elements:
        if not element.in_viewport or len(element.abs_box) != 4:
            continue
        ex, ey, ew, eh = (float(v) for v in element.abs_box)
        if ex <= px < ex + ew and ey <= py < ey + eh:
            enforce_desktop_safety(element, {"op": op}, policy, **scope)


def resolve_declared_app(
    surface_app: str,
    action: dict[str, Any],
    declared_apps: Iterable[str],
) -> str:
    """Resolve an optional cross-app override, requiring `allow_cross_app` outside declared apps."""
    requested = str(action.get("target_app") or action.get("app") or surface_app).strip()
    if not requested:
        raise AdapterError("invalid_argument", "target application is empty")
    known = {normalise_app_name(name) for name in declared_apps if str(name).strip()}
    known.add(normalise_app_name(surface_app))
    if normalise_app_name(requested) in known:
        return requested
    if action.get("allow_cross_app") is True:
        return requested
    raise AdapterError(
        "cross_app_refused",
        f"refused action targeting {requested!r}: it is outside the declared target app set; "
        "pass allow_cross_app=true only when the host task explicitly allows that application",
    )
