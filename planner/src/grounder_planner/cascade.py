"""The cascade planner (``planner.mode = "cascade"``): each step is split into small decisions that rules or a small
classifier can get almost always right, and the language model only fills arguments.

Every turn:

(a) **Rules.** Deterministic moves: the first call observes (snapshot); an unknown or missing surface on the desktop
    opens the app the goal names; a receipt's ``next_call`` for the tool the router chose supplies its arguments.
(b) **Goal-met verifier.** After every successful effect or read, a yes/no scorer answers "is the goal satisfied by
    the evidence shown?". At or above the threshold the planner itself builds ``done``: ``answered`` with the value
    the goal asks for, else ``completed``. The model never chooses ``done``.
(c) **Router.** A scorer picks the next tool from a short fixed list (:data:`ROUTER_LABELS`), masked to the tools the
    server offers.
(d) **Argument filler.** ``act`` goes to the language model with only the act tool offered (the existing plain-arm
    path, constrained by the router); ``find`` takes its query from the goal (quoted spans first). Other tools take
    the receipt's ``next_call`` or a constrained model call. :class:`ActFiller` is the seam a later element scorer
    replaces.

The trace, limits, repeat guard and result record are the plain arm's (:class:`PlannerSession`); events specific to
the cascade are ``cascade_verify``, ``cascade_route``, ``cascade_rule`` and ``cascade_fill``.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any, Protocol, Sequence

from .cascade_labels import ROUTER_LABELS, STATE_BUDGET, Call, render_state
from .client import GrounderClient
from .providers.base import Provider, ProviderError, ToolCall
from .session import Limits, PlannerSession, SessionResult, Trace

EFFECTS_AND_READS = {"act", "find", "snapshot", "read_rows", "ocr", "open"}
NO_SURFACE_CODES = {"unknown_surface", "no_surface", "ambiguous_surface", "no_active_surface"}
VALUE_WORDS = re.compile(
    r"\b(report|answer|return|tell me|what is|what's|which|how many|how much|count|list the|name the|find out|"
    r"read the|give me|look up)\b|\?\s*$", re.I)
QUOTED = re.compile(r"\"([^\"]{2,80})\"|“([^”]{2,80})”|'([^']{2,80})'|`([^`]{2,80})`")
FILE_NAME = re.compile(r"\b[\w.-]+\.(?:txt|md|rtf|csv|png|jpg|pdf|odt|docx|xlsx|json|log|ini|zip)\b", re.I)
TITLE_RUN = re.compile(r"\b([A-Z][\w'’-]*(?:\s+(?:[A-Z][\w'’-]*|of|the|and|to|for|in|on))*\s+[A-Z][\w'’-]*)\b")
APP_IN_GOAL = re.compile(r"\b[Ii]n (?:the open |the )?([A-Z][\w+.]*(?:[ -][A-Z0-9][\w+.]*)*)")
ACT_NOTE = ("Make exactly one act call now for the next step toward the goal. Use refs exactly as they appear in the "
            "latest receipt. Do not call any other tool.")
FILL_NOTE = "Make exactly one {tool} call now with the arguments the next step needs. Do not call any other tool."
ANSWER_NOTE = ("The goal is met. Reply with only the exact value the goal asks for, copied from the receipts, as JSON: "
               '{"answered": "<value>"}')


# ---------------------------------------------------------------- interfaces


class Scorer(Protocol):
    labels: Sequence[str]

    def scores(self, platform: str, state_text: str) -> dict[str, float]:
        ...


class ActFiller(Protocol):
    """Fills the arguments of an act the router chose. The default asks the language model; a later element scorer
    can rank the candidate elements of the latest receipt instead and return the call itself."""

    async def fill_act(self, session: "CascadeSession", hint: dict[str, Any] | None) -> ToolCall | None:
        ...


@dataclass
class CascadeSettings:
    verifier_threshold: float = 0.9  # action goals
    value_threshold: float | None = None  # goals that ask for a value; None = verifier_threshold
    min_effects_before_done: int = 1  # an action goal needs at least one successful act before a yes is acted on
    keep: int = 3  # receipts the classifiers see
    budget: int = STATE_BUDGET  # characters of state text (as in training)
    window_keep: int = 3  # receipts the argument filler sees in full; older ones are stubbed
    stub_chars: int = 120
    max_fill_retries: int = 1


@dataclass
class Decision:
    tool: str
    arguments: dict[str, Any]
    source: str  # rule:<name> | router | verifier
    detail: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------- goal helpers


def wants_value(goal: str) -> bool:
    """True when the goal asks for a value to report (a question, "report", "how many" ...)."""
    from .cascade_labels import goal_core

    return bool(VALUE_WORDS.search(goal_core(goal)))


def find_queries(goal: str) -> list[str]:
    """Candidate find texts from the goal, best first: quoted spans, file names, then Title Case runs."""
    from .cascade_labels import goal_core

    text = goal_core(goal)
    out: list[str] = []
    for m in QUOTED.finditer(text):
        out.append(next(g for g in m.groups() if g))
    out += FILE_NAME.findall(text)
    app = app_from_goal(goal)
    for m in TITLE_RUN.finditer(text):
        span = m.group(1).strip()
        if span != app and not span.startswith(("In ", "Use ", "Open ", "The ", "Goal")):
            out.append(span)
    seen, uniq = set(), []
    for q in out:
        q = q.strip(" .,:;")
        if q and q.lower() not in seen:
            seen.add(q.lower())
            uniq.append(q)
    return uniq


def app_from_goal(goal: str) -> str:
    """The app a desktop goal names ("In Calculator, ...", "In the open Notepad++ document ..."), or ""."""
    from .cascade_labels import goal_core

    m = APP_IN_GOAL.search(goal_core(goal))
    if not m:
        return ""
    name = m.group(1).strip()
    return re.sub(r"\s+(document|window|app|application)$", "", name)


def receipt_next_call(receipt_text: str) -> dict[str, Any] | None:
    try:
        rec = json.loads(receipt_text)
    except (json.JSONDecodeError, TypeError):
        return None
    data = rec.get("data") if isinstance(rec, dict) else None
    nc = data.get("next_call") if isinstance(data, dict) else None
    if isinstance(nc, dict) and isinstance(nc.get("tool"), str) and isinstance(nc.get("arguments"), dict):
        return nc
    return None


def first_collection(receipt_text: str) -> str:
    """The handle of the first collection a receipt lists (for a read_rows with no next_call)."""
    m = re.search(r'"handle"\s*:\s*"([^"]+)"', receipt_text or "")
    return m.group(1) if m else ""


def readback_value(receipt_text: str) -> str | None:
    m = re.search(r'"readback"\s*:\s*\{[^{}]*"value"\s*:\s*"([^"]*)"', receipt_text or "")
    return m.group(1) if m else None


def window(messages: list[dict[str, Any]], keep: int, stub_chars: int) -> list[dict[str, Any]]:
    """The last ``keep`` tool results in full, older ones cut to ``stub_chars`` (the native SFT window)."""
    tool_idx = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    old = set(tool_idx[:-keep]) if keep else set(tool_idx)
    out = []
    for i, m in enumerate(messages):
        if i in old and len(str(m.get("content", ""))) > stub_chars:
            c = str(m["content"])
            m = {**m, "content": c[:stub_chars] + f" [older receipt cut: {len(c) - stub_chars} characters]"}
        out.append(m)
    return out


# ---------------------------------------------------------------- default act filler


class ModelActFiller:
    """The plain arm's model call with only the act tool offered (and the receipt's next_call shown as a hint)."""

    async def fill_act(self, session: "CascadeSession", hint: dict[str, Any] | None) -> ToolCall | None:
        note = ACT_NOTE
        if hint and hint.get("tool") == "act":
            note += f"\nThe server suggests: act {json.dumps(hint.get('arguments'), ensure_ascii=False)}"
        return await session.model_fill("act", note)


# ---------------------------------------------------------------- the session


class CascadeSession(PlannerSession):
    """Same constructor and ``run()`` contract as :class:`PlannerSession`, plus the cascade's scorers.

    ``verifier``: a :class:`Scorer` with labels ("no", "yes"). ``router``: a :class:`Scorer` over
    :data:`ROUTER_LABELS`; None lets the model pick the tool (every tool but done and screenshot) as on the plain arm.
    """

    def __init__(self, client: GrounderClient, provider: Provider, goal: str, platform: str = "web",
                 limits: Limits | None = None, trace: Trace | None = None, include_instructions: bool = True,
                 verifier: Scorer | None = None, router: Scorer | None = None, settings: CascadeSettings | None = None,
                 act_filler: ActFiller | None = None, gate: Any = None, cancel: Any = None, desktop_os: str = "") -> None:
        super().__init__(client, provider, goal, platform, limits, trace, include_instructions, gate=gate, cancel=cancel,
                         desktop_os=desktop_os)
        self.verifier = verifier
        self.router = router
        self.settings = settings or CascadeSettings()
        self.act_filler = act_filler or ModelActFiller()
        self.history: list[Call] = []
        self.effects = 0
        self.find_used: set[str] = set()
        self._result: SessionResult | None = None
        self._turn_calls = 0

    # -- platform

    @property
    def platform_key(self) -> str:
        if self.platform == "web":
            return "web"
        return {"macos": "mac", "windows": "windows"}.get(self.resolve_desktop_os(), "mac")

    def state_text(self) -> str:
        return render_state(self.goal, self.history, self.settings.keep, self.settings.budget)

    # -- model calls (argument filling only)

    async def model_fill(self, tool: str, note: str) -> ToolCall | None:
        """One model turn with only ``tool`` offered. Retries once with the note repeated; None if no valid call."""
        info = self.client.tools.get(tool)
        if info is None or self._result is None:
            return None
        msgs = window(self.messages, self.settings.window_keep, self.settings.stub_chars) + [{"role": "user", "content": note}]
        for attempt in range(1 + self.settings.max_fill_retries):
            turn = await self._provider_turn(msgs, [info.openai()])
            if turn is None:
                return None
            calls = [c for c in turn.tool_calls if c.name == tool and not c.invalid]
            self.trace.write("cascade_fill", tool=tool, attempt=attempt, content=turn.content[:400],
                             calls=[{"name": c.name, "arguments": c.arguments, "invalid": c.invalid} for c in turn.tool_calls])
            if calls:
                return calls[0]
            msgs = msgs + [{"role": "assistant", "content": turn.content or ""}, {"role": "user", "content": note}]
        return None

    async def _provider_turn(self, msgs: list[dict[str, Any]], tools: list[dict[str, Any]],
                             response_format: dict[str, Any] | None = None) -> Any:
        result = self._result
        assert result is not None
        kwargs: dict[str, Any] = {"thinking": self.limits.thinking}
        if response_format is not None:
            kwargs["response_format"] = response_format
        if self.cancel is not None:
            kwargs["cancel"] = self.cancel
        try:
            turn = await asyncio.to_thread(self.provider.chat, msgs, tools, **kwargs)
        except ProviderError as exc:
            result.outcome = "stopped" if (self.cancel is not None and self.cancel.is_set()) else "model_error"
            result.error = str(exc)
            self.trace.write("model_error", error=str(exc))
            return None
        result.turns += 1
        u = turn.usage
        result.prompt_tokens += u.prompt_tokens
        result.cached_tokens += u.cached_tokens
        result.prefill_tokens += u.prefill_tokens
        result.generated_tokens += u.generated_tokens
        result.prefill_ms += u.prefill_ms
        result.decode_ms += u.decode_ms
        result.steps.append({"turn": result.turns, "prompt_tokens": u.prompt_tokens, "generated_tokens": u.generated_tokens,
                             "wall_ms": u.wall_ms, "calls": len(turn.tool_calls)})
        return turn

    # -- (b) verifier

    def _score(self, scorer: Any) -> dict[str, float]:
        if hasattr(scorer, "scores_state"):
            return scorer.scores_state(self.platform_key, self.goal, self.history, self.state_text())
        return scorer.scores(self.platform_key, self.state_text())

    def verify(self) -> tuple[bool, float]:
        if self.verifier is None:
            return False, 0.0
        t0 = time.perf_counter()
        p = float(self._score(self.verifier).get("yes", 0.0))
        value = wants_value(self.goal)
        t = self.settings.value_threshold if (value and self.settings.value_threshold is not None) else self.settings.verifier_threshold
        ok = p >= t and (value or self.effects >= self.settings.min_effects_before_done)
        self.trace.write("cascade_verify", p_yes=round(p, 4), threshold=t, yes=ok,
                         effects=self.effects, ms=round((time.perf_counter() - t0) * 1000, 1))
        return ok, p

    async def build_done(self) -> dict[str, Any]:
        if not wants_value(self.goal):
            return {"result": {"completed": True}}
        last = self.history[-1].text if self.history else ""
        value = readback_value(last)
        if value is None:
            schema = {"type": "object", "properties": {"answered": {"type": "string"}}, "required": ["answered"]}
            msgs = window(self.messages, self.settings.window_keep, self.settings.stub_chars) + [
                {"role": "user", "content": ANSWER_NOTE}]
            turn = await self._provider_turn(msgs, [], {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}})
            text = (turn.content if turn is not None else "") or ""
            try:
                value = json.loads(text[text.index("{"): text.rindex("}") + 1]).get("answered")
            except (ValueError, AttributeError):
                value = text.strip() or None
        return {"result": {"answered": value if value is not None else ""}}

    # -- (a) rules and (c) router

    def rule(self) -> Decision | None:
        tools = self.client.tools
        if not self.history and "snapshot" in tools:
            return Decision("snapshot", {}, "rule:observe_first")
        last = self.history[-1] if self.history else None
        if last is not None and self.platform != "web" and "open" in tools:
            code = _error_code(last.text)
            app = app_from_goal(self.goal)
            if code in NO_SURFACE_CODES and app and not any(c.tool == "open" and c.args.get("destination") == app for c in self.history):
                return Decision("open", {"destination": app}, "rule:open_named_app", {"error": code})
        return None

    def route(self) -> tuple[str, dict[str, float]]:
        allowed = [lab for lab in ROUTER_LABELS if lab == "ask" or lab in self.client.tools]
        if self.router is None:
            return "", {}
        scores = self._score(self.router)
        masked = {lab: scores.get(lab, 0.0) for lab in allowed}
        # never route to the tool+state that just failed with the same arguments: handled by the repeat guard
        best = max(masked, key=masked.get)
        return best, masked

    async def fill(self, tool: str) -> ToolCall | None:
        last = self.history[-1].text if self.history else ""
        hint = receipt_next_call(last)
        if tool == "act":
            return await self.act_filler.fill_act(self, hint)
        if hint and hint["tool"] == tool and tool != "find":
            self.trace.write("cascade_rule", rule="follow_next_call", tool=tool, arguments=hint["arguments"])
            return ToolCall(tool, dict(hint["arguments"]))
        if tool == "snapshot":
            return ToolCall("snapshot", {})
        if tool == "find":
            for q in find_queries(self.goal):
                if q.lower() not in self.find_used:
                    return ToolCall("find", {"text": q})
            return await self.model_fill("find", FILL_NOTE.format(tool="find"))
        if tool == "read_rows":
            handle = first_collection(last)
            if handle:
                return ToolCall("read_rows", {"collection": handle})
            return await self.model_fill("read_rows", FILL_NOTE.format(tool="read_rows"))
        if tool == "open":
            app = app_from_goal(self.goal)
            if app and self.platform != "web" and not any(c.tool == "open" for c in self.history):
                return ToolCall("open", {"destination": app})
            return await self.model_fill("open", FILL_NOTE.format(tool="open"))
        return await self.model_fill(tool, FILL_NOTE.format(tool=tool))

    async def model_pick(self) -> ToolCall | None:
        """No router: the model picks any tool except done and screenshot (the plain arm's choice)."""
        tools = [t.openai() for n, t in self.client.tools.items() if n not in ("done", "screenshot")]
        msgs = window(self.messages, self.settings.window_keep, self.settings.stub_chars)
        turn = await self._provider_turn(msgs, tools)
        if turn is None:
            return None
        calls = [c for c in turn.tool_calls if c.name not in ("done", "screenshot")]
        return calls[0] if calls else None

    # -- loop

    async def run(self) -> SessionResult:
        result = SessionResult(outcome="running", arm="cascade")
        self._result = result
        for scorer in (self.verifier, self.router):
            if hasattr(scorer, "bind"):
                scorer.bind(self.goal)
        self.messages = self.initial_messages()
        started = time.monotonic()
        self.trace.write("session_start", goal=self.goal, platform=self.platform, desktop_os=self.resolve_desktop_os(),
                         arm="cascade", tools=list(self.client.tools), system_prompt=self.messages[0]["content"],
                         settings=self.settings.__dict__, verifier=_describe(self.verifier), router=_describe(self.router))
        stalls = 0
        misses = 0
        try:
            while True:
                if result.calls >= self.limits.max_turns:
                    result.outcome = "turn_cap"
                    break
                if time.monotonic() - started >= self.limits.max_wall_seconds:
                    result.outcome = "wall_cap"
                    break
                if self._gate_stops("before_model", result.turns):
                    result.outcome = "stopped"
                    break
                call = await self.next_call()
                if result.outcome != "running":
                    break
                if call is None:
                    misses += 1
                    if misses >= 3:
                        result.outcome = "no_tool_call"
                        break
                    continue
                misses = 0
                if call.name == "ask":
                    result.outcome = "asked"
                    result.handback = str(call.arguments.get("question") or "Which one do you mean?")
                    break
                call = ToolCall(call.name, call.arguments, call.id or f"call_{result.calls + 1}_0", call.invalid)
                self.messages.append({"role": "assistant", "content": "", "tool_calls": [
                    {"id": call.id, "type": "function",
                     "function": {"name": call.name, "arguments": json.dumps(call.arguments, ensure_ascii=False)}}]})
                before = self.state
                status = await self._dispatch(call, result, started)
                text = self.messages[-1]["content"] if self.messages and self.messages[-1].get("role") == "tool" else ""
                if call.name == "find":
                    self.find_used.add(str(call.arguments.get("text", "")).lower())
                if status in ("done", "fatal", "stopped"):
                    result.outcome = {"done": "done", "fatal": "server_error", "stopped": "stopped"}[status]
                    break
                if status == "repeat":
                    stalls += 1
                    if stalls >= 2:
                        result.outcome = "stalled"
                        break
                    continue
                if status == "ok" and self.state != before:
                    stalls = 0
                ok = status == "ok" and not _error_code(text)
                self.history.append(Call(call.name, call.arguments, text, is_error=not ok))
                if ok and call.name == "act":
                    self.effects += 1
                if ok and call.name in EFFECTS_AND_READS:
                    yes, _ = self.verify()
                    if yes:
                        args = await self.build_done()
                        if result.outcome != "running":
                            break
                        done = ToolCall("done", args, f"call_{result.calls + 1}_done")
                        self.messages.append({"role": "assistant", "content": "", "tool_calls": [
                            {"id": done.id, "type": "function", "function": {"name": "done", "arguments": json.dumps(args)}}]})
                        self.trace.write("cascade_done", arguments=args)
                        st = await self._dispatch(done, result, started)
                        if st == "done":
                            result.outcome = "done"
                            break
        finally:
            result.wall_seconds = round(time.monotonic() - started, 3)
            self.trace.write("session_end", **{k: v for k, v in result.record().items() if k != "steps"})
        return result

    async def next_call(self) -> ToolCall | None:
        d = self.rule()
        if d is not None:
            self.trace.write("cascade_rule", rule=d.source, tool=d.tool, arguments=d.arguments, **d.detail)
            return ToolCall(d.tool, d.arguments)
        if self.router is None:
            call = await self.model_pick()
            self.trace.write("cascade_route", tool=call.name if call else None, source="model")
            return call
        tool, scores = self.route()
        self.trace.write("cascade_route", tool=tool, source="router", scores={k: round(v, 4) for k, v in scores.items()})
        if tool == "ask":
            return ToolCall("ask", {"question": ""})
        call = await self.fill(tool)
        if call is None and tool != "act":
            # the router's tool could not be filled: fall back to the act path once
            call = await self.act_filler.fill_act(self, None)
        return call


def _error_code(text: str) -> str:
    t = (text or "").lstrip()
    if t.startswith("Tool call failed:"):
        return t.split(":", 2)[1].strip() or "error"
    if not t.startswith("{"):
        return ""
    try:
        rec = json.loads(t)
    except json.JSONDecodeError:
        return ""
    if isinstance(rec, dict) and isinstance(rec.get("error"), dict):
        return str(rec["error"].get("code") or "error")
    data = rec.get("data") if isinstance(rec, dict) else None
    if isinstance(data, dict) and data.get("status") in ("stopped", "failed"):
        for step in data.get("steps") or []:
            if isinstance(step, dict) and isinstance(step.get("error"), dict):
                return str(step["error"].get("code") or "step_failed")
        return "step_failed"
    return ""


def _describe(scorer: Any) -> dict[str, Any]:
    if scorer is None:
        return {}
    return {"type": type(scorer).__name__, "path": getattr(scorer, "path", ""), "active": getattr(scorer, "active", ""), "base_url": getattr(scorer, "base_url", ""),
            "labels": list(getattr(scorer, "labels", ()))}


def build_scorers(cfg: Any) -> tuple[Scorer | None, Scorer | None]:
    """Verifier and router from ``[planner]`` settings: ``verifier`` / ``router`` are an ONNX model directory,
    ``llama:<base_url>`` (score label log-probabilities on a llama-server), ``trees:<dir>[+<encoder dir>]`` (the
    feature-tree verifier, optionally stacked on an encoder), or "" (verifier off / model picks)."""
    from .cascade_models import ROUTER_QUESTION, VERIFIER_QUESTION, LlamaLabelScorer, onnx_scorer

    def make(spec: str, labels: tuple[str, ...], question: str) -> Scorer | None:
        if not spec:
            return None
        if spec.startswith("llama:"):
            return LlamaLabelScorer(spec.removeprefix("llama:") or cfg.runtime.base_url, labels, question)
        if spec.startswith("trees:"):
            from .cascade_features import FeatureVerifier

            trees, _, enc = spec.removeprefix("trees:").partition("+")
            return FeatureVerifier(resolve(trees), onnx_scorer(resolve(enc)) if enc else None)
        return onnx_scorer(resolve(spec))

    def resolve(spec: str) -> str:
        path = Path(spec).expanduser()
        if not path.is_absolute() and cfg.source:  # relative to the repo root (planner/configs/<name>.toml)
            path = Path(cfg.source).resolve().parents[2] / path
        return str(path)

    p = cfg.planner
    return make(p.verifier, ("no", "yes"), VERIFIER_QUESTION), make(p.router, ROUTER_LABELS, ROUTER_QUESTION)
