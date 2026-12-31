"""llama.cpp provider: llama-server's OpenAI-compatible /v1/chat/completions with tools.

Chosen over /completion because llama-server renders the model's own chat template (``--jinja``) and parses
tool calls for us, while ``cache_prompt`` still reuses the longest matching token prefix in the slot. The
planner only ever appends messages, so the stable prefix (system prompt, tool schemas, goal) is reused on
every step and only the new receipt is prefilled. One slot (``-np 1``) keeps that cache from being shared.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .base import ProviderError, ProviderTurn, StepUsage, ToolCall


class GenerationCancelled(ProviderError):
    """The caller's cancel event fired while the request was in flight; the connection was closed."""

    def __init__(self, waited_ms: float, abort_ms: float) -> None:
        super().__init__(f"generation cancelled after {waited_ms:.0f} ms (connection closed in {abort_ms:.1f} ms)")
        self.waited_ms = waited_ms
        self.abort_ms = abort_ms


@dataclass
class LlamaCppProvider:
    base_url: str = "http://127.0.0.1:8091"
    temperature: float = 0.0
    top_p: float = 1.0
    top_k: int = 0
    seed: int = 0
    max_tokens: int = 1024
    timeout: float = 180.0
    extra: dict[str, Any] = field(default_factory=dict)
    client: Any = None

    def __post_init__(self) -> None:
        self.base_url = self.base_url.rstrip("/")
        if self.client is None:
            self.client = httpx.Client(timeout=self.timeout)

    def payload(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], thinking: bool,
                response_format: dict[str, Any] | None = None, grammar: str | None = None,
                slot: int | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {
            "messages": messages,
            "temperature": self.temperature,
            "top_p": self.top_p,
            "top_k": self.top_k,
            "seed": self.seed,
            "max_tokens": self.max_tokens,
            "cache_prompt": True,
            "stream": False,
            "chat_template_kwargs": {"enable_thinking": bool(thinking)},
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
            body["parallel_tool_calls"] = False
        if response_format:
            # llama-server compiles a JSON schema here into a grammar, so every reply parses as one decision.
            body["response_format"] = response_format
            if not thinking:
                # With a grammar, Gemma 4 E4B still opens a thought channel (~170 hidden tokens per decision) despite
                # enable_thinking=false. A zero thinking budget closes it; requests without a grammar are unchanged.
                body["thinking_budget_tokens"] = 0
        if grammar:
            # a raw GBNF grammar: the json_schema path can route Gemma 4 output into a thought channel (empty content)
            body["grammar"] = grammar
        if slot is not None:
            # a server slot of its own per prompt family (-np > 1): each keeps its own cached prefix
            body["id_slot"] = int(slot)
        body.update(self.extra)
        return body

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], *, thinking: bool = False,
             cancel: threading.Event | None = None, response_format: dict[str, Any] | None = None,
             grammar: str | None = None, slot: int | None = None) -> ProviderTurn:
        started = time.perf_counter()
        body = self.payload(messages, tools, thinking, response_format, grammar, slot)
        if cancel is None:
            try:
                response = self.client.post(f"{self.base_url}/v1/chat/completions", json=body)
            except httpx.HTTPError as exc:
                raise ProviderError(f"llama-server request failed: {type(exc).__name__}: {exc}") from exc
        else:
            response = self._cancellable_post(body, cancel, started)
        wall_ms = (time.perf_counter() - started) * 1000
        if response.status_code != 200:
            raise ProviderError(f"llama-server HTTP {response.status_code}: {response.text[:600]}")
        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            raise ProviderError("llama-server returned non-JSON") from exc
        return parse_response(data, wall_ms)

    def _cancellable_post(self, body: dict[str, Any], cancel: threading.Event, started: float) -> httpx.Response:
        """POST on a private connection that is closed the moment ``cancel`` fires.

        llama-server stops a task whose client has disconnected, so closing the socket is the cancel; the caller
        gets ``GenerationCancelled`` immediately instead of waiting for the generation to finish.
        """
        if cancel.is_set():
            raise GenerationCancelled(0.0, 0.0)
        client = httpx.Client(timeout=self.timeout)
        box: dict[str, Any] = {}
        finished = threading.Event()

        def run() -> None:
            try:
                box["response"] = client.post(f"{self.base_url}/v1/chat/completions", json=body)
            except BaseException as exc:  # reported to the caller below (or dropped after a cancel)
                box["error"] = exc
            finally:
                finished.set()

        worker = threading.Thread(target=run, name="llama-request", daemon=True)
        worker.start()
        while not finished.wait(0.005):
            if cancel.is_set():
                waited = (time.perf_counter() - started) * 1000
                t0 = time.perf_counter()
                client.close()  # closes the in-flight socket; llama-server then drops the task
                self.last_cancel = {"waited_ms": round(waited, 1), "abort_ms": round((time.perf_counter() - t0) * 1000, 2)}
                raise GenerationCancelled(waited, (time.perf_counter() - t0) * 1000)
        client.close()
        if "error" in box:
            exc = box["error"]
            if cancel.is_set():
                raise GenerationCancelled((time.perf_counter() - started) * 1000, 0.0) from exc
            raise ProviderError(f"llama-server request failed: {type(exc).__name__}: {exc}") from exc
        return box["response"]

    def describe(self) -> dict[str, Any]:
        info: dict[str, Any] = {"provider": "llamacpp", "base_url": self.base_url}
        try:
            props = self.client.get(f"{self.base_url}/props", timeout=10).json()
            info["build_info"] = props.get("build_info")
            info["model_path"] = props.get("model_path")
            gen = props.get("default_generation_settings") or {}
            info["n_ctx"] = gen.get("n_ctx")
            template = props.get("chat_template") or ""
            info["chat_template_chars"] = len(template)
            import hashlib

            info["chat_template_sha256"] = hashlib.sha256(template.encode()).hexdigest() if template else ""
        except Exception as exc:  # describing the server must never fail a run
            info["describe_error"] = f"{type(exc).__name__}: {exc}"
        return info


def parse_tool_calls(raw_calls: list[Any]) -> list[ToolCall]:
    calls = []
    for raw in raw_calls or []:
        fn = raw.get("function") if isinstance(raw, dict) else None
        fn = fn if isinstance(fn, dict) else {}
        name = str(fn.get("name") or "")
        args: Any = fn.get("arguments", {})
        invalid = "" if name else "missing tool name"
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except json.JSONDecodeError:
                invalid, args = f"arguments are not JSON: {args[:200]}", {}
        if args is None:
            args = {}
        if not isinstance(args, dict):
            invalid, args = "arguments are not a JSON object", {}
        calls.append(ToolCall(name, args, str(raw.get("id") or "") if isinstance(raw, dict) else "", invalid))
    return calls


def parse_response(data: dict[str, Any], wall_ms: float = 0.0) -> ProviderTurn:
    choices = data.get("choices") or []
    if not choices or not isinstance(choices[0].get("message"), dict):
        raise ProviderError("llama-server response has no message")
    message = choices[0]["message"]
    timings = data.get("timings") or {}
    usage = data.get("usage") or {}
    cached = int(timings.get("cache_n") or (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    prefill = int(timings.get("prompt_n") or 0)
    step = StepUsage(
        prompt_tokens=cached + prefill if timings else int(usage.get("prompt_tokens") or 0),
        cached_tokens=cached,
        prefill_tokens=prefill,
        generated_tokens=int(timings.get("predicted_n") or usage.get("completion_tokens") or 0),
        prefill_ms=round(float(timings.get("prompt_ms") or 0.0), 1),
        decode_ms=round(float(timings.get("predicted_ms") or 0.0), 1),
        wall_ms=round(wall_ms, 1),
    )
    return ProviderTurn(
        content=str(message.get("content") or ""),
        tool_calls=parse_tool_calls(message.get("tool_calls") or []),
        usage=step,
        reasoning=str(message.get("reasoning_content") or ""),
        raw_message={k: v for k, v in message.items() if k in ("role", "content", "tool_calls")},
    )


def llama_server_argv(model_path: str | Path, *, port: int, ctx: int, host: str = "127.0.0.1",
                      gpu_layers: int = 99, binary: str = "llama-server", extra: list[str] | None = None,
                      slots: int = 1) -> list[str]:
    exe = shutil.which(binary) or binary
    return [exe, "-m", str(model_path), "--host", host, "--port", str(port), "-c", str(ctx), "-ngl", str(gpu_layers),
            "-np", str(max(1, int(slots))), "--jinja", "--no-webui", *(extra or [])]


def llama_server_version(binary: str = "llama-server") -> str:
    try:
        proc = subprocess.run([shutil.which(binary) or binary, "--version"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    lines = [line for line in (proc.stdout + proc.stderr).splitlines() if line.startswith("version:")]
    return lines[0].removeprefix("version:").strip() if lines else ""


def wait_healthy(base_url: str, timeout: float = 180.0) -> None:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        try:
            r = httpx.get(f"{base_url.rstrip('/')}/health", timeout=5)
            if r.status_code == 200:
                return
            last = r.text[:200]
        except httpx.HTTPError as exc:
            last = str(exc)
        time.sleep(0.5)
    raise ProviderError(f"llama-server at {base_url} did not become healthy: {last}")
