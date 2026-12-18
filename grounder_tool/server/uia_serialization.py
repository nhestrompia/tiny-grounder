"""Compact Windows UIA control payloads by omitting documented defaults.

The rules are uniform across snapshots, find results, and act receipts: false
selected/expanded/checked flags and unknown roles are omitted; default operations
are implied by role/kind; simple click/select/expand examples are omitted. Unique
labels omit parent/openable paths; duplicate labels retain a path for disambiguation.
"""

from __future__ import annotations

from collections import Counter
from typing import Any


_DEFAULT_OPERATIONS: dict[str, tuple[str, ...]] = {
    "tree": ("select",),
    "menu": ("select",),
    "tab": ("select",),
    "button": (),
    "link": (),
    "textbox": ("type",),
    "searchbox": ("type",),
    "checkbox": ("set_checked",),
    "radio": ("set_checked", "select"),
    "switch": ("set_checked",),
    "option": ("select",),
    "menuitem": ("select",),
    "combobox": ("select_option",),
    "slider": ("adjust",),
}
_OBVIOUS_EXAMPLE_OPS = {"click", "select", "expand"}
_FALSE_DEFAULTS = ("selected", "expanded", "checked")


def compact_uia_control(payload: dict[str, Any], *, duplicate_label: bool = False) -> dict[str, Any]:
    """Return one UIA control with default or uninformative fields omitted."""
    out = dict(payload)
    role = str(out.get("role") or "")
    kind = str(out.get("kind") or "")
    if role == "unknown":
        out.pop("role", None)
    for key in _FALSE_DEFAULTS:
        if out.get(key) is False:
            out.pop(key)
    operations = out.get("operations")
    if isinstance(operations, list):
        default = _DEFAULT_OPERATIONS.get(kind, _DEFAULT_OPERATIONS.get(role))
        if not operations or (default is not None and tuple(operations) == default):
            out.pop("operations", None)
    example = out.get("example")
    if isinstance(example, dict) and example.get("op") in _OBVIOUS_EXAMPLE_OPS:
        out.pop("example", None)
    if "label" in out and not duplicate_label:
        out.pop("parent", None)
        if not out.get("hidden"):
            out.pop("openable", None)
    elif out.get("openable"):
        out.pop("parent", None)
    return out


def _compact_value(value: Any, *, duplicate_label: bool = False) -> Any:
    if isinstance(value, list):
        labels = Counter(
            str(item.get("label") or "").casefold()
            for item in value
            if isinstance(item, dict) and item.get("label") is not None
            and (
                "ref" in item or "role" in item or "openable" in item
                or any(key in item for key in _FALSE_DEFAULTS)
            )
        )
        return [
            _compact_value(
                item,
                duplicate_label=(
                    isinstance(item, dict)
                    and bool(item.get("label"))
                    and labels[str(item.get("label") or "").casefold()] > 1
                ),
            )
            for item in value
        ]
    if not isinstance(value, dict):
        return value
    out = {key: _compact_value(item) for key, item in value.items()}
    if any(key in out for key in ("role", "operations", "example", "openable", *_FALSE_DEFAULTS)):
        return compact_uia_control(out, duplicate_label=duplicate_label)
    return out


def compact_uia_data(data: dict[str, Any]) -> dict[str, Any]:
    """Compact UIA observation/receipt data recursively without changing control counts."""
    return _compact_value(data)


def compact_uia_envelope(envelope: dict[str, Any]) -> dict[str, Any]:
    """Replay helper that applies UIA compaction only to Windows snapshot/find/act results."""
    if envelope.get("kind") not in {"snapshot", "find", "act"}:
        return envelope
    if not str(envelope.get("surface") or "").startswith("uia-"):
        return envelope
    out = dict(envelope)
    data = envelope.get("data")
    if isinstance(data, dict):
        out["data"] = compact_uia_data(data)
    return out
