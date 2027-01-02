"""User corrections for the plain arm, used only by targeted fixtures (the plain loop itself is unchanged).

The compact arm applies a correction to its state (CompactSession.correct). The plain arm has no state to
rebuild, so the correction is appended as a user message once the given number of tool calls has been made.
"""
from __future__ import annotations

from typing import Any

from .providers.base import ToolCall
from .session import PlannerSession, SessionResult


class PlainCorrectedSession(PlannerSession):
    def __init__(self, *args: Any, corrections: list[tuple[int, str]] | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.pending_corrections = sorted(corrections or [])

    async def _dispatch(self, call: ToolCall, result: SessionResult, started: float) -> str:
        status = await super()._dispatch(call, result, started)
        due = [c for c in self.pending_corrections if c[0] <= result.calls]
        if due and status != "done":
            self.pending_corrections = [c for c in self.pending_corrections if c not in due]
            for _, text in due:
                self.messages.append({"role": "user", "content": f"Correction from the user: {text}"})
                self.trace.write("correction", text=text, after_calls=result.calls)
            self.seen.clear()  # old decisions are invalid after a correction
        return status
