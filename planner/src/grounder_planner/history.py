"""Windowed history for the plain arm: the last few receipts in full, older receipts cut to short stubs.

Used at inference (``planner.history_window`` > 0) and by the native-call SFT builder, so a fine-tuned model sees
the same context shape in training and in use. System and user messages and every assistant tool call (name and
arguments) are kept as they are; only the content of tool messages older than the last ``keep`` is shortened.
"""
from __future__ import annotations

import re
from typing import Any

STUB_MARK = " …[older receipt elided by the planner]"


def stub(text: str, chars: int) -> str:
    flat = re.sub(r"\s+", " ", text or "").strip()
    return flat if len(flat) <= chars else flat[:chars] + STUB_MARK


def window_messages(messages: list[dict[str, Any]], keep: int, stub_chars: int = 120) -> list[dict[str, Any]]:
    """A copy of ``messages`` with all but the last ``keep`` tool results stubbed. ``keep`` <= 0: unchanged."""
    if keep <= 0:
        return list(messages)
    tool_idx = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    old = set(tool_idx[:-keep]) if len(tool_idx) > keep else set()
    return [{**m, "content": stub(str(m.get("content") or ""), stub_chars)} if i in old else m
            for i, m in enumerate(messages)]
