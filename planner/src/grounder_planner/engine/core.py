"""The engine: one voice session for the daemon's life, driven by protocol v1 commands, reporting events.

    setup (permissions, RAM, models) -> services (llama-server, TinyASR helper, listener, MCP target) -> idle
    listen{on} / ptt{down}: the mic (or --audio clips) goes into the listening engine (speech/listener.py)
    a directed turn -> a request on the target through tiny-grounder (assistant/cli.py Runner -> VoiceSession)
    while it runs: plan/step events from the pause point (progress.py), talk to interrupt (assistant/interrupts.py)

The factory methods (``setup``, ``make_asr``, ``make_listener``, ``make_runner``) are the seams the tests replace.
"""
from __future__ import annotations

import argparse
import asyncio
import contextvars
import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import ENGINE_VERSION, PROTOCOL, paths

PHASES = ("starting", "idle", "listening", "hearing", "thinking", "acting", "asking", "speaking", "error")
TARGETS = ("local", "mac-vm", "win-vm")
SETTING_KEYS = ("target", "mic_device", "voice_replies", "learn")


@dataclass
class Settings:
    target: str = "local"
    mic_device: Any = None  # a device name or index; None: the OS default input
    voice_replies: bool = False
    learn: bool = True  # learned recipes (assistant/memory.py) in the per-user state dir

    @classmethod
    def load(cls, file: Path) -> "Settings":
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        s = cls()
        for k in SETTING_KEYS:
            if k in data:
                setattr(s, k, data[k])
        return s

    def save(self, file: Path) -> None:
        try:
            paths.write_private_json(file, asdict(self))
        except OSError:
            pass


@dataclass
class EngineOptions:
    target: str = ""  # overrides the saved setting for this run
    audio: list[str] = field(default_factory=list)  # WAV clips instead of the microphone
    reuse_llama: str = ""  # a running llama-server to reuse when it serves the same GGUF (never stopped)
    llama_server: str = ""
    tinyasr_helper: str = ""
    model: str = ""  # a catalog key (e4b, e2b, or one from engine.toml): skip the RAM choice
    config: str = ""  # a planner config in place of the chosen one
    engine_config: str = ""  # engine.toml in place of the per-user one (engine_config.py)
    llm_url: str = ""  # a llama-server elsewhere: nothing started here, no GGUF download
    download: bool = True
    check_permissions: bool = True
    max_seconds: float = 180.0
    no_model_turns: bool = False
    health_every_s: float = 15.0
    allow_local: bool = True


class EngineError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def ask_options(question: str) -> list[str]:
    """The answers an ask offers: the quoted labels of "Which one do you mean: 'a' or 'b'?", yes/no for a
    "Did you mean ...?" / "Should I ...?" question, else none (free text)."""
    m = re.search(r"which one do you mean:?\s*(.+)\?\s*$", question, re.I)
    if m:
        opts = re.findall(r"'([^']+)'|\"([^\"]+)\"", m.group(1))
        got = [a or b for a, b in opts]
        if got:
            return got
    if re.search(r"\b(did you mean|do you mean|should i|shall i|do you want|is that|are you sure)\b", question, re.I):
        return ["Yes", "No"]
    return []


def answer_text(question: str, option: str | None, text: str | None) -> str:
    if text:
        return text.strip()
    opt = (option or "").strip()
    if opt.lower() in ("yes", "no"):
        return opt.lower()
    return f"I meant {opt}" if opt else ""


def undo_request(steps: list[dict[str, Any]]) -> str:
    """The request that undoes the last one, when it was only toggles ("turn off dark mode" after "turn on"); else ""."""
    if not steps or any(s.get("type") != "toggle" for s in steps):
        return ""
    parts = []
    for s in steps:
        args = s.get("args") or {}
        if not isinstance(args.get("on"), bool) or not args.get("setting"):
            return ""
        parts.append(f"turn {'off' if args['on'] else 'on'} {args['setting']}")
    return " and ".join(parts)


class Engine:
    def __init__(self, options: EngineOptions | None = None) -> None:
        self.opts = options or EngineOptions()
        self.settings_file = paths.state_dir() / "preferences.json"
        self.settings = Settings.load(self.settings_file)
        if self.opts.target:
            self.settings.target = self.opts.target
        self.sinks: list[Callable[[dict[str, Any]], None]] = []
        self.loop: asyncio.AbstractEventLoop | None = None
        self.phase, self.detail = "starting", ""
        self.setup_status: dict[str, dict[str, Any]] = {}
        self.listen_on = False
        self.ptt_down = False
        self.ptt_until = 0.0  # push-to-talk turns committed before this (clock) are directed
        self.task: asyncio.Task | None = None
        self.open_ask: dict[str, Any] | None = None
        self.last_steps: list[dict[str, Any]] = []
        self.rid = 0
        self.ask_n = 0
        self.seq = 0
        self.listener: Any = None
        self.gate: Any = None
        self.classifier: Any = None
        self.choices: Any = None
        self.source: Any = None
        self.feed: Any = None
        self.runner: Any = None
        self.llama: Any = None
        self.models: Any = None
        self.choice: Any = None
        self.config_path = ""
        self.base_url = ""
        self.engine_cfg: Any = None
        self.llm_url = ""
        self.overrides: dict[str, Any] = {}  # planner-config overrides: the model entry and [llama]
        self.speaking: subprocess.Popen | None = None
        self.ready = asyncio.Event()
        self.closed = asyncio.Event()
        self._bg: set[asyncio.Task] = set()
        self._clips: list[Any] = []
        self.connecting: asyncio.Task | None = None  # the target's first connection (a request waits for it)

    # ------------------------------------------------------------------ events
    def add_sink(self, fn: Callable[[dict[str, Any]], None]) -> None:
        self.sinks.append(fn)

    def remove_sink(self, fn: Callable[[dict[str, Any]], None]) -> None:
        if fn in self.sinks:
            self.sinks.remove(fn)

    def emit(self, kind: str, **fields: Any) -> None:
        """Thread-safe: events from the audio and listener threads are moved onto the loop."""
        loop = self.loop
        if loop is not None and loop.is_running():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is not loop:
                loop.call_soon_threadsafe(self._emit, kind, fields)
                return
        self._emit(kind, fields)

    def _emit(self, kind: str, fields: dict[str, Any]) -> None:
        self.seq += 1
        msg = {"type": kind, **fields}
        if kind == "setup":
            self.setup_status[str(fields.get("item"))] = msg
        for sink in list(self.sinks):
            try:
                sink(msg)
            except Exception:
                pass

    def set_state(self, phase: str, detail: str = "") -> None:
        assert phase in PHASES, phase
        if (phase, detail) == (self.phase, self.detail):
            return
        self.phase, self.detail = phase, detail
        self.emit("state", phase=phase, detail=detail)

    def setup_emit(self, item: str, status: str, progress: float | None = None, **detail: Any) -> None:
        self.emit("setup", item=item, status=status, progress=progress, **detail)

    def hello(self) -> list[dict[str, Any]]:
        """What a new connection gets first: hello, the current state, the setup items, an open question."""
        out = [{"type": "hello", "protocol": PROTOCOL, "engine_version": ENGINE_VERSION,
                "settings": self.settings_values(), "model": self.choice.key if self.choice else None}]
        out.append({"type": "state", "phase": self.phase, "detail": self.detail})
        out += list(self.setup_status.values())
        if self.open_ask:
            out.append({"type": "ask", **self.open_ask})
        return out

    def base_phase(self) -> str:
        if self.open_ask:
            return "asking"
        return "listening" if (self.listen_on or self.ptt_down) else "idle"

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    # ------------------------------------------------------------------ factories (replaced in tests)
    def platform_key(self) -> str:
        t = self.settings.target
        if t == "win-vm":
            return "windows"
        if t == "mac-vm":
            return "macos"
        return "windows" if sys.platform == "win32" else "macos"

    def setup(self) -> None:
        """Blocking (runs in a thread): the engine config, permissions, RAM and the model choice, model files."""
        from ..config import load_config
        from . import setup as su
        from .engine_config import load_engine_config

        ec = self.engine_cfg = load_engine_config(self.opts.engine_config or None)
        if self.opts.check_permissions:
            su.check_permissions(self.setup_emit)
        self.llm_url = (self.opts.llm_url or ec.llm_url).rstrip("/")
        self.choice = su.choose_model(self.setup_emit, force=self.opts.model, engine_cfg=ec, remote=self.llm_url)
        named = ec.config and Path(ec.config)
        if named and not named.is_absolute() and not named.exists():
            named = paths.configs_dir() / named  # a bare name: a shipped config
        self.config_path = self.opts.config or (str(named) if named else "") or str(self.choice.config)
        base = load_config(self.config_path, self.choice.overrides)
        self.overrides = {**self.choice.overrides, **ec.llama.overrides(base.runtime.extra_args)}
        self.setup_emit("config", "ok", 1.0, model=self.choice.key, sources=ec.sources,
                        llm=self.llm_url or "local", planner_config=Path(self.config_path).name)
        self.models = su.ensure_models(self.choice, self.setup_emit, download=self.opts.download,
                                       llm=not self.llm_url)

    def config_overrides(self) -> dict[str, Any]:
        return {**self.overrides, **({"runtime.base_url": self.base_url} if self.base_url else {})}

    def load_cfg(self) -> Any:
        from ..config import load_config

        return load_config(self.config_path, self.overrides)

    async def start_llm(self) -> str:
        from .services import LlamaService

        ec = self.engine_cfg
        self.llama = LlamaService(self.load_cfg(), self.models.llm, self.setup_emit,
                                  binary=self.opts.llama_server or (ec.llama.binary if ec else ""),
                                  reuse_url=self.opts.reuse_llama or (ec.reuse_llama if ec else ""),
                                  remote_url=self.llm_url)
        return await self.llama.start()

    def make_asr(self) -> Any:
        from ..speech.asr import listener_asr

        os.environ["TINYASR_HOME"] = str(self.models.tinyasr_dir)
        helper = paths.find_binary("tinyasr-helper", self.opts.tinyasr_helper,
                                   dev=[paths.PLANNER_DIR / "speech" / "tinyasr_helper" / "target" / "release"])
        if helper:
            os.environ["TINYASR_HELPER"] = helper
        return listener_asr(self.load_cfg().speech)

    def classifier_provider(self) -> Any:
        if self.opts.no_model_turns or not self.base_url:
            return None
        from ..providers.llamacpp import LlamaCppProvider

        return LlamaCppProvider(self.base_url, 0.0, 1.0, 0, 0, 64)

    def make_listener(self, asr: Any) -> Any:
        from ..speech.listener import ListenConfig, Listener
        from ..speech.turn_models import SileroVAD, SmartTurn
        from ..assistant.turns import complete_request

        vad = SileroVAD(self.models.silero) if self.models else None
        turn = SmartTurn(self.models.smart_turn) if self.models else None
        return Listener(asr, vad=vad, turn=turn, classify=self._classify, config=ListenConfig(partials=True),
                        text_complete=lambda t, acting: complete_request(t, acting, self.platform_key()))

    def make_runner(self) -> Any:
        from .target import EngineRunner

        return EngineRunner(self.runner_args())

    def runner_args(self) -> argparse.Namespace:
        from .services import local_platform, local_server_command

        t = self.settings.target
        overrides = self.config_overrides()
        ns = argparse.Namespace(config=self.config_path, no_address_bar=False, no_learn=not self.settings.learn,
                                max_seconds=self.opts.max_seconds, fresh_session=False, target=t,
                                server_command="", platform="desktop", server_argv=None, config_overrides=overrides)
        if t == "local":
            if not self.opts.allow_local:
                raise EngineError("target_refused", "the local target is disabled on this machine (--no-local)")
            argv = local_server_command()
            ns.server_argv, ns.server_command, ns.platform = argv, shlex.join(argv), local_platform()
            os.environ["GROUNDER_VOICE_SHELL"] = "local"
        else:
            from ..assistant.cli import vm_shell_command

            os.environ["GROUNDER_VOICE_SHELL"] = vm_shell_command("win" if t == "win-vm" else "mac")
        return ns

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        os.environ.setdefault("GROUNDER_VOICE_HOME", str(paths.state_dir() / "session"))
        from ..assistant import cli as voice_cli

        voice_cli.STATE_DIR = Path(os.environ["GROUNDER_VOICE_HOME"])  # traces, recipes: per-user, never the repo
        self.set_state("starting", "setup")
        try:
            await asyncio.to_thread(self.setup)
            self.set_state("starting", "model")
            self.base_url = await self.start_llm()
            self.set_state("starting", "speech")
            await self.start_listener()
            self.set_state("starting", "target")
            self.runner = self.make_runner()
            self.connecting = self._spawn(self.connect_target())
        except (Exception, SystemExit) as exc:  # speech backends exit when a helper is missing
            self.set_state("error", f"{type(exc).__name__}: {exc}"[:300])
            self.emit("error", code="startup_failed", message=f"{type(exc).__name__}: {exc}"[:500])
            self.ready.set()
            return
        self._spawn(self.health_loop())
        self.ready.set()
        self.set_state(self.base_phase())

    async def start_listener(self) -> None:
        from ..assistant.choices import ChoiceLog
        from ..assistant.interrupts import InterruptGate
        from ..assistant.listen import vocabulary
        from ..assistant.turns import TurnClassifier
        from .audio import GatedSource, LevelMeter

        self.choices = ChoiceLog()
        self.classifier = TurnClassifier(self.classifier_provider(), self.platform_key(), choices=self.choices)
        asr = await asyncio.to_thread(self.make_asr)
        self.listener = self.make_listener(asr)
        self.setup_emit("speech", "loading", None)
        await asyncio.to_thread(self.listener.load)
        if hasattr(self.listener.asr, "set_context"):
            self.listener.asr.set_context(vocabulary(self.platform_key()))
        self.setup_emit("speech", "ok", 1.0)
        meter = LevelMeter(lambda rms: self.emit("level", rms=rms) if (self.listen_on or self.ptt_down) else None)
        self.source = GatedSource(level=meter)
        events = self.listener.subscribe()
        self.gate = InterruptGate(self.listener, self.platform_key(), choices=self.choices)
        await self.listener.start(self.source)
        self._spawn(self.listener_loop(events))
        if self.opts.audio:
            import numpy as np

            from ..speech.audio import read_wav
            from .audio import ClipFeed

            self._clips = [np.asarray(read_wav(Path(c))[0], dtype=np.float32) for c in self.opts.audio]
            self.feed = ClipFeed()

    async def connect_target(self) -> None:
        self.setup_emit("target", "connecting", None, target=self.settings.target)
        try:
            ms = await self.runner.connect()
        except Exception as exc:
            self.setup_emit("target", "failed", None, target=self.settings.target,
                            detail=f"{type(exc).__name__}: {exc}"[:300])
            await self._close_runner()
            return
        self.setup_emit("target", "ok", 1.0, target=self.settings.target, ms=ms)

    async def _close_runner(self) -> None:
        r = self.runner
        if r is None:
            return
        try:
            await r.close()
        except Exception:
            pass

    async def health_loop(self) -> None:
        while not self.closed.is_set():
            try:
                await asyncio.wait_for(self.closed.wait(), self.opts.health_every_s)
                return
            except asyncio.TimeoutError:
                pass
            try:
                await self.check_health()
            except Exception as exc:
                self.emit("error", code="health", message=f"{type(exc).__name__}: {exc}"[:300])

    async def check_health(self) -> None:
        if self.llama is not None and not await self.llama.check():
            self.emit("error", code="llm_down", message="the model server is not answering")
        elif self.llama is not None and self.llama.base_url != self.base_url:
            self.base_url = self.llama.base_url  # restarted on another port
            self.emit("setup", item="llm", status="restarted", progress=1.0)
            if self.runner is not None:
                self.runner.args.config_overrides = self.config_overrides()
            if self.classifier is not None:
                self.classifier.provider = self.classifier_provider()
        speech = getattr(getattr(self.listener, "asr", None), "speech", None)
        helper = getattr(speech, "helper", None)
        proc = getattr(helper, "proc", None)
        if proc is not None and proc.poll() is not None and not self.busy and not getattr(self.listener, "busy", False):
            speech.close()
            await asyncio.to_thread(speech.load)
            self.setup_emit("speech", "restarted", 1.0)

    def _spawn(self, coro: Any) -> asyncio.Task:
        t = asyncio.ensure_future(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)
        return t

    async def shutdown(self) -> None:
        if self.closed.is_set():
            return
        self.closed.set()
        if self.busy:
            assert self.task is not None
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):
                pass
        self._stop_speaking()
        if self.source is not None:
            self.source.close(0)
        if self.listener is not None:
            try:
                await self.listener.stop()
            except Exception:
                pass
            close = getattr(getattr(self.listener, "asr", None), "speech", None)
            if close is not None and hasattr(close, "close"):
                close.close()
        await self._close_runner()
        if self.llama is not None:
            await self.llama.stop()
        for t in list(self._bg):
            t.cancel()

    # ------------------------------------------------------------------ the listener
    def _classify(self, text: str, acting: bool, ask_open: bool, request: str) -> Any:
        """The turn classifier, with push-to-talk turns always directed (the key was pressed for the agent)."""
        from ..assistant.cleanup import clean
        from ..assistant.turns import Verdict

        v = self.classifier.classify(text, acting, ask_open, request) if self.classifier else None
        directed = self.ptt_down or time.monotonic() < self.ptt_until
        if directed and not acting and (v is None or v.kind not in ("request", "answer")) and text.strip():
            kind = "answer" if ask_open else "request"
            return Verdict(kind, clean(text) or text.strip(), "ptt", "push to talk")
        if v is None:
            return Verdict("request", text, "none", "no classifier")
        return v

    async def listener_loop(self, events: asyncio.Queue) -> None:
        while True:
            ev = await events.get()
            if ev is None or ev.kind == "stopped":
                return
            try:
                await self.on_listen_event(ev)
            except Exception as exc:
                self.emit("error", code="listener", message=f"{type(exc).__name__}: {exc}"[:300])

    async def on_listen_event(self, ev: Any) -> None:
        live = self.listen_on or self.ptt_down or time.monotonic() < self.ptt_until
        if ev.kind == "speech_started":
            if live and not self.busy:
                self.set_state("hearing")
        elif ev.kind == "partial":
            if live:
                self.emit("partial", text=ev.text)
        elif ev.kind == "turn_committed":
            if live and ev.text.strip():
                self.emit("turn", text=ev.text.strip())
        elif ev.kind in ("request", "answer"):
            if not live or self.busy:
                return  # while a request runs the interrupt gate takes directed turns
            self.ptt_until = 0.0
            choice = str(ev.data.get("reason", "")).startswith("choice:")
            text = ev.text if ev.kind == "request" or choice else ev.data.get("heard", ev.text)
            if ev.kind == "answer" and self.open_ask is not None:
                self.open_ask = None
            await self.start_request(text, "voice", heard=ev.data.get("heard", ""))
        elif ev.kind == "ignored":
            v = ev.data.get("verdict")
            if str(ev.data.get("reason", "")).startswith("choice: ambiguous") and v is not None and v.choice is not None:
                ch = v.choice
                opts = [o for o in ch.options if o != ch.chosen][:3] or ch.options[:3]
                self._ask(f"Which one do you mean: {' or '.join(repr(o) for o in opts)}?", list(opts))
                return
            if not self.busy and self.phase == "hearing":
                self.set_state(self.base_phase())

    # ------------------------------------------------------------------ requests
    async def start_request(self, text: str, source: str, heard: str = "") -> None:
        if self.busy:
            raise EngineError("busy", "a request is running (stop{} cancels it)")
        if not self.ready.is_set() or self.runner is None:
            raise EngineError("not_ready", "the engine is still starting")
        text = (text or "").strip()
        if not text:
            raise EngineError("bad_command", "empty request")
        from ..assistant.interrupts import INTERRUPT_HOOK
        from .progress import ProgressHook

        self.rid += 1
        hook = ProgressHook(lambda kind, **f: self.emit(kind, rid=self.rid, **f),
                            self.gate if (self.listen_on and self.listener is not None) else None)
        ctx = contextvars.copy_context()
        ctx.run(INTERRUPT_HOOK.set, hook)
        self.task = asyncio.create_task(self.run_request(text, source, hook, heard), context=ctx)

    async def run_request(self, text: str, source: str, hook: Any, heard: str = "") -> None:
        from ..assistant.cli import outcome_line
        from .summary import clean, user_summary

        rid = self.rid
        self._stop_speaking()
        self.set_state("thinking", text[:120])
        lst = self.listener
        if lst is not None:
            lst.acting, lst.request = True, text
        if self.gate is not None:
            self.gate.drain()
        if self.choices is not None:
            self.choices.begin()
        started = time.perf_counter()
        status, line, record = "blocked", "", {}
        stopped = False
        emit_acting = self._acting_watch(rid)
        try:
            if self.connecting is not None and not self.connecting.done():
                self.set_state("thinking", "connecting to the computer")
                await asyncio.shield(self.connecting)
            record = await self.runner.request(text)
            status, line = outcome_line(record)
        except asyncio.CancelledError:
            stopped = True
            status, line = "stopped", "Stopped."
            try:
                await self.runner.close()  # a cancelled call can leave the MCP stream mid-message: reconnect next time
            except Exception:
                pass
        except Exception as exc:
            status, line = "error", f"{type(exc).__name__}: {exc}"[:300]
            self.emit("error", code="request_failed", message=line, rid=rid)
        finally:
            emit_acting()
            if lst is not None:
                lst.acting, lst.request = False, ""
                lst.last_request = text
                lst.engaged_until = lst.clock() + lst.cfg.follow_up_s
        if status == "blocked" and line.startswith("Stopped"):
            status, stopped = "stopped", True
        hook.finish(stopped=stopped)
        voice = record.get("voice") or {}
        steps = [r.get("step") or {} for r in voice.get("steps") or [] if r.get("ok")]
        wall = round((time.perf_counter() - started) * 1000, 1)
        if status == "asked":
            line = user_summary(status, line, record, text)
            self._ask(line, ask_options(line), rid=rid)
            if lst is not None:
                lst.ask_open = True
        else:
            if lst is not None:
                lst.ask_open = False
            result = (record.get("done_args") or {}).get("result") or {}
            msg: dict[str, Any] = {"summary": user_summary(status, line, record, text), "evidence": line,
                                   "verified": status == "done-verified", "outcome": status,
                                   "rid": rid, "ms": wall, "paths": [s.get("path") for s in voice.get("steps") or []]}
            if "answered" in result:
                msg["answer"] = clean(str(result["answered"]))
            self.emit("done", **msg)
            if status.startswith("done"):
                self.last_steps = steps
        self._log(text, heard, source, status, line, wall)
        if self.settings.voice_replies and status != "stopped":
            self._speak(line if status == "asked" else msg["summary"])
        else:
            self.set_state(self.base_phase())
        if self._clips and self.listen_on:
            self._spawn(self._next_clip(1.5))

    def _acting_watch(self, rid: int) -> Callable[[], None]:
        """state acting on the request's first step event; returns the unsubscribe."""
        def sink(msg: dict[str, Any]) -> None:
            if msg.get("type") in ("plan", "step") and msg.get("rid") == rid and self.phase == "thinking":
                self.set_state("acting", "")
        self.add_sink(sink)
        return lambda: self.remove_sink(sink)

    def _ask(self, question: str, options: list[str], rid: int | None = None) -> None:
        self.ask_n += 1
        self.open_ask = {"id": f"a{self.ask_n}", "question": question, "options": options}
        if rid is not None:
            self.open_ask["rid"] = rid
        self.emit("ask", **self.open_ask)
        self.set_state("asking", question[:120])

    def _log(self, text: str, heard: str, source: str, status: str, line: str, ms: float) -> None:
        try:
            log = paths.state_dir() / "session" / "engine.jsonl"
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"time": time.time(), "source": source, "heard": heard, "request": text,
                                     "status": status, "result": line, "ms": ms}, ensure_ascii=False) + "\n")
        except OSError:
            pass

    # ------------------------------------------------------------------ spoken replies
    def _speak(self, text: str) -> None:
        self._stop_speaking()
        text = text[:300]
        if sys.platform == "darwin":
            argv = ["say", text]
        elif sys.platform == "win32":
            ps = ("Add-Type -AssemblyName System.Speech; (New-Object System.Speech.Synthesis.SpeechSynthesizer)"
                  ".Speak([Console]::In.ReadToEnd())")
            argv = ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps]
        else:
            self.set_state(self.base_phase())
            return
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if sys.platform == "win32" and proc.stdin is not None:
                proc.stdin.write(text.encode("utf-8"))
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            self.set_state(self.base_phase())
            return
        self.speaking = proc
        self.set_state("speaking", text[:120])

        async def wait() -> None:
            await asyncio.to_thread(proc.wait)
            if self.speaking is proc:
                self.speaking = None
                if self.phase == "speaking":
                    self.set_state(self.base_phase())

        self._spawn(wait())

    def _stop_speaking(self) -> None:
        proc, self.speaking = self.speaking, None
        if proc is not None and proc.poll() is None:
            proc.terminate()

    # ------------------------------------------------------------------ commands
    async def _next_clip(self, delay: float) -> None:
        await asyncio.sleep(delay)
        if self._clips and self.listen_on and not self.busy and self.feed is not None:
            self.feed.enqueue(self._clips.pop(0))

    def _open_feed(self) -> None:
        from .audio import MicFeed

        if self.source is None or self.source.is_open:
            return
        if self.opts.audio:
            self.source.open(self.feed)
            if self._clips:
                self.feed.enqueue(self._clips.pop(0))
        else:
            self.source.open(MicFeed(self.settings.mic_device))

    async def handle(self, cmd: dict[str, Any]) -> None:
        """One app command. Problems come back as ``error`` events (never an exception to the caller)."""
        try:
            await self._handle(cmd)
        except EngineError as exc:
            self.emit("error", code=exc.code, message=str(exc), command=cmd.get("type"))
        except Exception as exc:
            self.emit("error", code="internal", message=f"{type(exc).__name__}: {exc}"[:300], command=cmd.get("type"))

    async def _handle(self, cmd: dict[str, Any]) -> None:
        kind = cmd.get("type")
        if kind == "listen":
            on = bool(cmd.get("on"))
            if on and not self.ready.is_set():
                raise EngineError("not_ready", "the engine is still starting")
            if on and self.source is None:
                raise EngineError("unavailable", "speech is not available (see setup events)")
            self.listen_on = on
            if on:
                self._open_feed()
            elif not self.ptt_down and self.source is not None:
                await asyncio.to_thread(self.source.close, 0.5)
            if not self.busy and self.phase not in ("speaking",):
                self.set_state(self.base_phase())
        elif kind == "ptt":
            down = bool(cmd.get("down"))
            if self.source is None:
                raise EngineError("unavailable", "speech is not available (see setup events)")
            if down and not self.ptt_down:
                self.ptt_down = True
                self._stop_speaking()
                self._open_feed()
                if not self.busy:
                    self.set_state("listening")
            elif not down and self.ptt_down:
                self.ptt_down = False
                self.ptt_until = time.monotonic() + 6.0  # the turn is classified after the flush
                if not self.listen_on:
                    # enough silence for the turn to end now (VAD off, Smart Turn, the 2 s extension)
                    await asyncio.to_thread(self.source.close, 2.6)
        elif kind == "text":
            await self.start_request(str(cmd.get("request") or ""), "text")
        elif kind == "answer":
            ask = self.open_ask
            if ask is None or cmd.get("id") != ask["id"]:
                raise EngineError("unknown_ask", f"no open question {cmd.get('id')!r}")
            text = answer_text(ask["question"], cmd.get("option"), cmd.get("text"))
            if not text:
                raise EngineError("bad_command", "answer needs option or text")
            self.open_ask = None
            if self.listener is not None:
                self.listener.ask_open = False
            await self.start_request(text, "answer")
        elif kind == "stop":
            self._stop_speaking()
            if self.busy:
                assert self.task is not None
                self.task.cancel()
            elif self.open_ask is not None:
                self.open_ask = None
                if self.listener is not None:
                    self.listener.ask_open = False
                self.set_state(self.base_phase())
            elif self.phase == "speaking":
                self.set_state(self.base_phase())
        elif kind == "undo":
            req = undo_request(self.last_steps)
            if not req or self.busy:
                raise EngineError("unsupported", "nothing I can undo" if not req else "a request is running")
            self.last_steps = []
            await self.start_request(req, "undo")
        elif kind == "settings":
            if "set" in cmd:
                await self.apply_settings(cmd.get("set") or {})
            self.emit("settings", values=self.settings_values(), options=self.settings_options())
        elif kind == "shutdown":
            await self.shutdown()
        else:
            raise EngineError("bad_command", f"unknown command {kind!r}")

    def settings_values(self) -> dict[str, Any]:
        return asdict(self.settings)

    def settings_options(self) -> dict[str, Any]:
        from .audio import list_input_devices

        return {"target": list(TARGETS), "mic_device": list_input_devices() if not self.opts.audio else [],
                "voice_replies": [True, False], "learn": [True, False]}

    async def apply_settings(self, new: dict[str, Any]) -> None:
        unknown = [k for k in new if k not in SETTING_KEYS]
        if unknown:
            raise EngineError("bad_setting", f"unknown setting(s): {', '.join(unknown)}")
        if "target" in new and new["target"] not in TARGETS:
            raise EngineError("bad_setting", f"target must be one of {', '.join(TARGETS)}")
        if "target" in new and new["target"] == "local" and not self.opts.allow_local:
            raise EngineError("target_refused", "the local target is disabled on this machine (--no-local)")
        for k in ("voice_replies", "learn"):
            if k in new and not isinstance(new[k], bool):
                raise EngineError("bad_setting", f"{k} must be true or false")
        if "target" in new and new["target"] != self.settings.target:
            if self.busy:
                raise EngineError("busy", "a request is running")
            await self._close_runner()
            self.settings.target = new["target"]
            if self.classifier is not None:
                self.classifier.platform = self.platform_key()
            if self.gate is not None:
                self.gate.platform = self.platform_key()
            if self.ready.is_set() and self.runner is not None:
                if self.connecting is not None and not self.connecting.done():
                    self.connecting.cancel()
                self.runner = self.make_runner()
                self.connecting = self._spawn(self.connect_target())
        if "mic_device" in new and new["mic_device"] != self.settings.mic_device:
            self.settings.mic_device = new["mic_device"]
            if self.source is not None and self.source.is_open and not self.opts.audio:
                await asyncio.to_thread(self.source.close, 0)
                self._open_feed()
        for k in ("voice_replies", "learn"):
            if k in new:
                setattr(self.settings, k, new[k])
                if k == "learn" and self.runner is not None:
                    self.runner.args.no_learn = not new[k]
        self.settings.save(self.settings_file)
