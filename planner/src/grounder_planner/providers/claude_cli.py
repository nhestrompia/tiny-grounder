"""Claude through the Claude Code CLI (``claude -p``), as a planner provider for reference and recording runs.

This is a reference arm, not a local model: it lets Haiku drive the *same* compact planner (same state, same
decision schema, same validation and MCP path) so its trajectories are in the exact format a fine-tune trains on.
Every call is one ``claude -p`` with no tools, no settings and no session persistence; the decision schema goes in
``--json-schema`` and the reply comes back as ``structured_output``. Cost is read from the CLI's own report and
appended to ``PLANNER_COST_LOG`` (JSONL) when that is set.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from typing import Any

from .base import ProviderError, ProviderTurn, StepUsage


def flatten(schema: dict[str, Any]) -> dict[str, Any]:
    """The API takes no anyOf at the root: merge the per-op branches into one object whose op is an enum and whose
    other keys are optional (each still typed by its branches). The planner validates the decision afterwards."""
    ops: list[Any] = []
    props: dict[str, list[dict[str, Any]]] = {}
    for branch in schema.get("anyOf", []):
        for key, sub in (branch.get("properties") or {}).items():
            if key == "op":
                ops.append(sub.get("const"))
            elif sub not in props.setdefault(key, []):
                props[key].append(sub)
    out: dict[str, Any] = {"op": {"enum": [o for o in ops if o]}}
    for key, subs in props.items():
        variants: list[dict[str, Any]] = []
        for sub in subs:
            for v in sub.get("anyOf", [sub]):
                if v not in variants:
                    variants.append(v)
        if key != "reason" and {"type": "null"} not in variants:
            variants.append({"type": "null"})
        out[key] = variants[0] if len(variants) == 1 else {"anyOf": variants}
    return {"type": "object", "properties": out, "required": ["op", "reason"], "additionalProperties": False}


class ClaudeCliProvider:
    def __init__(self, model: str = "claude-haiku-5-5", max_tokens: int = 1024, timeout: float = 120.0,
                 executable: str = "") -> None:
        self.model = model
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.executable = executable or shutil.which("claude") or "claude"
        self.cost_usd = 0.0
        self.calls = 0

    def describe(self) -> dict[str, Any]:
        return {"provider": "claude-cli", "model": self.model, "calls": self.calls, "cost_usd": round(self.cost_usd, 6)}

    def command(self, system: str, prompt: str, schema: dict[str, Any] | None) -> list[str]:
        cmd = [self.executable, "-p", prompt, "--model", self.model, "--output-format", "json",
               "--system-prompt", system, "--tools", "", "--setting-sources", "", "--disable-slash-commands",
               "--no-session-persistence", "--strict-mcp-config"]
        if schema is not None:
            cmd += ["--json-schema", json.dumps(schema, separators=(",", ":"))]
        return cmd

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], *, thinking: bool = False,
             response_format: dict[str, Any] | None = None, cancel: threading.Event | None = None) -> ProviderTurn:
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        prompt = "\n\n".join(str(m.get("content") or "") for m in messages if m["role"] != "system")
        schema = None
        if response_format and isinstance(response_format.get("json_schema"), dict):
            schema = response_format["json_schema"].get("schema")
            if isinstance(schema, dict) and "anyOf" in schema:
                schema = flatten(schema)
        started = time.monotonic()
        out = self._run(self.command(system, prompt, schema), cancel)
        if out.get("is_error") and schema is not None:
            out = self._run(self.command(system, prompt + "\n\nReply with the JSON decision only.", None), cancel)
        if out.get("is_error"):
            raise ProviderError(f"claude cli error: {str(out.get('result') or out)[:300]}")
        wall = (time.monotonic() - started) * 1000
        structured = out.get("structured_output")
        content = json.dumps(structured) if structured is not None else str(out.get("result") or "")
        usage = out.get("usage") or {}
        cached = int(usage.get("cache_read_input_tokens") or 0)
        fresh = int(usage.get("input_tokens") or 0) + int(usage.get("cache_creation_input_tokens") or 0)
        cost = float(out.get("total_cost_usd") or 0.0)
        self.cost_usd += cost
        self.calls += 1
        log = os.environ.get("PLANNER_COST_LOG")
        if log:
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"t": time.time(), "model": self.model, "cost_usd": cost, "input": fresh,
                                     "cached": cached, "output": usage.get("output_tokens"), "wall_ms": round(wall)}) + "\n")
        return ProviderTurn(content, usage=StepUsage(prompt_tokens=fresh + cached, cached_tokens=cached, prefill_tokens=fresh,
                                                     generated_tokens=int(usage.get("output_tokens") or 0),
                                                     wall_ms=wall),
                            raw_message={"cost_usd": cost, "duration_api_ms": out.get("duration_api_ms")})

    def _run(self, cmd: list[str], cancel: threading.Event | None) -> dict[str, Any]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_CODE_") and k != "CLAUDECODE"}
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
                                stdin=subprocess.DEVNULL)
        deadline = time.monotonic() + self.timeout
        while proc.poll() is None:
            if cancel is not None and cancel.is_set():
                proc.kill()
                proc.wait()
                raise ProviderError("cancelled")
            if time.monotonic() > deadline:
                proc.kill()
                proc.wait()
                raise ProviderError("claude cli timed out")
            time.sleep(0.02)
        stdout, stderr = proc.communicate()
        try:
            return json.loads(stdout)
        except json.JSONDecodeError:
            raise ProviderError(f"claude cli returned no JSON (exit {proc.returncode}): {(stderr or stdout)[-300:]}") from None
