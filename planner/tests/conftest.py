from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from grounder_planner.providers.base import ProviderTurn, StepUsage, ToolCall

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
FAKE_SERVER = [sys.executable, str(HERE / "fake_server.py")]


class FakeProvider:
    """Replays a fixed list of turns; records every prompt it was given."""

    def __init__(self, turns: list[Any]) -> None:
        self.turns = list(turns)
        self.prompts: list[list[dict[str, Any]]] = []

    def chat(self, messages, tools, *, thinking=False):
        self.prompts.append([dict(m) for m in messages])
        if not self.turns:
            return ProviderTurn("I am finished.")
        item = self.turns.pop(0)
        if isinstance(item, ProviderTurn):
            return item
        if isinstance(item, str):
            return ProviderTurn(item, usage=StepUsage(prompt_tokens=100, cached_tokens=80, prefill_tokens=20))
        name, args = item
        return ProviderTurn("", [ToolCall(name, args)], StepUsage(prompt_tokens=100, cached_tokens=80, prefill_tokens=20,
                                                                  generated_tokens=10, prefill_ms=5, decode_ms=50))

    def describe(self):
        return {"provider": "fake"}


@pytest.fixture
def fake_server_cmd() -> list[str]:
    return list(FAKE_SERVER)


def tiny_grounder_executable() -> str | None:
    exe = os.environ.get("TINY_GROUNDER") or str(REPO / ".venv/bin/tiny-grounder")
    return exe if Path(exe).exists() else None


@pytest.fixture(scope="session")
def fixture_base_url():
    """The Step 0 fixture server from tools/local_agent_bench.py, run by the root environment."""
    python = REPO / ".venv/bin/python"
    if not python.exists() or tiny_grounder_executable() is None:
        pytest.skip("root environment with tiny-grounder is not installed (run uv sync at the repo root)")
    code = (
        "import sys,time\n"
        "from tools.local_agent_bench import serve_fixtures\n"
        "with serve_fixtures() as base:\n"
        "    print(base, flush=True)\n"
        "    sys.stdin.read()\n"
    )
    proc = subprocess.Popen([str(python), "-c", code], cwd=REPO, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                            env={**os.environ, "PYTHONPATH": str(REPO)})
    base = proc.stdout.readline().strip()
    if not base.startswith("http"):
        proc.kill()
        pytest.skip("fixture server did not start")
    yield base
    proc.stdin.close()
    proc.wait(timeout=10)
