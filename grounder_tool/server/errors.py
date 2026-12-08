"""Stable error type shared by server modules."""

from __future__ import annotations

from typing import Any

DONE_ARGUMENT_CONFLICT = "done_argument_conflict"


class ServerError(Exception):
    """A contract-level failure with a stable machine-readable code and optional recovery payload."""

    def __init__(self, code: str, detail: str, recovery: Any = None) -> None:
        self.code = code
        self.detail = detail
        self.recovery = recovery
        super().__init__(f"{code}: {detail}")
