"""Provider protocol: one chat turn with tools in, one assistant turn with usage out."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class ProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: dict[str, Any]
    id: str = ""
    invalid: str = ""  # non-empty when the model emitted unparseable arguments


@dataclass(frozen=True)
class StepUsage:
    prompt_tokens: int = 0  # whole prompt, cached part included
    cached_tokens: int = 0  # prompt tokens reused from the cache
    prefill_tokens: int = 0  # prompt tokens actually evaluated this step
    generated_tokens: int = 0
    prefill_ms: float = 0.0
    decode_ms: float = 0.0
    wall_ms: float = 0.0

    @property
    def cache_hit_rate(self) -> float:
        return self.cached_tokens / self.prompt_tokens if self.prompt_tokens else 0.0


@dataclass(frozen=True)
class ProviderTurn:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: StepUsage = field(default_factory=StepUsage)
    reasoning: str = ""
    raw_message: dict[str, Any] = field(default_factory=dict)


class Provider(Protocol):
    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], *, thinking: bool = False,
             response_format: dict[str, Any] | None = None) -> ProviderTurn:
        ...

    def describe(self) -> dict[str, Any]:
        ...
