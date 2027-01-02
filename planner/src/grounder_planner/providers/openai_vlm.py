"""A local vision-language model behind an OpenAI-compatible chat endpoint (CUA mode).

Works with `grounder_planner.cua.mlx_server` (mlx-vlm) and with llama-server started with `--mmproj --jinja`. The
reply is the raw model text: the CUA models write their tool calls as text in their own format, which
`grounder_planner.cua.models.parse` reads. Local endpoints only; nothing here calls a cloud API.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import httpx

from .base import ProviderError, ProviderTurn, StepUsage

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


@dataclass
class OpenAIVlmProvider:
    base_url: str = "http://127.0.0.1:8095"
    temperature: float = 0.0
    max_tokens: int = 1024
    timeout: float = 300.0
    chat_template_kwargs: dict[str, Any] = field(default_factory=dict)
    accepts_images: bool = True
    think_budget: int | None = None  # cap a <think> block at this many tokens (served by cua.mlx_server)

    def __post_init__(self) -> None:
        host = urlparse(self.base_url).hostname or ""
        if host not in LOCAL_HOSTS:
            raise ProviderError(f"CUA provider must be a local endpoint, got {self.base_url!r}")
        self.base_url = self.base_url.rstrip("/")
        self.client = httpx.Client(timeout=self.timeout)

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> ProviderTurn:
        body: dict[str, Any] = {"messages": messages, "max_tokens": self.max_tokens, "temperature": self.temperature}
        if tools:
            body["tools"] = tools
        if self.chat_template_kwargs:
            body["chat_template_kwargs"] = self.chat_template_kwargs
        if self.think_budget is not None:
            body["think_budget"] = self.think_budget
        started = time.perf_counter()
        try:
            response = self.client.post(f"{self.base_url}/v1/chat/completions", json=body)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderError(f"VLM endpoint error: {exc}") from exc
        wall = (time.perf_counter() - started) * 1000
        message = (data.get("choices") or [{}])[0].get("message") or {}
        text = message.get("content") or ""
        if not text and message.get("tool_calls"):  # llama-server may parse the calls itself
            import json

            text = "".join(
                "<tool_call>" + json.dumps({"name": c["function"]["name"],
                                            "arguments": json.loads(c["function"].get("arguments") or "{}")})
                + "</tool_call>" for c in message["tool_calls"])
        usage = data.get("usage") or {}
        timings = data.get("timings") or {}
        prompt = int(usage.get("prompt_tokens") or timings.get("prompt_n") or 0)
        gen = int(usage.get("completion_tokens") or timings.get("predicted_n") or 0)
        prefill_ms = float(timings.get("prompt_ms") or (prompt / timings["prompt_tps"] * 1000
                                                        if timings.get("prompt_tps") else 0.0))
        decode_ms = float(timings.get("predicted_ms") or (gen / timings["generation_tps"] * 1000
                                                          if timings.get("generation_tps") else 0.0))
        return ProviderTurn(content=text, usage=StepUsage(prompt_tokens=prompt, prefill_tokens=prompt,
                                                          generated_tokens=gen, prefill_ms=prefill_ms,
                                                          decode_ms=decode_ms, wall_ms=wall),
                            raw_message={"timings": timings})

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], *, thinking: bool = False,
             response_format: dict[str, Any] | None = None) -> ProviderTurn:
        return self.complete(messages, tools)

    def describe(self) -> dict[str, Any]:
        info: dict[str, Any] = {"provider": "openai-vlm", "base_url": self.base_url}
        try:
            info["health"] = self.client.get(f"{self.base_url}/health", timeout=5).json()
        except (httpx.HTTPError, ValueError):
            pass
        return info
