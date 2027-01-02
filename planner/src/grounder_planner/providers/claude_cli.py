"""Claude through the Claude Code CLI (``claude -p``), as a planner provider for reference and recording runs.

This is a reference arm, not a local model: it lets Haiku drive the *same* planner (compact arm: same state, same
decision schema; plain arm: the same MCP tools, through :func:`tool_turn`)  so its trajectories are in the exact format a
fine-tune trains on and its results compare with the local models'.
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

from .base import ProviderError, ProviderTurn, StepUsage, ToolCall

TOOL_REPLY = ("Reply with exactly one JSON object: {\"tool\": <tool name>, \"arguments_json\": <the call's arguments "
              "as a JSON object, serialized to a string>}. One tool call per reply; finish with the done tool.")


def tool_system(system: str, tools: list[dict[str, Any]]) -> str:
    """Plain arm: the planner's system prompt plus the MCP tool list (the CLI runs with no tools of its own)."""
    lines = [system, "", "## Tools"]
    for t in tools:
        fn = t.get("function", t)
        lines.append(f"### {fn['name']}\n{fn.get('description', '').strip()}\nparameters: "
                     f"{json.dumps(fn.get('parameters') or {}, separators=(',', ':'))}")
    lines += ["", TOOL_REPLY]
    return "\n".join(lines)


def tool_transcript(messages: list[dict[str, Any]]) -> str:
    """The plain arm's conversation as text: user turns verbatim, earlier tool calls and their results labelled."""
    out: list[str] = []
    for m in messages:
        role = m.get("role")
        if role == "system":
            continue
        if role == "assistant":
            if m.get("content"):
                out.append(f"[assistant] {m['content']}")
            for c in m.get("tool_calls") or []:
                fn = c.get("function", {})
                out.append(f"[tool call {c.get('id', '')}] {fn.get('name')} {fn.get('arguments', '{}')}")
        elif role == "tool":
            out.append(f"[tool result {m.get('tool_call_id', '')} {m.get('name', '')}]\n{m.get('content') or ''}")
        else:
            out.append(str(m.get("content") or ""))
    return "\n\n".join(out)


def tool_schema(tools: list[dict[str, Any]]) -> dict[str, Any]:
    names = [t.get("function", t)["name"] for t in tools]
    return {"type": "object", "properties": {"tool": {"enum": names}, "arguments_json": {"type": "string"}},
            "required": ["tool", "arguments_json"], "additionalProperties": False}


def first_json_object(text: str) -> dict[str, Any] | None:
    start = text.find("{")
    while start != -1:
        try:
            value, _ = json.JSONDecoder().raw_decode(text[start:])
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            pass
        start = text.find("{", start + 1)
    return None


def tool_turn(structured: Any) -> list[ToolCall]:
    if not isinstance(structured, dict) or not structured.get("tool"):
        return []
    raw = structured.get("arguments_json") or "{}"
    try:
        args = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError as exc:
        return [ToolCall(str(structured["tool"]), {}, invalid=f"arguments_json is not JSON: {exc}")]
    if not isinstance(args, dict):
        return [ToolCall(str(structured["tool"]), {}, invalid="arguments_json is not a JSON object")]
    return [ToolCall(str(structured["tool"]), args)]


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
    accepts_images = True  # a screenshot can go as an image block (stream-json input); the plain arm opts in by config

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
        images = [img for m in messages if m["role"] != "system" for img in m.get("images") or []]
        schema = None
        plain = bool(tools) and response_format is None
        if plain:
            system, prompt, schema = tool_system(system, tools), tool_transcript(messages), tool_schema(tools)
        elif response_format and isinstance(response_format.get("json_schema"), dict):
            schema = response_format["json_schema"].get("schema")
            if isinstance(schema, dict) and "anyOf" in schema:
                schema = flatten(schema)
        started = time.monotonic()
        if images:
            out = self._run_images(system, prompt, schema, images, cancel)
        else:
            out = self._run(self.command(system, prompt, schema), cancel)
        if out.get("is_error") and schema is not None:
            retry = TOOL_REPLY if plain else "Reply with the JSON decision only."
            out = self._run(self.command(system, prompt + "\n\n" + retry, None), cancel)
        if out.get("is_error"):
            raise ProviderError(f"claude cli error: {str(out.get('result') or out)[:300]}")
        wall = (time.monotonic() - started) * 1000
        structured = out.get("structured_output")
        calls: list[ToolCall] = []
        if plain:
            if structured is None:
                structured = first_json_object(str(out.get("result") or ""))
            calls = tool_turn(structured)
            content = "" if calls else str(out.get("result") or "")
        else:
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
        return ProviderTurn(content, tool_calls=calls, usage=StepUsage(prompt_tokens=fresh + cached, cached_tokens=cached, prefill_tokens=fresh,
                                                     generated_tokens=int(usage.get("output_tokens") or 0),
                                                     wall_ms=wall),
                            raw_message={"cost_usd": cost, "duration_api_ms": out.get("duration_api_ms")})

    def _run_images(self, system: str, prompt: str, schema: dict[str, Any] | None, images: list[tuple[str, str]],
                    cancel: threading.Event | None) -> dict[str, Any]:
        """One turn with image blocks: the prompt goes in as a stream-json user message; the result event is the
        same JSON object the plain --output-format json run prints."""
        cmd = self.command(system, "", schema)
        cmd.remove("-p")
        cmd.remove("")  # the empty prompt that followed -p
        cmd = [cmd[0], "-p", *cmd[1:]]
        i = cmd.index("--output-format")
        cmd[i + 1] = "stream-json"
        cmd += ["--input-format", "stream-json", "--verbose"]
        content: list[dict[str, Any]] = [{"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}
                                         for mime, data in images[-2:]]
        content.append({"type": "text", "text": prompt})
        message = json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"
        return self._run(cmd, cancel, stdin=message, last_line=True)

    def _run(self, cmd: list[str], cancel: threading.Event | None, stdin: str | None = None,
             last_line: bool = False) -> dict[str, Any]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_CODE_") and k != "CLAUDECODE"}
        if stdin is None:
            return self._run_plain(cmd, env, cancel, last_line)
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
                                stdin=subprocess.PIPE)
        # communicate() in a thread feeds stdin (an image message is larger than a pipe buffer) and drains both
        # outputs (stream-json is verbose), so neither side blocks; the loop keeps the cancel and deadline checks
        box: dict[str, Any] = {}

        def talk() -> None:
            try:
                box["out"] = proc.communicate(input=stdin)
            except Exception as exc:  # noqa: BLE001 - reported below as a provider error
                box["error"] = exc

        worker = threading.Thread(target=talk, daemon=True)
        worker.start()
        deadline = time.monotonic() + self.timeout
        while worker.is_alive():
            if cancel is not None and cancel.is_set():
                proc.kill()
                worker.join()
                raise ProviderError("cancelled")
            if time.monotonic() > deadline:
                proc.kill()
                worker.join()
                raise ProviderError("claude cli timed out")
            worker.join(0.02)
        if "error" in box:
            raise ProviderError(f"claude cli failed: {box['error']}")
        stdout, stderr = box["out"]
        return self._parse(stdout, stderr, proc.returncode, last_line)

    def _run_plain(self, cmd: list[str], env: dict[str, str], cancel: threading.Event | None,
                   last_line: bool) -> dict[str, Any]:
        """The text-only run, unchanged: no stdin, poll to the deadline, then read both outputs."""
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
        return self._parse(stdout, stderr, proc.returncode, last_line)

    @staticmethod
    def _parse(stdout: str, stderr: str, returncode: int | None, last_line: bool) -> dict[str, Any]:
        if last_line:
            lines = [ln for ln in stdout.splitlines() if ln.strip().startswith("{")]
            stdout = next((ln for ln in reversed(lines) if '"type":"result"' in ln.replace(" ", "")), lines[-1] if lines else "")
        try:
            return json.loads(stdout)
        except json.JSONDecodeError:
            raise ProviderError(f"claude cli returned no JSON (exit {returncode}): {(stderr or stdout)[-300:]}") from None
