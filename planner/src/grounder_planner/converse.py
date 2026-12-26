"""Run a scripted multi-turn session (utterances plus timing hooks) through one ``Conversation``.

A session spec is JSON::

    {"id": "inv-session-interrupt", "location": "Downloads", "platform": "desktop",
     "turns": [{"say": "Find my November hosting invoice."},
               {"say": "Rename it November hosting costs.",
                "hooks": [{"when": "after_tool_calls", "count": 1, "action": "say", "text": "Actually, call it ..."},
                          {"when": "after_tool_calls", "count": 2, "action": "activate_app", "app": "TextEdit"}]}]}

Hooks (``when``):

* ``after_tool_calls`` (``count``): fires once ``count`` calls of this turn reached the server, immediately before
  the next call would be forwarded.
* ``after_act`` (``count``): the same, counting only calls that change something (delivered actions). With
  ``"effects": true`` only deliveries with a consequential effect count (a rename, not the click that selects).
* ``during_generation`` (``step``, ``delay_ms``): ``delay_ms`` after the turn's ``step``-th model call starts.

Actions: ``say`` delivers ``text`` as a new utterance (a correction, or a stop if it is one); ``stop`` delivers a
spoken stop through ``StopController`` (``"key": true`` for the stop key); ``activate_app`` runs the harness's
``--hook-command`` with the app name (the bench brings that app to the front in the VM).

After each turn the harness's ``--turn-check-command`` runs with ``<session id> <turn index> <answer JSON>`` and
must print one JSON object; the planner never sees it.
"""
from __future__ import annotations

import json
import shlex
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .conversation import Conversation, GoalWriter
from .providers.base import Provider, ProviderTurn
from .session import Limits, Trace
from .speech.base import StopController


class ObservedProvider:
    """Wraps a provider to time every generation and tell the hook runner when one starts."""

    def __init__(self, inner: Provider, clock: Callable[[], float] = time.perf_counter) -> None:
        self.inner = inner
        self.clock = clock
        self.on_start: Callable[[], None] | None = None
        self.events: list[dict[str, Any]] = []

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], **kwargs: Any) -> ProviderTurn:
        if self.on_start is not None:
            self.on_start()
        t0 = self.clock()
        row: dict[str, Any] = {"start_t": t0, "tools": bool(tools)}
        self.events.append(row)
        try:
            return self.inner.chat(messages, tools, **kwargs)
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            row["end_t"] = self.clock()
            row["ms"] = round((row["end_t"] - t0) * 1000, 1)

    def describe(self) -> dict[str, Any]:
        return self.inner.describe()


@dataclass
class Hook:
    spec: dict[str, Any]
    fired_t: float | None = None
    result: str = ""


class HookRunner:
    def __init__(self, conv: Conversation, hooks: list[dict[str, Any]], controller: StopController,
                 hook_command: list[str], provider: ObservedProvider, trace: Trace,
                 clock: Callable[[], float] = time.perf_counter) -> None:
        self.conv = conv
        self.hooks = [Hook(dict(h)) for h in hooks or []]
        self.controller = controller
        self.hook_command = hook_command
        self.provider = provider
        self.trace = trace
        self.clock = clock
        self.generations = 0
        self._lock = threading.Lock()
        self.timers: list[threading.Timer] = []

    def install(self) -> None:
        self.conv.before_dispatch = self.before_dispatch
        self.provider.on_start = self.on_generation

    def uninstall(self) -> None:
        self.conv.before_dispatch = None
        self.provider.on_start = None
        for timer in self.timers:
            timer.cancel()

    def before_dispatch(self) -> None:
        turn = self.conv.turn
        if turn is None:
            return
        for hook in self.hooks:
            if hook.fired_t is not None:
                continue
            when = hook.spec.get("when")
            count = int(hook.spec.get("count", 1))
            acts = turn.effects if hook.spec.get("effects") else turn.mutations
            if (when == "after_tool_calls" and turn.dispatched >= count) or (when == "after_act" and acts >= count):
                self.fire(hook)

    def on_generation(self) -> None:
        with self._lock:
            self.generations += 1
            n = self.generations
        for hook in self.hooks:
            if hook.fired_t is None and hook.spec.get("when") == "during_generation" and int(hook.spec.get("step", 1)) == n:
                timer = threading.Timer(float(hook.spec.get("delay_ms", 0)) / 1000, self.fire, args=(hook,))
                timer.daemon = True
                self.timers.append(timer)
                timer.start()

    def fire(self, hook: Hook) -> None:
        with self._lock:
            if hook.fired_t is not None:
                return
            hook.fired_t = self.clock()
        action = hook.spec.get("action")
        text = str(hook.spec.get("text") or "")
        if action == "stop":
            if hook.spec.get("key"):
                self.controller.key_event(hook.fired_t)
            elif not self.controller.observe_partial(text or "Stop.", t=hook.fired_t, spoken_t=hook.fired_t):
                self.controller.key_event(hook.fired_t)
            hook.result = "stop"
        elif action == "say":
            if self.controller.observe_partial(text, t=hook.fired_t, spoken_t=hook.fired_t):
                hook.result = "stop"
            else:
                hook.result = self.conv.interrupt(text)
        elif action == "activate_app":
            if not self.hook_command:
                hook.result = "no_hook_command"
            else:
                proc = subprocess.run([*self.hook_command, "activate_app", str(hook.spec.get("app") or "")],
                                      capture_output=True, text=True, timeout=30)
                hook.result = (proc.stdout.strip().splitlines() or [f"rc={proc.returncode}"])[-1][:300]
        else:
            hook.result = f"unknown action {action!r}"
        self.trace.write("hook", spec=hook.spec, result=hook.result,
                         dispatched=self.conv.turn.dispatched if self.conv.turn else None)

    def record(self, turn_started: float) -> list[dict[str, Any]]:
        return [{**h.spec, "fired": h.fired_t is not None, "result": h.result,
                 "fired_ms": round((h.fired_t - turn_started) * 1000, 1) if h.fired_t is not None else None}
                for h in self.hooks]


def stop_ack_record(controller: StopController, conv: Conversation, provider: ObservedProvider) -> dict[str, Any]:
    ev = controller.event
    if ev is None:
        return {}
    out: dict[str, Any] = {"source": ev.source, "text": ev.text}
    for key in ("ack_latency_s", "cancel_latency_s", "recognition_delay_s"):
        value = getattr(ev, key)
        out[key.replace("_s", "_ms")] = round(value * 1000, 2) if value is not None else None
    # how long the generation that was running when the stop came took to return
    for row in provider.events:
        if row.get("start_t", 0) <= ev.trigger_t and row.get("end_t", float("inf")) >= ev.trigger_t:
            out["generation_return_ms"] = round((row["end_t"] - ev.trigger_t) * 1000, 1)
            out["generation_cancelled"] = "error" in row
    return out


def load_spec(path: str | Path) -> dict[str, Any]:
    spec = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(spec.get("turns"), list) or not spec["turns"]:
        raise ValueError("a session spec needs a non-empty turns list")
    return spec


def run_check(command: list[str], session_id: str, index: int, answer: Any) -> dict[str, Any]:
    if not command:
        return {}
    payload = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
    try:
        proc = subprocess.run([*command, session_id, str(index), payload or ""], capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return {"ok": False, "passed": False, "message": "turn check timed out"}
    lines = [line for line in proc.stdout.strip().splitlines() if line.startswith("{")]
    if not lines:
        return {"ok": False, "passed": False, "message": f"turn check printed nothing (rc={proc.returncode}): {proc.stderr[-300:]}"}
    try:
        return json.loads(lines[-1])
    except json.JSONDecodeError:
        return {"ok": False, "passed": False, "message": lines[-1][:300]}


async def run_conversation(client: Any, provider: Provider, spec: dict[str, Any], *, limits: Limits, trace: Trace,
                           goal_writer: GoalWriter | None = None, turn_check: list[str] | None = None,
                           hook_command: list[str] | None = None, include_instructions: bool = True, arm: str = "plain", max_elements: int = 40,
                           on_turn: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    observed = ObservedProvider(provider)
    conv = Conversation(client, observed, platform=spec.get("platform", "desktop"), limits=limits, trace=trace,
                        goal_writer=goal_writer, default_location=spec.get("location", ""),
                        include_instructions=include_instructions, arm=arm, max_elements=max_elements)
    turns_out = []
    for index, turn in enumerate(spec["turns"]):
        controller = StopController()
        controller.add_listener(conv.stop_listener)
        hooks = HookRunner(conv, turn.get("hooks") or [], controller, list(hook_command or []), observed, trace)
        hooks.install()
        started = time.perf_counter()
        try:
            report = await conv.say(str(turn["say"]), heard_t=started)
        finally:
            hooks.uninstall()
        check = run_check(list(turn_check or []), str(spec.get("id", "")), index, report.answer)
        row = {"index": index, "say": turn["say"], "expect": turn.get("expect"), "target": turn.get("target"),
               "report": report.record(), "hooks": hooks.record(started), "stop_ack": stop_ack_record(controller, conv, observed),
               "check": check, "passed": bool(check.get("passed")) if check else None}
        trace.write("turn_checked", index=index, passed=row["passed"], check=check)
        turns_out.append(row)
        if on_turn:
            on_turn(row)
    passed = [t["passed"] for t in turns_out]
    return {"session": spec.get("id"), "turns": turns_out, "refs": conv.refs,
            "delivered": [d.record() for d in conv.delivered], "goal_history": conv.goal_history,
            "generations": [{k: v for k, v in e.items() if k not in ("start_t", "end_t")} for e in observed.events],
            "passed": all(p is True for p in passed) if passed and all(p is not None for p in passed) else None}


def parse_command(text: str) -> list[str]:
    return shlex.split(text) if text else []
