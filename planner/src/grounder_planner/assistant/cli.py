"""grounder-voice: a fully local voice computer agent on tiny-grounder.

    grounder-voice --target win-vm              # push-to-talk: Enter, speak, Enter
    grounder-voice --listen --target mac-vm     # hands-free: just talk; talk over it to interrupt (assistant/listen.py)
    grounder-voice --typed --target mac-vm      # type requests instead
    grounder-voice --once "what's the weather in Rome" --target win-vm
    grounder-voice recipes list|show ID|delete ID|clear

Speech in: the host microphone at 16 kHz (sounddevice); the recognizer is the config's ``[speech] asr`` (or --asr):
Parakeet TDT 0.6B v2 int8 (onnx-asr), or TinyASR en-ru-uk through its resident helper, biased with the on-screen names
(voice-v6-tinyasr.toml). File names are repaired against the on-screen names, the transcript is cleaned (fillers,
"X, actually Y"), compiled into steps and executed on the target through
tiny-grounder (assistant/session.py). The result is printed, and spoken with macOS ``say`` when --say is given.
No cloud model is called at any point: E4B runs in the local llama-server (``tools/voice_serve.sh``).

Targets are the benchmark VMs only during development (tools/vm_mcp.py relays to tiny-grounder in the VM, under the
VM lock); ``--server-command`` points at any other tiny-grounder MCP command.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .cleanup import clean
from .heard_check import answer_to

PLANNER_DIR = Path(__file__).resolve().parents[3]
# the checkout that holds tools/vm_mcp.py (the VM targets); a packaged engine is pointed at one with GROUNDER_VOICE_REPO
REPO = Path(os.environ.get("GROUNDER_VOICE_REPO") or PLANNER_DIR.parent)
SAMPLE_RATE = 16000
STATE_DIR = Path(os.environ.get("GROUNDER_VOICE_HOME", Path.home() / ".grounder-voice"))


def vm_shell_command(kind: str) -> str:
    """GROUNDER_VOICE_SHELL for a benchmark VM: tools/vm_shell.py with the script as its last argument."""
    py = REPO / ".venv" / "bin" / "python"
    py_cmd = str(py) if py.exists() else "python3"
    inner = f"cd {shlex.quote(str(REPO))} && exec {shlex.quote(py_cmd)} -m tools.vm_shell {kind} \"$1\""
    return shlex.join(["sh", "-c", inner, "vm_shell"])


def target_command(target: str, session: bool = False) -> tuple[str, str]:
    """(server command, planner platform) for a named target. ``session``: one relay for the whole voice session
    (multi-turn proxy, the VM lock held until exit; tools/vm_mcp.py --session)."""
    py = REPO / ".venv" / "bin" / "python"
    py_cmd = str(py) if py.exists() else "python3"
    kind = {"win-vm": "win", "mac-vm": "mac"}.get(target)
    if kind:
        inner = (f"cd {shlex.quote(str(REPO))} && exec {shlex.quote(py_cmd)} -m tools.vm_mcp {kind} --label 't3/voice-v0 voice'"
                 + (" --session" if session else "")
                 + (f" --lock-wait {float(os.environ['GROUNDER_VOICE_LOCK_WAIT']):g}"
                    if os.environ.get("GROUNDER_VOICE_LOCK_WAIT") else ""))
        # what tiny-grounder can't set or read in the VM (volume, appearance, screenshots) goes through the VM's own
        # shell, inside the session that holds the VM lock (assistant/shell.py)
        os.environ.setdefault("GROUNDER_VOICE_SHELL", vm_shell_command(kind))
        return shlex.join(["sh", "-c", inner]), ("windows" if kind == "win" else "desktop")
    raise SystemExit(f"unknown target {target!r}")


class Recorder:
    """Push-to-talk: record from the default input until stopped; 16 kHz mono float32."""

    def __init__(self) -> None:
        import numpy as np  # noqa: F401
        import sounddevice  # noqa: F401

        self.frames: list[Any] = []
        self.stream = None

    def start(self, on_audio: Any = None) -> None:
        """``on_audio(samples)``: each block as it arrives (a streaming recognizer decodes while the user speaks)."""
        import sounddevice as sd

        self.frames = []

        def block(data, n, t, status) -> None:
            self.frames.append(data.copy())
            if on_audio is not None:
                on_audio(data[:, 0].copy())

        self.stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", callback=block)
        self.stream.start()

    def stop(self):
        import numpy as np

        assert self.stream is not None
        self.stream.stop()
        self.stream.close()
        return np.concatenate(self.frames)[:, 0] if self.frames else np.zeros(0, dtype="float32")


class Transcriber:
    """The configured recognizer (``[speech] asr`` in the config, or --asr) and the repair path (assistant/heard.py)."""

    def __init__(self, args: argparse.Namespace) -> None:
        from ..config import load_config
        from .heard import make_asr

        cfg = load_config(args.config, {"speech.asr": args.asr} if getattr(args, "asr", "") else {})
        self.speech = cfg.speech
        self.asr = make_asr(cfg.speech)
        self.checked: Any = None  # the last turn's heard check (heard_check.Checked)

    @property
    def streams(self) -> bool:
        return hasattr(self.asr, "start_turn")

    def _request(self, heard: str, names: list[str]) -> str:
        """The repair path, then the heard check (heard_check.py): ``self.checked`` holds its question, if any."""
        from .heard import resolve_request
        from .heard_check import Checked, check_heard

        request = resolve_request(heard, names) if heard else ""
        self.checked = check_heard(request, names, getattr(self.asr, "last_words", None)) if request else Checked("")
        return self.checked.request

    def __call__(self, samples, names: list[str] | None = None) -> tuple[str, str]:
        """(what was heard, the request to act on): one decode of the whole span."""
        heard = str(self.asr.transcribe(samples, context=names or [])).strip()
        return heard, self._request(heard, names or [])

    # streaming recognizers (TinyASR): the turn is decoded while it is spoken; only the finish follows speech end
    def begin(self, names: list[str] | None = None) -> None:
        self.names = list(names or [])
        self.asr.start_turn(self.names)

    def feed(self, samples) -> None:
        self.asr.feed(samples)

    def end(self) -> tuple[str, str]:
        heard = self.asr.finish_turn().text.strip()
        return heard, self._request(heard, self.names)

    def close(self) -> None:
        close = getattr(self.asr, "close", None)
        if close:
            close()


def outcome_line(record: dict[str, Any]) -> tuple[str, str]:
    """(status, one-line result) from a planner record: done-verified / done-unverified / blocked / asked."""
    result = (record.get("done_args") or {}).get("result") or {}
    voice = record.get("voice") or {}
    steps = voice.get("steps") or []
    if "answered" in result:
        return "done-verified", f"{result['answered']}"
    if result.get("completed"):
        verified = all(s.get("verified") for s in steps if s.get("path") != "planner") or record.get("skills_verified", 0) > 0
        evidence = next((s.get("evidence") for s in reversed(steps) if s.get("evidence")), "")
        return ("done-verified" if verified else "done-unverified"), (evidence or "done")
    if "blocked" in result:
        text = str(result["blocked"])
        if text.startswith("Unverified: "):
            return "done-unverified", text[len("Unverified: "):]
        return ("asked" if text.endswith("?") else "blocked"), text
    if "not_found" in result:
        return "blocked", f"not found: {result['not_found']}"
    return "blocked", f"stopped ({record.get('outcome')}): {record.get('error') or 'no result'}"


class TrackedClient:
    """The voice session's MCP client: it notes a dropped connection (a transport error) and whether the current
    request acted, so a drop before any action can be retried once on a new connection."""

    def __init__(self, command: list[str], call_timeout: float = 120.0) -> None:
        from ..client import GrounderClient

        self.inner = GrounderClient(command, call_timeout=call_timeout)
        self.dropped = False
        self.acted = False
        self.labels: dict[str, str] = {}  # ref -> label from every receipt: the on-screen names for speech

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    async def start(self) -> None:
        await self.inner.start()

    async def close(self) -> None:
        await self.inner.close()

    async def call(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        from ..client import GrounderError

        try:
            receipt = await self.inner.call(name, arguments)
        except GrounderError as exc:
            if exc.code in ("transport", "not_connected"):
                self.dropped = True
            raise
        if name in ("act", "open", "run") and getattr(receipt, "ok", False):
            self.acted = True
        try:
            from ..conversation import index_labels

            index_labels(receipt, self.labels)
        except Exception:  # names are a help for speech, never a reason to fail a call
            pass
        return receipt


class Runner:
    """One MCP session to the target for the whole grounder-voice run (the relay and the VM lock are taken once;
    ``--fresh-session``: one per request, as before). A dropped connection reconnects once; a request that had not
    acted yet runs again on the new connection, one that had is reported as interrupted."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.client: TrackedClient | None = None
        self.reconnects = 0

    def command(self) -> tuple[str, str]:
        if self.args.server_command:
            return self.args.server_command, self.args.platform
        return target_command(self.args.target, session=not self.args.fresh_session)

    async def connect(self) -> float:
        command, _ = self.command()
        started = time.monotonic()
        self.client = TrackedClient(shlex.split(command))
        await self.client.start()
        return round((time.monotonic() - started) * 1000, 1)

    async def close(self) -> None:
        if self.client is not None:
            client, self.client = self.client, None
            await client.close()

    async def request(self, text: str) -> dict[str, Any]:
        if self.args.fresh_session:
            return await run_request(text, self.args)
        ready = 0.0
        if self.client is None:
            ready = await self.connect()
        record: dict[str, Any] = {}
        for attempt in range(2):
            assert self.client is not None
            self.client.dropped = self.client.acted = False
            try:
                record = await run_request(text, self.args, self.client)
            except Exception as exc:  # a transport failure outside a tool call (the relay exited)
                record = {"outcome": "error", "error": f"{type(exc).__name__}: {exc}"}
                self.client.dropped = True
            if not self.client.dropped:
                break
            acted = self.client.acted
            await self.close()
            self.reconnects += 1
            ready += await self.connect()
            if acted or attempt:
                record["done_args"] = {"result": {"blocked": "The connection to the computer dropped in the middle; "
                                                             "I reconnected. Say it again if it didn't happen."}}
                break
        record["mcp_ready_ms"] = ready
        return record


async def run_request(text: str, args: argparse.Namespace, client: Any = None) -> dict[str, Any]:
    from ..cli import run_session
    from ..config import load_config

    overrides = {"planner.voice_strict": args.no_address_bar, "planner.voice_learn": not args.no_learn,
                 **(getattr(args, "config_overrides", None) or {})}  # the engine daemon: its own llama-server URL
    cfg = load_config(args.config, overrides)
    if args.server_command:
        command, platform = args.server_command, args.platform
    else:
        command, platform = target_command(args.target)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%S")
    ns = SimpleNamespace(goal=f"Goal: {text}", platform=platform, server_command=command, start_url="", allow_actions=False, server_arg=[],
                         max_turns=0, max_wall_seconds=args.max_seconds, thinking=False, base_url="",
                         trace=str(STATE_DIR / "traces" / f"{stamp}.jsonl"), arm="voice", correction=[],
                         call_timeout=120.0, no_address_bar=args.no_address_bar)
    Path(ns.trace).parent.mkdir(parents=True, exist_ok=True)
    return await run_session(ns, cfg, client)


def speak(text: str) -> None:
    try:
        subprocess.Popen(["say", text[:200]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


async def handle(text: str, runner: Runner, heard_at: float, asr_ms: float, log: Path, request: str = "") -> None:
    args = runner.args
    request = request or clean(text)
    print(f"  heard: {text!r}" + (f" -> {request!r}" if request != text else ""), flush=True)
    started = time.monotonic()
    record = await runner.request(request)
    ended = time.monotonic()
    status, line = outcome_line(record)
    ready = float(record.get("mcp_ready_ms") or 0.0)
    first = record.get("first_dispatch_ms")
    timing = {
        "speech_end_to_transcript_ms": round(asr_ms, 1),
        "speech_end_to_first_action_ms": round((started - heard_at) * 1000 + ready + float(first or 0), 1) if first is not None else None,
        "speech_end_to_done_ms": round((ended - heard_at) * 1000, 1),
        "mcp_ready_ms": ready,
    }
    voice = record.get("voice") or {}
    paths = [s.get("path") for s in voice.get("steps") or []]
    print(f"  {status}: {line}", flush=True)
    print(f"  paths {paths}  model calls {voice.get('model_calls', 0)}  "
          f"first action {timing['speech_end_to_first_action_ms']} ms  done {timing['speech_end_to_done_ms']} ms", flush=True)
    if args.say:
        speak(f"{'Done' if status.startswith('done') else status.capitalize()}. {line}")
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"time": time.time(), "heard": text, "request": request, "status": status, "result": line,
                             "paths": paths, "model_calls": voice.get("model_calls", 0), **timing}, ensure_ascii=False) + "\n")


def cmd_recipes(argv: list[str]) -> int:
    from .memory import RecipeStore

    store = RecipeStore(STATE_DIR / "recipes.jsonl")
    if not argv or argv[0] == "list":
        for r in store.all():
            print(f"{r['id']}  {r['kind']:7}  conf={r.get('confidence', 0):.2f}  {r['key']}")
        return 0
    if argv[0] == "show" and len(argv) > 1:
        print(json.dumps(store.get(argv[1]), indent=2, ensure_ascii=False))
        return 0
    if argv[0] == "delete" and len(argv) > 1:
        return 0 if store.delete(argv[1]) else 1
    if argv[0] == "clear":
        store.clear()
        return 0
    print("usage: grounder-voice recipes list|show ID|delete ID|clear", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "recipes":
        return cmd_recipes(argv[1:])
    if argv and argv[0] == "serve":
        from ..engine.server import main as serve_main

        return serve_main(argv[1:])
    if argv and argv[0] == "echo-test":  # spoken replies on this machine's speakers: self-triggers and talk-over
        from ..speech.echotest import main as echo_test

        return echo_test(argv[1:])
    args = build_parser().parse_args(argv)
    return run(args)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--typed", action="store_true", help="type requests instead of speaking them")
    p.add_argument("--once", default="", help="run one typed request and exit")
    p.add_argument("--target", choices=("mac-vm", "win-vm"), default="win-vm")
    p.add_argument("--server-command", default="", help="any other tiny-grounder MCP command (instead of --target)")
    p.add_argument("--platform", default="desktop", help="with --server-command: desktop | windows | web")
    p.add_argument("--config", default=str(PLANNER_DIR / "configs" / "voice-v5.toml"))
    p.add_argument("--desktop-model", default="", help="planner config for desktop fallback (default: the --config model)")
    p.add_argument("--web-model", default="", help="web fallback model config, e.g. cua-fara4b or cua-fara9b (optional)")
    p.add_argument("--no-address-bar", action="store_true", help="strict: no typed addresses; use search and site UI")
    p.add_argument("--no-learn", action="store_true", help="do not read or write learned recipes")
    p.add_argument("--say", action="store_true", help="speak a one-line result with macOS say")
    p.add_argument("--audio", nargs="*", default=[], help="16 kHz WAV clips to use as the spoken requests (instead of the mic)")
    p.add_argument("--asr", choices=("", "parakeet", "tinyasr"), default="",
                   help="speech recognizer (default: the config's [speech] asr; tinyasr when unset)")
    p.add_argument("--max-seconds", type=float, default=180.0)
    p.add_argument("--log", default=str(STATE_DIR / "sessions.jsonl"))
    p.add_argument("--fresh-session", action="store_true",
                   help="a new MCP session (relay, VM lock) per request instead of one for the whole run")
    p.add_argument("--listen", action="store_true",
                   help="hands-free: one listening session, no key per turn; talk over the agent to interrupt it")
    p.add_argument("--interrupt-delay", type=float, default=1.5,
                   help="--listen --audio: seconds after a request starts before the next clip plays (an interrupt)")
    p.add_argument("--no-earcons", action="store_true", help="--listen: no heard-you / got-it tones")
    p.add_argument("--aec", default="auto", choices=["auto", "os", "webrtc", "none"],
                   help="--listen --say: echo cancelling for spoken replies you can talk over (auto: the OS's "
                        "when its helper is built, planner/speech/vpio_helper or wasapi_helper, else WebRTC AEC3 "
                        "with the double-talk gate; none: use headphones)")
    p.add_argument("--no-model-turns", action="store_true", help="--listen: rules only for turn kinds (no E4B call)")
    return p


def run(args: argparse.Namespace) -> int:
    if args.desktop_model:
        args.config = str(PLANNER_DIR / "configs" / f"{args.desktop_model}.toml") if not args.desktop_model.endswith(".toml") else args.desktop_model
    log = Path(args.log)
    log.parent.mkdir(parents=True, exist_ok=True)
    try:
        if args.listen and not (args.typed or args.once):
            from .listen import listen_session

            return asyncio.run(listen_session(args, log))
        return asyncio.run(session(args, log))
    except KeyboardInterrupt:
        return 0


def inputs(args: argparse.Namespace, names: Any = None):
    """The requests of the run, one at a time: (heard, speech end, ASR ms, request); blocking (keyboard, microphone).
    ``names(wait=False)``: the on-screen names for the next spoken turn (recognizer context and resolver candidates);
    WAV clips pass wait=True, a live turn never waits."""
    names = names or (lambda wait=False: [])
    if args.once:
        yield args.once, time.monotonic(), 0.0, "", None
        return
    if args.typed:
        print("grounder-voice (typed). Empty line or Ctrl-D to quit.")
        while True:
            try:
                text = input("> ").strip()
            except EOFError:
                return
            if not text:
                return
            yield text, time.monotonic(), 0.0, "", None
    if args.audio:
        import numpy as np

        from ..speech.audio import read_wav

        asr = Transcriber(args)
        try:
            for clip in args.audio:
                samples, rate = read_wav(Path(clip))
                if rate != SAMPLE_RATE:
                    raise SystemExit(f"{clip}: want {SAMPLE_RATE} Hz, got {rate}")
                audio = np.asarray(samples, dtype="float32")  # already in [-1, 1]
                print(f"[{Path(clip).name}]")
                screen = names(wait=True)  # a clip loses nothing while the first app list comes in
                if asr.streams:
                    # fed as a mic would (the decoder keeps up live; here it is drained before speech end)
                    asr.begin(screen)
                    for i in range(0, len(audio), 1600):
                        asr.feed(audio[i:i + 1600])
                    asr.asr.drain()
                    heard_at = time.monotonic()  # the clip has ended: speech end
                    text, request = asr.end()
                else:
                    heard_at = time.monotonic()  # the clip has ended: speech end
                    text, request = asr(audio, screen)
                yield text, heard_at, (time.monotonic() - heard_at) * 1000, request, asr.checked
        finally:
            asr.close()
        return
    rec, asr = Recorder(), Transcriber(args)
    print("grounder-voice. Enter to start talking, Enter to stop; Ctrl-C to quit.")
    try:
        while True:
            try:
                input("[Enter] to talk ")
                screen = names()  # never waits on the target shell: the last list, refreshed in the background
                if asr.streams:
                    asr.begin(screen)
                rec.start(asr.feed if asr.streams else None)
                input("listening... [Enter] when done ")
            except (EOFError, KeyboardInterrupt):
                return
            samples = rec.stop()
            heard_at = time.monotonic()
            if asr.streams:
                text, request = asr.end()
                if len(samples) <= SAMPLE_RATE // 4:
                    text, request = "", ""
            else:
                text, request = asr(samples, screen) if len(samples) > SAMPLE_RATE // 4 else ("", "")
            asr_ms = (time.monotonic() - heard_at) * 1000
            if not text:
                print("  (heard nothing)")
                continue
            yield text, heard_at, asr_ms, request, asr.checked
    finally:
        asr.close()


def screen_names(runner: Runner) -> Any:
    """``names()`` for ``inputs``: the session's file names from receipts, plus the target's running apps (asked once
    per turn through the target shell when there is one; assistant/heard.py)."""
    from .heard import ScreenNames
    from .shell import MAC, WIN, shell_from_env

    platform = runner.args.platform if runner.args.server_command else ("windows" if runner.args.target == "win-vm" else "desktop")
    if not runner.args.server_command:
        target_command(runner.args.target)  # sets GROUNDER_VOICE_SHELL for a VM target
    shell = shell_from_env(WIN if platform == "windows" else MAC)
    screen = ScreenNames(shell)

    import threading

    busy = threading.Lock()

    def refresh() -> None:
        if not busy.acquire(blocking=False):
            return  # one refresh at a time; the running one serves this turn too
        try:
            asyncio.run(screen.refresh())
        except RuntimeError:
            pass
        finally:
            busy.release()

    def preload() -> None:
        """Ask for the app list in the background as soon as the session is up (before the first turn)."""
        if shell is not None and runner.client is not None:
            threading.Thread(target=refresh, name="screen-names", daemon=True).start()

    def names(wait: bool = False) -> list[str]:
        # the target shell runs only inside the connected session (it holds the VM lock: tools/vm_shell.py), and a
        # call can take up to 20 s. A live turn never waits on it (the mic would lose the start of the request): it
        # takes the last list and refreshes in the background. ``wait`` (WAV clips: nothing is lost) waits for the
        # first list.
        if shell is not None and runner.client is not None:
            if wait and not screen.apps:
                with busy:
                    pass  # a preload in flight: let it finish
                if not screen.apps:
                    refresh()
            else:
                threading.Thread(target=refresh, name="screen-names", daemon=True).start()
        client = runner.client
        return screen.names(getattr(client, "labels", {}) if client is not None else {})

    names.preload = preload  # type: ignore[attr-defined]
    return names


async def session(args: argparse.Namespace, log: Path) -> int:
    """The run: requests in order on one MCP session (closed, with its VM lock, on exit or Ctrl-C)."""
    runner = Runner(args)
    spoken = bool(args.audio or not (args.once or args.typed))
    names = screen_names(runner) if spoken else None
    source = inputs(args, names)
    done = object()
    pending = None  # a heard check's open question (heard_check.Checked)
    try:
        if spoken and not args.fresh_session:
            await runner.connect()  # the session (and its VM lock) first: the first turn's names come from it
            if names is not None:
                names.preload()  # the app list comes in while the user starts talking
        while True:
            got = await asyncio.to_thread(next, source, done)
            if got is done:
                return 0
            text, heard_at, asr_ms, request, checked = got
            if pending is not None:
                # the reply to the last turn's question: a yes runs what it offered, a no drops it, else a new request
                what, reply = answer_to(pending, request or clean(text))
                pending = None
                if what == "drop":
                    print("  (dropped)", flush=True)
                    continue
                if what == "run":
                    request, checked = reply, None
            if checked is not None and checked.ask:
                pending = checked
                print(f"  heard: {text!r} -> asks: {checked.ask}", flush=True)
                if args.say:
                    speak(checked.ask)
                with log.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"time": time.time(), "heard": text, "request": checked.request, "status": "asked",
                                         "result": checked.ask, "unsure": checked.unsure}, ensure_ascii=False) + "\n")
                continue
            await handle(text, runner, heard_at, asr_ms, log, request)
    finally:
        await runner.close()


if __name__ == "__main__":
    raise SystemExit(main())
