"""Shared fakes for planner tests (imported by name; conftest.py names collide across test folders)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from grounder_planner.providers.base import ProviderTurn, StepUsage, ToolCall

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
FAKE_SERVER = [sys.executable, str(HERE / "fake_server.py")]


class FakeProvider:
    """Replays a fixed list of turns; records every prompt it was given."""

    def __init__(self, turns: list[Any]) -> None:
        self.turns = list(turns)
        self.prompts: list[list[dict[str, Any]]] = []
        self.formats: list[Any] = []

    def chat(self, messages, tools, *, thinking=False, response_format=None):
        self.prompts.append([dict(m) for m in messages])
        self.formats.append(response_format)
        if self.turns and callable(self.turns[0]):  # a policy: messages -> decision dict or text
            item = self.turns[0](messages)
            if item is None:
                self.turns.pop(0)
                return self.chat(messages, tools, thinking=thinking, response_format=response_format)
            text = item if isinstance(item, str) else json.dumps(item)
            return ProviderTurn(text, usage=StepUsage(prompt_tokens=100, cached_tokens=80, prefill_tokens=20))
        if not self.turns:
            return ProviderTurn("I am finished.")
        item = self.turns.pop(0)
        if isinstance(item, ProviderTurn):
            return item
        if isinstance(item, dict):
            return ProviderTurn(json.dumps(item), usage=StepUsage(prompt_tokens=100, cached_tokens=80, prefill_tokens=20))
        if isinstance(item, str):
            return ProviderTurn(item, usage=StepUsage(prompt_tokens=100, cached_tokens=80, prefill_tokens=20))
        name, args = item
        return ProviderTurn("", [ToolCall(name, args)], StepUsage(prompt_tokens=100, cached_tokens=80, prefill_tokens=20,
                                                                  generated_tokens=10, prefill_ms=5, decode_ms=50))

    def describe(self):
        return {"provider": "fake"}




def tiny_grounder_executable() -> str | None:
    exe = os.environ.get("TINY_GROUNDER") or str(REPO / ".venv/bin/tiny-grounder")
    return exe if Path(exe).exists() else None
