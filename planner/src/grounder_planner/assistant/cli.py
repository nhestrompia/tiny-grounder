"""grounder-voice: a fully local voice computer agent on tiny-grounder.

    grounder-voice --target win-vm              # push-to-talk: Enter, speak, Enter
    grounder-voice --typed --target mac-vm      # type requests instead
    grounder-voice --once "what's the weather in Rome" --target win-vm
    grounder-voice recipes list|show ID|delete ID|clear

Speech in: the host microphone at 16 kHz (sounddevice), Parakeet TDT 0.6B v2 int8 on the CPU (onnx-asr). The
transcript is cleaned (fillers, "X, actually Y"), compiled into steps and executed on the target through
tiny-grounder (assistant/session.py). The result is printed, and spoken with macOS ``say`` when --say is given.
No cloud model is called at any point: E2B runs in the local llama-server (``grounder-planner serve``).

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

PLANNER_DIR = Path(__file__).resolve().parents[3]
REPO = PLANNER_DIR.parent
SAMPLE_RATE = 16000
STATE_DIR = Path(os.environ.get("GROUNDER_VOICE_HOME", Path.home() / ".grounder-voice"))


def target_command(target: str) -> tuple[str, str]:
    """(server command, planner platform) for a named target."""
    py = REPO / ".venv" / "bin" / "python"
    py_cmd = str(py) if py.exists() else "python3"
    kind = {"win-vm": "win", "mac-vm": "mac"}.get(target)
    if kind:
        inner = f"cd {shlex.quote(str(REPO))} && exec {shlex.quote(py_cmd)} -m tools.vm_mcp {kind} --label 't3/voice-v0 voice'"
        return shlex.join(["sh", "-c", inner]), ("windows" if kind == "win" else "desktop")
    raise SystemExit(f"unknown target {target!r}")


class Recorder:
    """Push-to-talk: record from the default input until stopped; 16 kHz mono float32."""

    def __init__(self) -> None:
        import numpy as np  # noqa: F401
        import sounddevice  # noqa: F401

        self.frames: list[Any] = []
        self.stream = None

    def start(self) -> None:
        import sounddevice as sd

        self.frames = []
        self.stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                                     callback=lambda data, n, t, status: self.frames.append(data.copy()))
        self.stream.start()

    def stop(self):
        import numpy as np

        assert self.stream is not None
        self.stream.stop()
        self.stream.close()
        return np.concatenate(self.frames)[:, 0] if self.frames else np.zeros(0, dtype="float32")


class Transcriber:
    def __init__(self) -> None:
        from ..speech.backends.parakeet import ParakeetSpeechInput, available

        why = available()
        if why:
            raise SystemExit(f"speech unavailable: {why}")
        self.asr = ParakeetSpeechInput()
        self.asr._load()

    def __call__(self, samples) -> str:
        return self.asr._decode(samples).strip()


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
        return ("asked" if text.endswith("?") else "blocked"), text
    if "not_found" in result:
        return "blocked", f"not found: {result['not_found']}"
    return "blocked", f"stopped ({record.get('outcome')}): {record.get('error') or 'no result'}"


async def run_request(text: str, args: argparse.Namespace) -> dict[str, Any]:
    from ..cli import run_session
    from ..config import load_config

    cfg = load_config(args.config, {"planner.voice_strict": args.no_address_bar, "planner.voice_learn": not args.no_learn})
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
    return await run_session(ns, cfg)


def speak(text: str) -> None:
    try:
        subprocess.Popen(["say", text[:200]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def handle(text: str, args: argparse.Namespace, heard_at: float, asr_ms: float, log: Path) -> None:
    request = clean(text)
    print(f"  heard: {text!r}" + (f" -> {request!r}" if request != text else ""), flush=True)
    started = time.monotonic()
    record = asyncio.run(run_request(request, args))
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
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--typed", action="store_true", help="type requests instead of speaking them")
    p.add_argument("--once", default="", help="run one typed request and exit")
    p.add_argument("--target", choices=("mac-vm", "win-vm"), default="win-vm")
    p.add_argument("--server-command", default="", help="any other tiny-grounder MCP command (instead of --target)")
    p.add_argument("--platform", default="desktop", help="with --server-command: desktop | windows | web")
    p.add_argument("--config", default=str(PLANNER_DIR / "configs" / "voice-v0.toml"))
    p.add_argument("--desktop-model", default="", help="planner config for desktop fallback (default: the --config model)")
    p.add_argument("--web-model", default="", help="web fallback model config, e.g. cua-fara4b or cua-fara9b (optional)")
    p.add_argument("--no-address-bar", action="store_true", help="strict: no typed addresses; use search and site UI")
    p.add_argument("--no-learn", action="store_true", help="do not read or write learned recipes")
    p.add_argument("--say", action="store_true", help="speak a one-line result with macOS say")
    p.add_argument("--audio", nargs="*", default=[], help="16 kHz WAV clips to use as the spoken requests (instead of the mic)")
    p.add_argument("--max-seconds", type=float, default=180.0)
    p.add_argument("--log", default=str(STATE_DIR / "sessions.jsonl"))
    args = p.parse_args(argv)
    if args.desktop_model:
        args.config = str(PLANNER_DIR / "configs" / f"{args.desktop_model}.toml") if not args.desktop_model.endswith(".toml") else args.desktop_model
    log = Path(args.log)
    log.parent.mkdir(parents=True, exist_ok=True)
    if args.once:
        handle(args.once, args, time.monotonic(), 0.0, log)
        return 0
    if args.typed:
        print("grounder-voice (typed). Empty line or Ctrl-D to quit.")
        while True:
            try:
                text = input("> ").strip()
            except EOFError:
                return 0
            if not text:
                return 0
            handle(text, args, time.monotonic(), 0.0, log)
    if args.audio:
        import numpy as np

        from ..speech.audio import read_wav

        asr = Transcriber()
        for clip in args.audio:
            samples, rate = read_wav(Path(clip))
            if rate != SAMPLE_RATE:
                raise SystemExit(f"{clip}: want {SAMPLE_RATE} Hz, got {rate}")
            audio = np.asarray(samples, dtype="float32")  # already in [-1, 1]
            print(f"[{Path(clip).name}]")
            heard_at = time.monotonic()  # the clip has ended: speech end
            text = asr(audio)
            handle(text, args, heard_at, (time.monotonic() - heard_at) * 1000, log)
        return 0
    rec, asr = Recorder(), Transcriber()
    print("grounder-voice. Enter to start talking, Enter to stop; Ctrl-C to quit.")
    while True:
        try:
            input("[Enter] to talk ")
            rec.start()
            input("listening... [Enter] when done ")
        except (EOFError, KeyboardInterrupt):
            return 0
        samples = rec.stop()
        heard_at = time.monotonic()
        text = asr(samples) if len(samples) > SAMPLE_RATE // 4 else ""
        asr_ms = (time.monotonic() - heard_at) * 1000
        if not text:
            print("  (heard nothing)")
            continue
        handle(text, args, heard_at, asr_ms, log)


if __name__ == "__main__":
    raise SystemExit(main())
