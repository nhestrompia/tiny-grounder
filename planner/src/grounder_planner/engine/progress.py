"""Live plan and step events from the executor's pause point (assistant/interrupts.py's INTERRUPT_HOOK).

VoiceSession calls the hook before each step and once after the last one, with the remaining plan and the steps done
so far; ``session.reports`` holds every step's report. ``ProgressHook`` turns that into ``plan`` / ``step`` events and
then hands over to the listening engine's InterruptGate (when hands-free listening is on), so talk-to-interrupt works
exactly as in ``grounder-voice --listen``.
"""
from __future__ import annotations

import time
from typing import Any, Callable

Emit = Callable[..., None]

VERBS = {
    "open": "Open", "go_to": "Go to", "search": "Search", "click": "Click", "type": "Type", "toggle": "Turn",
    "select": "Select", "set_value": "Set", "read": "Read", "save": "Save", "save_as": "Save as", "rename": "Rename",
    "replace": "Replace", "copy": "Copy", "move": "Move", "menu": "Menu", "confirm": "Confirm", "new_folder": "New folder",
    "close": "Close", "quit": "Quit", "shell": "Run", "note": "Note", "reminder": "Reminder",
}


def step_label(step: Any) -> str:
    """A short human label for a step ("Open Notes", "Type 'buy milk'", "Turn on dark mode"); never a ref."""
    from .summary import clean

    return clean(_label(step))


def _label(step: Any) -> str:
    kind = getattr(step, "type", "") or (step.get("type", "") if isinstance(step, dict) else "")
    args = getattr(step, "args", None)
    if args is None and isinstance(step, dict):
        args = step.get("args") or {}
    args = dict(args or {})
    if kind == "toggle":
        on = args.get("on")
        what = args.get("setting") or args.get("target") or ""
        return f"Turn {'on' if on else 'off' if on is not None else ''} {what}".replace("  ", " ").strip()
    if kind in ("open", "quit", "unavailable") and args.get("app"):
        return f"{'Quit' if kind == 'quit' else 'Open'} {args['app']}"
    verb = VERBS.get(kind, kind.replace("_", " ").capitalize())
    vals = list(dict.fromkeys(str(v) for k, v in args.items()
                              if v not in (None, "", [], {}) and not isinstance(v, (bool, dict, list))))
    if kind == "type" and vals:
        return f"{verb} '{vals[0][:60]}'"
    return (f"{verb} " + " → ".join(vals[:2])[:80]).strip()


class ProgressHook:
    def __init__(self, emit: Emit, gate: Any = None) -> None:
        self.emit = emit
        self.gate = gate  # InterruptGate, or None (typed / push-to-talk requests: nothing to listen for)
        self.ids: dict[int, str] = {}  # id(Step) -> step id
        self.labels: dict[str, str] = {}
        self.status: dict[str, str] = {}
        self.order: list[str] = []
        self.running: str | None = None
        self.seen_reports = 0
        self.planned = False
        self.n = 0
        self.session: Any = None
        self.current: Any = None  # the running Step
        self.started = time.monotonic()
        self.last_progress = self.started  # the last verified step (or the plan): the watchdog's clock

    def _id(self, step: Any) -> str:
        key = id(step)
        if key not in self.ids:
            self.n += 1
            sid = f"s{self.n}"
            self.ids[key] = sid
            self.labels[sid] = step_label(step)
            self.status[sid] = "pending"
            self.order.append(sid)
        return self.ids[key]

    def _settle(self, session: Any) -> None:
        """Mark the running step with its report (the newest one since the last call)."""
        reports = list(getattr(session, "reports", []) or [])
        new = reports[self.seen_reports:]
        self.seen_reports = len(reports)
        if self.running is None:
            return
        rep = next((r for r in reversed(new) if getattr(r, "path", "") not in ("ask", "stop")), None)
        if rep is None:
            return
        ok = bool(getattr(rep, "ok", False))
        status = "done" if ok else "failed"
        evidence = str(getattr(rep, "evidence", "") or getattr(rep, "error", "") or "")[:300]
        sid, self.running = self.running, None
        self.current = None
        self.status[sid] = status
        if ok:
            self.last_progress = time.monotonic()
        self.emit("step", id=sid, status=status, label=self.labels[sid], evidence=evidence,
                  verified=bool(getattr(rep, "verified", False)), path=getattr(rep, "path", ""))

    async def __call__(self, session: Any, plan: list[Any], done: list[Any], result: Any) -> Any:
        self.session = session
        self._settle(session)
        if self.gate is not None:
            got = await self.gate(session, plan, done, result)
        else:
            got = plan
        if not isinstance(got, list):
            return got  # stopped or asked: finish() marks the rest
        pending = [s for s in got]
        known = {sid for sid in self.order}
        ids = [self._id(s) for s in pending]
        if not self.planned or any(i not in known for i in ids):
            # the first plan, or a re-plan (a correction, an addition, the recovery loop): the whole list again
            self.planned = True
            steps = [{"id": sid, "label": self.labels[sid], "status": self.status[sid]}
                     for sid in self.order if self.status[sid] in ("done", "failed") or sid in ids]
            for sid in self.order:
                if self.status[sid] == "pending" and sid not in ids:
                    self.status[sid] = "skipped"
                    self.emit("step", id=sid, status="skipped", label=self.labels[sid], evidence="re-planned")
            self.emit("plan", steps=steps)
            self.last_progress = time.monotonic()
        if ids:
            sid = ids[0]
            self.running = sid
            self.current = pending[0]
            self.status[sid] = "running"
            self.emit("step", id=sid, status="running", label=self.labels[sid], evidence="")
        return got

    def finish(self, stopped: bool = False) -> None:
        """At the end of the request: settle the running step, skip what never ran."""
        if self.running is not None and self.session is not None:
            self._settle(self.session)
        if self.running is not None:
            sid, self.running = self.running, None
            self.status[sid] = "skipped" if stopped else "failed"
            self.emit("step", id=sid, status=self.status[sid], label=self.labels[sid],
                      evidence="stopped" if stopped else "did not settle")
        for sid in self.order:
            if self.status[sid] == "pending":
                self.status[sid] = "skipped"
                self.emit("step", id=sid, status="skipped", label=self.labels[sid], evidence="")
