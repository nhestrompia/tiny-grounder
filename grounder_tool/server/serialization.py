"""Shared JSON conversion for server envelopes and deterministic fingerprints."""

from __future__ import annotations

import base64
from typing import Any


def jsonable(value: Any, *, sort_keys: bool = False) -> Any:
    """Convert record payloads to JSON-compatible values without losing bytes or temporal values."""
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, bytes):
        return base64.b64encode(value).decode("ascii")
    if isinstance(value, (list, tuple)):
        return [jsonable(item, sort_keys=sort_keys) for item in value]
    if isinstance(value, dict):
        keys = sorted(value) if sort_keys else value.keys()
        return {str(key): jsonable(value[key], sort_keys=sort_keys) for key in keys}
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)
