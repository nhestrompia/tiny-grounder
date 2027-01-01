"""Talk to interrupt: the executor's pause point between steps, driven by the listener (speech/listener.py).

VoiceSession calls ``interrupt_point`` before each step and once after the last one (session.py, one small hook).
When no hook is set (benchmarks, typed requests) it returns the plan unchanged. With ``INTERRUPT_HOOK`` set to an
``InterruptGate``:

* nobody is talking and no interrupt is queued: the plan goes on at once;
* the user is talking (VAD) or a turn is being classified: the executor waits here, after its current step, until
  the turn's verdict is known; then
  * ``other`` (not for the agent): resume at once;
  * ``stop``: end cleanly, saying what was done ("Stopped. Done: open Safari.");
  * ``hold``: wait for the next directed turn ("go on", a correction, a stop...), at most ``hold_s``;
  * ``correction``: the request with the new words ("X, actually Y", cleanup.py) is compiled again (rules, then the
    E4B splitter); steps already done are dropped; the goal the finish rule checks becomes the new request;
  * ``addition``: the added request's steps run after the plan; the goal grows by "and <added>".

Esc Esc / Ctrl-C are not here: they cancel the request task at once (assistant/listen.py).
"""
from __future__ import annotations

import asyncio
import contextvars
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .turns import Verdict, merge_correction

INTERRUPT_HOOK: contextvars.ContextVar[Any] = contextvars.ContextVar("grounder_voice_interrupt_hook", default=None)


@dataclass
class InterruptRecord:
    kind: str
    heard: str
    words: str
    speech_end_t: float | None  # engine clock at the turn's speech end (wall), when known
    verdict_t: float  # when the classifier's verdict reached the gate
    applied_t: float  # when the executor acted on it (resumed, stopped, re-planned)
    waited_s: float  # how long the executor sat at the pause point
    step_running: bool  # the verdict came while a step was still running (the pause waited for that step)
    note: str = ""
    source: str = ""

    def record(self) -> dict[str, Any]:
        d = dict(self.__dict__)
        if self.speech_end_t is not None:
            d["speech_end_to_verdict_ms"] = round((self.verdict_t - self.speech_end_t) * 1000, 1)
            d["speech_end_to_applied_ms"] = round((self.applied_t - self.speech_end_t) * 1000, 1)
        return d


@dataclass
class InterruptGate:
    """One per listening session. ``speech_end_clock(audio_t) -> clock time`` maps a stream position to the engine
    clock (a real-time source: ``t0 + audio_t``); None leaves the speech-end latencies out."""

    listener: Any
    platform: str = "macos"
    hold_s: float = 30.0
    speech_end_clock: Callable[[float], float | None] | None = None
    clock: Callable[[], float] = time.perf_counter
    on_record: Callable[[InterruptRecord], None] | None = None
    choices: Any = None  # choices.ChoiceLog: watches each session for silent picks
    records: list[InterruptRecord] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.queue: asyncio.Queue = self.listener.subscribe()
        self.step_started = self.clock()

    def drain(self) -> None:
        """Forget interrupts from before this request (call when a request starts)."""
        while not self.queue.empty():
            self.queue.get_nowait()

    def _next_nowait(self) -> Any:
        while not self.queue.empty():
            ev = self.queue.get_nowait()
            if ev.kind == "interrupt":
                return ev
        return None

    async def _wait(self, timeout: float | None) -> Any:
        """The next interrupt event; None when the listener went quiet without one (a cough, a door) or on timeout."""
        deadline = None if timeout is None else self.clock() + timeout
        while True:
            ev = self._next_nowait()
            if ev is not None:
                return ev
            if timeout is None and not self.listener.busy:
                return None
            if deadline is not None and self.clock() >= deadline:
                return None
            try:
                ev = await asyncio.wait_for(self.queue.get(), 0.02)
            except asyncio.TimeoutError:
                continue
            if ev.kind == "interrupt":
                return ev

    def _speech_end(self, ev: Any) -> float | None:
        if self.speech_end_clock is None:
            return None
        return self.speech_end_clock(ev.data.get("speech_end_audio_t", ev.audio_t))

    def _note(self, ev: Any, arrived: float, paused: float, applied: float, step_running: bool, note: str = "") -> None:
        v: Verdict | None = ev.data.get("verdict")
        rec = InterruptRecord(ev.data.get("kind", "other"), ev.data.get("heard", ""), ev.text, self._speech_end(ev),
                              arrived, applied, round(applied - paused, 3), step_running, note,
                              v.source if v is not None else "")
        self.records.append(rec)
        if self.on_record is not None:
            self.on_record(rec)

    async def __call__(self, session: Any, plan: list[Any], done: list[Any], result: Any) -> Any:
        if self.choices is not None:
            self.choices.watch(session)
        paused = self.clock()
        ev = self._next_nowait()
        step_running = ev is not None  # it arrived while the step ran
        if ev is None:
            if not self.listener.busy:
                self.step_started = self.clock()
                return plan
            ev = await self._wait(None)
            if ev is None:  # speech that never became a turn
                self.step_started = self.clock()
                return plan
        arrived = ev.t
        session.trace.write("voice_interrupt", kind=ev.data.get("kind"), heard=ev.data.get("heard"), words=ev.text,
                            source=ev.data.get("source"), waited_s=round(self.clock() - paused, 3))
        while True:
            kind = ev.data.get("kind", "other")
            if kind in ("other", "resume"):
                self._note(ev, arrived, paused, self.clock(), step_running)
                self.step_started = self.clock()
                return plan
            if kind == "stop":
                self._note(ev, arrived, paused, self.clock(), step_running)
                return await stop_cleanly(session, result, "you said stop")
            if kind == "hold":
                self._note(ev, arrived, paused, self.clock(), step_running, "holding")
                nxt = await self._wait(self.hold_s)
                if nxt is None:
                    return await stop_cleanly(session, result, f"no word for {self.hold_s:.0f} s after a hold")
                ev, arrived, step_running = nxt, nxt.t, False
                if nxt.data.get("kind") == "hold":
                    continue
                continue
            if kind == "correction":
                v = ev.data.get("verdict")
                if v is not None and str(v.reason).startswith("choice:"):
                    if not ev.text:  # "the other one" with no single other: ask which
                        ch = v.choice
                        opts = [o for o in (ch.options if ch is not None else []) if ch is None or o != ch.chosen][:3]
                        q = f"Which one do you mean: {' or '.join(repr(o) for o in opts)}?" if opts else "Which one do you mean?"
                        self._note(ev, arrived, paused, self.clock(), step_running, "asked which one")
                        if opts and getattr(session, "memory", None) is not None and session.settings.learn:
                            # the answer ("the second one", "the Sound one") then resolves against these options
                            session.memory.set_pending_ask({"request": ch.request if ch is not None else session.request,
                                                            "phrase": ch.want if ch is not None else "", "labels": opts,
                                                            "app": getattr(session, "current_app", ""), "step": None})
                        return await session.ask_user(result, q, "choice was ambiguous")
                    new = ev.text  # the whole corrected request (the step's words replaced by the picked label)
                else:
                    new = merge_correction(session.request, ev.text)
                steps = await compile_text(session, new)
                if not steps:
                    self._note(ev, arrived, paused, self.clock(), step_running, f"no plan for {new!r}")
                    return await session.ask_user(result, f"Sorry, what should I do instead of {session.request!r}?",
                                                  "correction did not compile")
                keep = undone(steps, done)
                set_request(session, new)
                session.trace.write("voice_interrupt_plan", kind="correction", request=new,
                                    steps=[s.record() for s in keep])
                self._note(ev, arrived, paused, self.clock(), step_running, f"re-planned: {new}")
                self.step_started = self.clock()
                return keep
            if kind == "addition":
                steps = await compile_text(session, ev.text)
                if not steps:
                    self._note(ev, arrived, paused, self.clock(), step_running, f"no plan for {ev.text!r}")
                    return plan
                set_request(session, f"{session.request} and {ev.text}")
                session.trace.write("voice_interrupt_plan", kind="addition", request=session.request,
                                    steps=[s.record() for s in steps])
                self._note(ev, arrived, paused, self.clock(), step_running, f"added: {ev.text}")
                self.step_started = self.clock()
                return list(plan) + list(steps)
            self._note(ev, arrived, paused, self.clock(), step_running, f"unknown kind {kind}")
            return plan


async def compile_text(session: Any, text: str) -> list[Any]:
    """Steps for ``text`` the way the session plans: the rules, then the E4B splitter."""
    from .session import site_by_search
    from .split import value_read
    from .steps import compile_request

    os_key = "windows" if session.platform_key() == "windows" else "macos"
    rules = compile_request(text, os_key, session.settings.strict)
    steps: list[Any] = list(rules[0]) if rules else []
    if session.settings.splitter == "grammar":
        from . import split

        if not (rules and split.shape(rules[0]) in split.FAST_SHAPES):
            got, _why = await session.grammar_split(text)
            steps = got or steps
    return value_read(site_by_search(text, steps), text) if steps else []


def undone(steps: list[Any], done: list[Any]) -> list[Any]:
    """The new plan without its leading steps that already ran and were verified (same type and arguments)."""
    ran = [(s.type, s.args) for s, _ in done]
    out = list(steps)
    while out and (out[0].type, out[0].args) in ran:
        out.pop(0)
    return out


def set_request(session: Any, request: str) -> None:
    session.request = request
    session.goal = f"Goal: {request}"
    if getattr(session, "cstate", None) is not None:
        session.cstate.goal = session.goal


async def stop_cleanly(session: Any, result: Any, why: str) -> Any:
    """End the request now, saying what was done. The receipt is a ``blocked`` done that starts with "Stopped"."""
    from .session import StepReport

    did = [r.step.get("type", "") + (f" {next(iter(r.step.get('args', {}).values()), '')}" if r.step.get("args") else "")
           for r in session.reports if r.ok and r.path not in ("ask", "stop")]
    session.reports.append(StepReport({"type": "stop", "args": {"reason": why}}, ok=True, path="stop"))
    text = "Stopped." + (f" Done: {'; '.join(d.strip() for d in did)}." if did else " Nothing was done yet.")
    session.trace.write("voice_stopped", why=why, done=did)
    await session._send_done({"blocked": text}, result)
    result.outcome = "done"
    return result
