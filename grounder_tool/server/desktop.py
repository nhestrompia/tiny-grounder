"""Shared safety and validation helpers for native desktop actions."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from grounder.records import Element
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
