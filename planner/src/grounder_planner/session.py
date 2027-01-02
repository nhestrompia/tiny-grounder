"""The plain-MCP planner loop: the model picks tool calls, the server's receipts go back verbatim.

Text only. Caps on turns and wall time, repeat detection (an action repeated in the same state: return the previous
evidence without dispatching and ask for a different action; a read -- screenshot, ocr, snapshot, find, read_rows --
is sent again and counts only if its result is identical; on a second stall without a state change in between,
stop), and a JSONL trace. A text-only provider's screenshot call is answered with the server's ocr of the same
surface (marked as such), or with a note to use snapshot/find where ocr is not offered.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from .client import GrounderClient, GrounderError, Receipt
from .conventions import PROMPT_VERSION, conventions_for
from .history import window_messages
from .textcalls import parse_text_call
from .platforms import detect_desktop_os, surface_label
from .procedures import cards as proc_cards
from .procedures.postconditions import verify as verify_macro
from .procedures.macros import BY_NAME as MACROS_BY_NAME, MacroContext, MacroStop, describe_result, macros_for, platform_key
from .providers.base import Provider, ProviderError, ProviderTurn, ToolCall

BASE_PROMPT = (
    "You operate a {surface} through the tools of the tiny-grounder MCP server. Complete the user's goal using "
    "tool calls only. Do not answer from memory: get every fact from a tool receipt. Receipts are current; "
    "use refs exactly as they appear in the latest receipt. Prefer one well-formed call per turn. When the goal "
    "is reached, call done exactly once with the result the goal asks for. Never write a tool call as plain text."
)
SURFACES = {"web": "web browser", "desktop": "macOS desktop"}
NUDGE = "No tool call was received. Continue with a tool call, or call done with the result."
READ_TOOLS = {"screenshot", "ocr", "snapshot", "find", "read_rows"}  # a repeat counts as a stall only if its result is identical
SCREENSHOT_AS_OCR = "screenshot shown as OCR text (this planner reads text only):\n"
NO_SCREENSHOT = ("screenshot is not available to this text-only planner and the server offers no ocr; "
                 "use snapshot or find instead.")
READ_REPEAT_NOTE = ("Repeated read: this same call in this same state returned exactly the same result again. "
                    "Choose a different action.\n")
REPEAT_NOTE = (
    "Repeated call: you already made exactly this call in this same state, so it was not sent again. "
    "Its previous result follows. Choose a different action.\n"
)


PROCEDURES_NOTE = ("Planner macros: the extra tools save_file, save_as, menu_path, rename_item, copy_paste and the like "
                   "each run a whole sub-procedure as real tiny-grounder calls and return every receipt. Prefer a "
                   "macro when one fits the step; use the plain tools otherwise.")


def system_prompt(platform: str, instructions: str = "", desktop_os: str = "", conventions: bool = False,
                  cards: str = "", macros: bool = False) -> str:
    """Prompt v1 is the base prompt plus the server's instructions. Prompt v2 (conventions=True) also carries
    tiny-grounder's platform conventions verbatim, unless the server's own instructions already contain them.
    With procedures on, the app procedure cards (and a note on the macro tools) follow the conventions block."""
    surface = surface_label(platform, desktop_os) if platform in ("web", "desktop") else SURFACES.get(platform, platform)
    text = BASE_PROMPT.format(surface=surface)
    conv = conventions_for(platform, desktop_os) if conventions else ""
    if conv and conv not in instructions:
        text += f"\n\ntiny-grounder conventions:\n{conv}"
    if macros:
        text += f"\n\n{PROCEDURES_NOTE}"
    if cards.strip():
        text += f"\n\nApp procedure cards:\n{cards.strip()}"
    return f"{text}\n\nServer instructions:\n{instructions.strip()}" if instructions.strip() else text


class Trace:
    def __init__(self, path: str | Path | None) -> None:
        self.path = Path(path) if path else None
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.events: list[dict[str, Any]] = []

    def write(self, event: str, **payload: Any) -> None:
        row = {"type": event, "time": round(time.time(), 3), **payload}
        self.events.append(row)
        if self.path:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


class RssSampler:
    """Peak resident memory of this process and its descendants, sampled with psutil (not estimated)."""

    def __init__(self, interval: float = 0.25, pid: int | None = None) -> None:
        self.interval = interval
        self.pid = pid or os.getpid()
        self.peak_total = 0
        self.peak_self = 0
        self.peak_children = 0
        self.samples = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def sample(self) -> None:
        import psutil

        try:
            proc = psutil.Process(self.pid)
            own = proc.memory_info().rss
            kids = 0
            for child in proc.children(recursive=True):
                try:
                    kids += child.memory_info().rss
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return
        self.samples += 1
        self.peak_self = max(self.peak_self, own)
        self.peak_children = max(self.peak_children, kids)
        self.peak_total = max(self.peak_total, own + kids)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.sample()
            self._stop.wait(self.interval)

    def __enter__(self) -> "RssSampler":
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        self.sample()

    def record(self) -> dict[str, Any]:
        mb = 1024 * 1024
        return {"peak_rss_mb": round(self.peak_total / mb, 1), "peak_planner_rss_mb": round(self.peak_self / mb, 1),
                "peak_children_rss_mb": round(self.peak_children / mb, 1), "rss_samples": self.samples}


@dataclass
class Limits:
    max_turns: int = 25
    max_wall_seconds: float = 300.0
    result_chars: int = 12000
    thinking: bool = False
    conventions: bool = True  # plain arm prompt v2: add tiny-grounder's platform conventions (False = prompt v1)
    history_window: int = 0  # plain arm: keep this many latest receipts in full, stub older ones (0 = full history)
    stub_chars: int = 120
    procedures: bool = False  # plain arm: per-app procedure cards in the prompt plus the planner-run macro tools
    text_calls: bool = False  # plain arm: dispatch the first tool call a model wrote as text (see textcalls.py)
    postconditions: bool = True  # with procedures: check each macro's effect and refuse done completed while unverified


@dataclass
class SessionResult:
    outcome: str
    done_called: bool = False
    answer: Any = None
    done_args: dict[str, Any] = field(default_factory=dict)
    turns: int = 0
    calls: int = 0
    error_calls: int = 0
    errors_by_code: dict[str, int] = field(default_factory=dict)
    invalid_calls: int = 0
    repeats: int = 0
    nudges: int = 0
    wall_seconds: float = 0.0
    first_dispatch_ms: float | None = None
    first_step_ms: float | None = None
    prompt_tokens: int = 0
    cached_tokens: int = 0
    prefill_tokens: int = 0
    generated_tokens: int = 0
    prefill_ms: float = 0.0
    decode_ms: float = 0.0
    steps: list[dict[str, Any]] = field(default_factory=list)
    receipts: list[str] = field(default_factory=list)
    error: str = ""
    arm: str = "plain"
    rejected_decisions: int = 0  # compact arm: decisions refused before dispatch
    rejections_by_code: dict[str, int] = field(default_factory=dict)
    auto_calls: int = 0  # compact arm: planner-initiated observations (initial, refresh, recovery)
    handback: str = ""  # compact arm: the question (ask) or reason (stop) handed back to the user
    macro_calls: int = 0  # plain arm with procedures: macros the model called (each expands to several calls)
    macros_verified: int = 0  # ... whose postcondition check passed
    macros_unverified: int = 0  # ... whose check failed or found no evidence
    done_refused: int = 0  # done completed refused because the last macro was unverified
    done_unverified: int = 0  # done completed let through after the refusal cap, still unverified
    text_calls: int = 0  # tool calls recovered from the model's text (limits.text_calls)
    skill_calls: int = 0  # skills mode: skills the planner ran for the model
    skills_verified: int = 0  # ... whose postcondition held
    skills_unverified: int = 0  # ... that ran but whose postcondition did not hold
    skills_failed: int = 0  # ... that failed (refused, not found, ambiguous, an error)
    voice: dict[str, Any] = field(default_factory=dict)  # voice mode: request, plan path, per-step paths and model calls
    skill_sequence: list[str] = field(default_factory=list)  # skills mode: the skills chosen, in order (finish too)

    @property
    def cache_hit_rate(self) -> float:
        return self.cached_tokens / self.prompt_tokens if self.prompt_tokens else 0.0

    def record(self) -> dict[str, Any]:
        out = asdict(self)
        out.pop("receipts")
        out["cache_hit_rate"] = round(self.cache_hit_rate, 4)
        n = len(self.steps) or 1
        out["mean_prefill_tokens_per_step"] = round(self.prefill_tokens / n, 1)
        out["mean_prompt_tokens_per_step"] = round(self.prompt_tokens / n, 1)
        return out


def call_key(call: ToolCall, state: tuple[str, Any]) -> str:
    return json.dumps([call.name, call.arguments, list(state)], sort_keys=True, default=str)


def truncate(text: str, cap: int) -> str:
    if len(text) <= cap:
        return text
    return text[:cap] + f"\n[truncated by the planner: {len(text) - cap} characters omitted]"


class PlannerSession:
    """``gate`` (optional): an object whose ``should_stop()`` is checked immediately before every dispatch (and
    before every model turn); True ends the run with outcome ``stopped`` and nothing further is sent.
    ``cancel`` (optional): a ``threading.Event`` handed to providers that accept it, so a stop aborts the
    in-flight generation; a cancelled generation also ends the run as ``stopped``."""

    def __init__(self, client: GrounderClient, provider: Provider, goal: str, platform: str = "web",
                 limits: Limits | None = None, trace: Trace | None = None, include_instructions: bool = True,
                 gate: Any = None, cancel: threading.Event | None = None, desktop_os: str = "",
                 images: bool = False) -> None:
        self.images = images  # planner.plain_images: screenshots as images, if the provider accepts them
        self.desktop_os = desktop_os  # "" = detect from the server (see resolve_desktop_os)
        self.gate = gate
        self.cancel = cancel
        self.client = client
        self.provider = provider
        self.goal = goal
        self.platform = platform
        self.limits = limits or Limits()
        self.trace = trace or Trace(None)
        self.include_instructions = include_instructions
        self.messages: list[dict[str, Any]] = []
        self.seen: dict[str, str] = {}
        self.state: tuple[str, Any] = ("", None)
        self.card_apps: set[str] = set()  # apps whose procedure card the model has already been given
        self.unverified = ""  # evidence of the last macro whose postcondition did not hold ("" = none pending)
        self.last_listing: Any = None  # the latest receipt that listed refs: macros read labels (file names) from it

    def _gate_stops(self, where: str, turn: int) -> bool:
        if self.gate is None or not self.gate.should_stop():
            return False
        self.trace.write("gate_stop", where=where, turn=turn)
        return True

    def resolve_desktop_os(self) -> str:
        """The desktop OS ("macos" or "windows"); empty on web. Detected once from the server's own words."""
        if self.platform != "desktop":
            return ""
        if not self.desktop_os:
            tools = getattr(self.client, "tools", {}) or {}
            self.desktop_os = detect_desktop_os(getattr(self.client, "instructions", "") or "",
                                                tools.values() if isinstance(tools, dict) else tools)
        return self.desktop_os

    def macro_tools(self) -> list[dict[str, Any]]:
        if not self.limits.procedures:
            return []
        return [m.openai() for m in macros_for(self.platform, self.resolve_desktop_os()) if m.name not in self.client.tools]

    def initial_messages(self) -> list[dict[str, Any]]:
        instructions = self.client.instructions if self.include_instructions else ""
        cards = ""
        if self.limits.procedures:
            picked = proc_cards.cards_for_goal(self.goal, self.platform, self.resolve_desktop_os())
            self.card_apps.update(c.app for c in picked)
            cards = proc_cards.render(picked)
        prompt = system_prompt(self.platform, instructions, self.resolve_desktop_os(), self.limits.conventions,
                               cards=cards, macros=bool(self.macro_tools()))
        return [{"role": "system", "content": prompt}, {"role": "user", "content": self.goal}]

    def surface_card(self, surface: str) -> str:
        """The procedure card of a newly seen app surface (once per app), to append to that receipt."""
        if not self.limits.procedures or not surface:
            return ""
        card = proc_cards.card_for_surface(surface, self.platform, self.resolve_desktop_os())
        if card is None or card.app in self.card_apps:
            return ""
        self.card_apps.add(card.app)
        self.trace.write("card_added", app=card.app, surface=surface)
        return f"\n\nApp procedure card (from the planner):\n{card.text}"

    async def run(self) -> SessionResult:
        result = SessionResult(outcome="running")
        tools = self.client.openai_tools() + self.macro_tools()
        self.messages = self.initial_messages()
        started = time.monotonic()
        self.trace.write("session_start", goal=self.goal, platform=self.platform, desktop_os=self.resolve_desktop_os(),
                         tools=[t["function"]["name"] for t in tools], tool_schemas=tools,
                         history_window=self.limits.history_window, stub_chars=self.limits.stub_chars,
                         prompt_version=PROMPT_VERSION if self.limits.conventions else "v1",
                         procedures=self.limits.procedures, cards=sorted(self.card_apps),
                         system_prompt=self.messages[0]["content"], limits=asdict(self.limits))
        no_call_streak = 0
        stalls = 0
        try:
            while True:
                elapsed = time.monotonic() - started
                if result.turns >= self.limits.max_turns:
                    result.outcome = "turn_cap"
                    break
                if elapsed >= self.limits.max_wall_seconds:
                    result.outcome = "wall_cap"
                    break
                if self._gate_stops("before_model", result.turns):
                    result.outcome = "stopped"
                    break
                turn = await self._model_turn(tools, result)
                if turn is None:
                    break
                if result.first_step_ms is None:
                    result.first_step_ms = round((time.monotonic() - started) * 1000, 1)
                if not turn.tool_calls and self.limits.text_calls:
                    turn = self._recover_text_call(turn, tools, result)
                if not turn.tool_calls:
                    no_call_streak += 1
                    if no_call_streak >= 2:
                        result.outcome = "no_tool_call"
                        result.answer = turn.content.strip() or None
                        break
                    result.nudges += 1
                    self.messages.append({"role": "user", "content": NUDGE})
                    continue
                no_call_streak = 0
                stop = False
                for call in turn.tool_calls:
                    before = self.state
                    status = await self._dispatch(call, result, started)
                    if status == "ok" and self.state != before:
                        stalls = 0  # progress: a later repeat is a fresh stall, not the second one
                    if status == "done":
                        result.outcome = "done"
                        stop = True
                        break
                    if status == "repeat":
                        stalls += 1
                        if stalls >= 2:
                            result.outcome = "stalled"
                            stop = True
                            break
                    if status == "fatal":
                        result.outcome = "server_error"
                        stop = True
                        break
                    if status == "stopped":
                        result.outcome = "stopped"
                        stop = True
                        break
                if stop:
                    break
        finally:
            result.wall_seconds = round(time.monotonic() - started, 3)
            self.trace.write("session_end", **{k: v for k, v in result.record().items() if k != "steps"})
            # the full, unwindowed conversation exactly as the session built it (native-v2 SFT reads this)
            self.trace.write("transcript", messages=self.messages)
        return result

    async def _model_turn(self, tools: list[dict[str, Any]], result: SessionResult) -> ProviderTurn | None:
        kwargs: dict[str, Any] = {"thinking": self.limits.thinking}
        if self.cancel is not None:
            kwargs["cancel"] = self.cancel
        try:
            messages = window_messages(self.messages, self.limits.history_window, self.limits.stub_chars)
            turn = await asyncio.to_thread(self.provider.chat, messages, tools, **kwargs)
        except ProviderError as exc:
            if self.cancel is not None and self.cancel.is_set():
                result.outcome = "stopped"
                self.trace.write("generation_cancelled", turn=result.turns, error=str(exc))
                return None
            result.outcome = "model_error"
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
        step = {"turn": result.turns, **asdict(u), "cache_hit_rate": round(u.cache_hit_rate, 4), "calls": len(turn.tool_calls)}
        result.steps.append(step)
        self.trace.write("model_step", **step, content=turn.content, reasoning_chars=len(turn.reasoning),
                         tool_calls=[asdict(c) for c in turn.tool_calls])
        calls = [replace(c, id=c.id or f"call_{result.turns}_{i}") for i, c in enumerate(turn.tool_calls)]
        message: dict[str, Any] = {"role": "assistant", "content": turn.content}
        if calls:
            message["tool_calls"] = [
                {"id": c.id, "type": "function",
                 "function": {"name": c.name, "arguments": json.dumps(c.arguments, ensure_ascii=False)}}
                for c in calls
            ]
        self.messages.append(message)
        return replace(turn, tool_calls=calls)

    def _recover_text_call(self, turn: ProviderTurn, tools: list[dict[str, Any]], result: SessionResult) -> ProviderTurn:
        schemas = {t["function"]["name"]: t["function"].get("parameters") or {} for t in tools}
        call = parse_text_call(turn.content, schemas, call_id=f"call_{result.turns}_text")
        if call is None:
            return turn
        result.text_calls += 1
        self.trace.write("text_call", turn=result.turns, name=call.name, args=call.arguments, content=turn.content)
        # the transcript shows the structured call in place of the text, so the model sees the format it should use
        self.messages[-1] = {"role": "assistant", "content": "", "tool_calls": [
            {"id": call.id, "type": "function",
             "function": {"name": call.name, "arguments": json.dumps(call.arguments, ensure_ascii=False)}}]}
        return replace(turn, tool_calls=[call])

    def _reply(self, call: ToolCall, index_id: str, content: str) -> None:
        self.messages.append({"role": "tool", "tool_call_id": index_id, "name": call.name, "content": content})

    async def _dispatch(self, call: ToolCall, result: SessionResult, started: float) -> str:
        call_id = call.id
        if not call.invalid and call.name not in self.client.tools and self.limits.procedures and call.name in MACROS_BY_NAME:
            return await self._dispatch_macro(call, result, started)
        if call.invalid or call.name not in self.client.tools:
            reason = call.invalid or f"unknown tool {call.name!r}; available: {', '.join(self.client.tools)}"
            result.invalid_calls += 1
            self.trace.write("invalid_call", turn=result.turns, name=call.name, reason=reason)
            self._reply(call, call_id, f"Invalid tool call: {reason}")
            return "invalid"
        if call.name == "done" and self.unverified and claims_completed(call.arguments):
            if result.done_refused < DONE_REFUSAL_CAP:
                result.done_refused += 1
                self.trace.write("done_refused", turn=result.turns, args=call.arguments, evidence=self.unverified)
                self._reply(call, call_id, DONE_REFUSED.format(evidence=self.unverified))
                return "refused"
            result.done_unverified += 1
            self.trace.write("done_unverified", turn=result.turns, args=call.arguments, evidence=self.unverified)
        if call.name == "act" and self.unverified:
            self.unverified = ""  # the model acted again: the last effect is no longer the unverified macro
        send = call
        if call.name == "screenshot" and not (self.images and getattr(self.provider, "accepts_images", False)):
            # A text-only model gets nothing from an image: read the same surface's text with ocr instead.
            if "ocr" not in self.client.tools:
                self.trace.write("screenshot_unavailable", turn=result.turns, args=call.arguments)
                self._reply(call, call_id, NO_SCREENSHOT)
                return "unavailable"
            props = (getattr(self.client.tools["ocr"], "schema", None) or {}).get("properties") or {}
            send = replace(call, name="ocr", arguments={k: v for k, v in call.arguments.items() if k in props})
            self.trace.write("screenshot_as_ocr", turn=result.turns, args=call.arguments, sent=send.arguments)
        key = call_key(call, self.state)
        read = call.name in READ_TOOLS
        if key in self.seen and not read:
            result.repeats += 1
            self.trace.write("repeat", turn=result.turns, name=call.name, args=call.arguments, state=list(self.state))
            self._reply(call, call_id, REPEAT_NOTE + self.seen[key])
            return "repeat"
        if self._gate_stops("before_dispatch", result.turns):
            self.trace.write("not_dispatched", turn=result.turns, name=call.name, args=call.arguments)
            return "stopped"
        if result.first_dispatch_ms is None:
            result.first_dispatch_ms = round((time.monotonic() - started) * 1000, 1)
        try:
            receipt = await self.client.call(send.name, send.arguments)
        except GrounderError as exc:
            result.calls += 1
            result.error_calls += 1
            result.errors_by_code[exc.code] = result.errors_by_code.get(exc.code, 0) + 1
            self.trace.write("call", turn=result.turns, name=call.name, args=call.arguments, ok=False, error_code=exc.code,
                             error_detail=exc.detail)
            self._reply(call, call_id, f"Tool call failed: {exc}")
            return "fatal" if exc.code == "transport" else "error"
        result.calls += 1
        content = truncate(receipt.text, self.limits.result_chars)
        if send is not call:
            content = SCREENSHOT_AS_OCR + content
        stalled_read = read and self.seen.get(key) == content
        self.seen[key] = content
        if call.name != "done":
            result.receipts.append(receipt.text)
        if not receipt.ok:
            result.error_calls += 1
            code = receipt.error_code or "server_error"
            result.errors_by_code[code] = result.errors_by_code.get(code, 0) + 1
        self.trace.write("call", turn=result.turns, name=call.name, args=call.arguments, sent_as=send.name, ok=receipt.ok, kind=receipt.kind,
                         surface=receipt.surface, revision=receipt.revision, error_code=receipt.error_code,
                         partial=receipt.partial, refs=len(receipt.refs), elapsed_ms=round(receipt.elapsed_ms, 1),
                         done=receipt.done, receipt=receipt.text)
        if stalled_read:
            # the same read in the same state with an identical result: a stall (it was sent, so it is counted)
            result.repeats += 1
            self.trace.write("repeat", turn=result.turns, name=call.name, args=call.arguments, state=list(self.state),
                             dispatched=True)
            self._reply(call, call_id, READ_REPEAT_NOTE + content)
            return "repeat"
        if receipt.surface:  # error envelopes report surface "" and revision 0: they carry no state
            if self.state == ("", None):
                # The first call ran before any state was known; it observed the state its receipt reports.
                self.seen[call_key(call, receipt.state_key)] = content
            self.state = receipt.state_key
            if receipt.ok and receipt.refs:
                self.last_listing = receipt
        self._reply(call, call_id, content + self.surface_card(receipt.surface))
        if receipt.done:
            result.done_called = True
            result.done_args = call.arguments
            result.answer = done_answer(receipt, call.arguments)
            return "done"
        return "ok"


    async def _dispatch_macro(self, call: ToolCall, result: SessionResult, started: float) -> str:
        """Expand a planner macro into real tiny-grounder calls, run them in order (stopping at the first failure)
        and reply with every receipt. Each expanded call is counted and traced like a model call."""
        macro = MACROS_BY_NAME[call.name]
        problem = macro.check(call.arguments)
        if problem or platform_key(self.platform, self.resolve_desktop_os()) not in macro.platforms:
            reason = problem or f"{call.name} is not available on this platform"
            result.invalid_calls += 1
            self.trace.write("invalid_call", turn=result.turns, name=call.name, reason=reason)
            self._reply(call, call.id, f"Invalid tool call: {reason}")
            return "invalid"
        key = call_key(call, self.state)
        if key in self.seen:
            result.repeats += 1
            self.trace.write("repeat", turn=result.turns, name=call.name, args=call.arguments, state=list(self.state))
            self._reply(call, call.id, REPEAT_NOTE + self.seen[key])
            return "repeat"
        if self._gate_stops("before_dispatch", result.turns):
            self.trace.write("not_dispatched", turn=result.turns, name=call.name, args=call.arguments)
            return "stopped"
        if result.first_dispatch_ms is None:
            result.first_dispatch_ms = round((time.monotonic() - started) * 1000, 1)
        ran: list[tuple[str, dict[str, Any], Receipt]] = []
        cards: list[str] = []

        async def run_one(tool: str, args: dict[str, Any]) -> Receipt:
            if self._gate_stops("before_dispatch", result.turns):
                raise MacroStop("stopped")
            try:
                receipt = await self.client.call(tool, args)
            except GrounderError as exc:
                result.calls += 1
                result.error_calls += 1
                result.errors_by_code[exc.code] = result.errors_by_code.get(exc.code, 0) + 1
                self.trace.write("call", turn=result.turns, name=tool, args=args, macro=call.name, ok=False,
                                 error_code=exc.code, error_detail=exc.detail)
                raise MacroStop("transport" if exc.code == "transport" else exc.code) from exc
            result.calls += 1
            result.receipts.append(receipt.text)
            if not receipt.ok:
                result.error_calls += 1
                code = receipt.error_code or "server_error"
                result.errors_by_code[code] = result.errors_by_code.get(code, 0) + 1
            self.trace.write("call", turn=result.turns, name=tool, args=args, macro=call.name, ok=receipt.ok,
                             kind=receipt.kind, surface=receipt.surface, revision=receipt.revision,
                             error_code=receipt.error_code, partial=receipt.partial, refs=len(receipt.refs),
                             elapsed_ms=round(receipt.elapsed_ms, 1), done=receipt.done, receipt=receipt.text)
            if receipt.surface:
                self.state = receipt.state_key
                if receipt.ok and receipt.refs:
                    self.last_listing = receipt
                card = self.surface_card(receipt.surface)
                if card:
                    cards.append(card)
            ran.append((tool, args, receipt))
            return receipt

        ctx = MacroContext(platform_key(self.platform, self.resolve_desktop_os()), run_one, last=self.last_listing, settle_wait=2.0)
        error = ""
        verified: bool | None = None
        evidence = ""
        result.macro_calls += 1
        try:
            await macro.run(ctx, dict(call.arguments))
        except MacroStop as exc:
            error = str(exc) or "error"
        if not error and self.limits.postconditions:
            try:
                verified, evidence = await verify_macro(call.name, ctx, dict(call.arguments))
            except MacroStop as exc:  # the check's own call hit a transport fault or the stop gate
                error = str(exc) or "error"
        if not self.limits.postconditions:
            pass  # ablation: no checks and no done gate
        elif error:
            self.unverified = f"{call.name} stopped at an error ({error})"
        elif verified is True:
            result.macros_verified += 1
            self.unverified = ""
        elif verified is False:
            result.macros_unverified += 1
            self.unverified = f"{call.name}: {evidence}"
        self.trace.write("macro", turn=result.turns, name=call.name, args=call.arguments, calls=len(ran), error=error,
                         notes=ctx.notes, verified=verified, evidence=evidence)
        content = truncate(describe_result(call.name, ran, ctx.notes, error, verified=verified, evidence=evidence),
                           self.limits.result_chars) + "".join(cards)
        self.seen[key] = content
        self._reply(call, call.id, content)
        if error == "transport":
            return "fatal"
        if error == "stopped":
            return "stopped"
        return "error" if error else "ok"


DONE_REFUSAL_CAP = 2
DONE_REFUSED = ("done was not sent: the last macro's result is not verified ({evidence}). Check the app with a read "
                "(find, snapshot, read_text) or redo the step, then call done; if the goal cannot be met, call done "
                "with blocked or not_found.")


def claims_completed(args: dict[str, Any]) -> bool:
    """A done that claims the goal is met by an action (not an answer, a refusal or a not-found)."""
    res = args.get("result") if isinstance(args.get("result"), dict) else args
    if not isinstance(res, dict):
        return True
    return not ({"answered", "answer", "blocked", "not_found"} & set(res))


def done_answer(receipt: Receipt, args: dict[str, Any]) -> Any:
    res = receipt.done_result
    if isinstance(res, dict) and res.get("type") == "answered" and "value" in res:
        return res["value"]
    given = args.get("result") if isinstance(args.get("result"), dict) else args
    if isinstance(given, dict):
        for key in ("answered", "answer"):
            if key in given:
                return given[key]
    return given
