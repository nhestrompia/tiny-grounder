"""Shared collection pager metadata helpers."""

from __future__ import annotations

from typing import Any

from grounder.records import Collection


def pager_next(collection: Collection) -> Any:
    """Return the collection's next-page control reference, or None when absent."""
    pager = collection.pager or {}
    for key in ("next", "next_ref", "next_id"):
        if pager.get(key) is not None:
            return pager[key]
    if isinstance(pager.get("refs"), dict):
        return pager["refs"].get("next")
    return None


def pager_prev(collection: Collection) -> Any:
    """Return the collection's previous-page control reference, or None when absent."""
    pager = collection.pager or {}
    for key in ("prev", "prev_ref", "prev_id", "previous", "previous_ref"):
        if pager.get(key) is not None:
            return pager[key]
    if isinstance(pager.get("refs"), dict):
        return pager["refs"].get("prev") or pager["refs"].get("previous")
    return None
