"""Thin adapters for the legacy v1 tool surface.

The snapshot-first API is the primary API. These functions preserve the old positional
`open(target, disposition)` and `act(surface, revision, action)` calling convention only for
`tiny-grounder --compat-v1` and legacy regression tests. Their behavior is implemented by the
shared core internals (`_open_target` and `_act_target`); no separate navigation, revision,
safety, or action pipeline exists here.
"""

from __future__ import annotations

from typing import Any


def open_target(core: Any, target: Any, disposition: str = "current") -> dict[str, Any]:
    """Legacy v1 open adapter. New callers must use `core.open(destination, view=...)`."""
    return core._open_target(target, disposition)


def act_action(core: Any, surface: str, revision: int, action: dict[str, Any]) -> dict[str, Any]:
    """Legacy v1 act adapter. New callers must use `core.act({'op': ..., 'ref': ...})`."""
    return core._act_target(surface, revision, action)
