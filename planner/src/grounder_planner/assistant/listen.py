"""``grounder-voice --listen``: one hands-free session. No key per turn; talk over the agent to interrupt it.

The listening engine (speech/listener.py) runs for the whole session. Idle, a directed turn (a request, an answer to
the open question) starts work; anything else is shown as ignored. While a request runs, the listener keeps going:
speech pauses the executor after its current step, and the turn's kind (stop / correction / hold / addition / not for
me) decides what happens (assistant/interrupts.py). Esc twice within a second cancels the running request at once;
Ctrl-C cancels it and ends the session.

``--audio a.wav b.wav ...`` with ``--listen`` streams the clips instead of the microphone, in real time, over
silence: the first clip at once, each later one ``--interrupt-delay`` seconds after the previous request started
(so it lands while the agent acts), or as a new request when the agent is idle. The session ends when every clip has
played and the last request is done.

``--say`` with the microphone plays spoken replies ourselves (speech/tts.py, speech/duplex.py): the reply ducks when
you start talking, pauses if you keep talking, goes on after "uh-huh" / "ok" / talk not for it, and stops on "stop", a
request or a correction. ``--aec`` picks the echo canceller (auto: WebRTC AEC3; os: macOS voice processing through
planner/speech/vpio_helper; none: use headphones). With ``--audio`` clips, ``--say`` keeps the old ``say`` call.
"""
from __future__ import annotations

import argparse
import asyncio
import contextvars
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .cli import SAMPLE_RATE, Runner, outcome_line, speak


def classifier_provider(args: argparse.Namespace) -> Any:
    """The E4B server the planner uses (the config's base_url), for the turns the rules can't place."""
    if getattr(args, "no_model_turns", False):
        return None
    from ..config import load_config
    from ..providers.llamacpp import LlamaCppProvider

    cfg = load_config(args.config)
    return LlamaCppProvider(cfg.runtime.base_url, 0.0, 1.0, 0, 0, 64)


def make_listener_asr(args: argparse.Namespace) -> Any:
    """--listen's recognizer: the config's [speech] section (--asr overrides its asr), TinyASR by default."""
    from ..config import load_config
    from ..speech.asr import listener_asr

    cfg = load_config(args.config, {"speech.asr": args.asr} if getattr(args, "asr", "") else {})
    return listener_asr(cfg.speech)


COMMON_SITES = ("YouTube", "Google", "Wikipedia", "Amazon", "GitHub", "BBC", "Reddit", "Netflix", "Spotify", "Gmail")


def vocabulary(platform: str = "macos", limit: int = 64) -> list[str]:
    """Names people say to this agent, as recognizer context (TinyASR's context phrases): the platform's apps the
    step rules know, common sites and the user folders. Without them "Open Notes and" can come back as one unknown
    word ("Open boatsand.") that reads as a whole request."""
    from .steps import APP_ALIASES, USER_FOLDERS

    col = 1 if platform == "windows" else 0
    names = [v[col] for v in APP_ALIASES.values() if v[col]]
    names += list(COMMON_SITES) + sorted(set(USER_FOLDERS.values()))
    return list(dict.fromkeys(names))[:limit]


def _platform(args: argparse.Namespace) -> str:
    if args.server_command:
        return "windows" if args.platform == "windows" else "macos"
    return "windows" if args.target == "win-vm" else "macos"


class KeyWatch:
    """Esc twice within 1 s -> ``on_hard_stop`` (terminal only; arrow keys' escape sequences don't count)."""

    def __init__(self, loop: asyncio.AbstractEventLoop, on_hard_stop: Any) -> None:
        self.loop, self.on_hard_stop = loop, on_hard_stop
        self.saved = None
        self.stop = threading.Event()

    def start(self) -> None:
        if not sys.stdin.isatty():
            return
        import termios
        import tty

        fd = sys.stdin.fileno()
        self.saved = termios.tcgetattr(fd)
        tty.setcbreak(fd)
        threading.Thread(target=self._run, name="keywatch", daemon=True).start()

    def _run(self) -> None:
        import select

        last = 0.0
        while not self.stop.is_set():
            r, _, _ = select.select([sys.stdin], [], [], 0.1)
            if not r:
                continue
            ch = os.read(sys.stdin.fileno(), 1)
            if ch != b"\x1b":
                continue
            r, _, _ = select.select([sys.stdin], [], [], 0.02)
            if r:  # an escape sequence (arrow key): swallow it
                os.read(sys.stdin.fileno(), 8)
                continue
            now = time.monotonic()
            if now - last <= 1.0:
                self.loop.call_soon_threadsafe(self.on_hard_stop, "esc esc")
                last = 0.0
            else:
                last = now

    def close(self) -> None:
        self.stop.set()
        if self.saved is not None:
            import termios

            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, self.saved)


def duplex_source(args: argparse.Namespace, listener: Any, classifier: Any) -> tuple[Any, Any]:
    """The mic and speaker for spoken replies you can talk over (speech/duplex.py): the OS's echo canceller when the
    VPIO helper is built (macOS), else WebRTC AEC3 (the ``aec`` extra), else none (headphones)."""
    from ..speech.duplex import DeviceDuplex, ReplyController, ReplyPlayer, VPIOSource, make_aec

    player = ReplyPlayer()
    mode = args.aec
    if mode == "auto":  # WebRTC AEC3 is what the loopback tests cover; the VPIO helper is opt-in (--aec os) until
        # it has been checked on a real mic and speaker
        try:
            import livekit.rtc  # noqa: F401

            mode = "webrtc"
        except ImportError:
            mode = "os" if VPIOSource.available() else "none"
    if mode == "webrtc":
        try:
            aec = make_aec("webrtc")
        except ImportError:
            print("  (no WebRTC AEC: install the planner's aec extra; replies may be heard as speech, use headphones)", flush=True)
            aec = make_aec("none")
        source: Any = DeviceDuplex(player, aec)
    elif mode == "os":
        source = VPIOSource(player)
    else:
        print("  (no echo cancelling: use headphones with --say)", flush=True)
        source = DeviceDuplex(player, make_aec("none"))
    ReplyController(player, listener)
    classifier.replying = lambda: player.active
    print(f"  spoken replies: {type(source).__name__}, echo cancelling {mode}", flush=True)
    return source, player


async def listen_session(args: argparse.Namespace, log: Path) -> int:
    import numpy as np

    from ..speech.audio import read_wav
    from ..speech.earcons import NullPlayer, SoundPlayer
    from ..speech.listener import ListenConfig, Listener, MicSource, StreamSource
    from .choices import ChoiceLog
    from .interrupts import INTERRUPT_HOOK, InterruptGate
    from .turns import TurnClassifier, complete_request

    platform = _platform(args)
    choices = ChoiceLog()
    classifier = TurnClassifier(classifier_provider(args), platform, choices=choices)
    clips = [np.asarray(read_wav(Path(c))[0], dtype=np.float32) for c in args.audio]
    use_mic = not clips
    player = SoundPlayer() if (use_mic and not args.no_earcons) else NullPlayer()
    listener = Listener(make_listener_asr(args), classify=classifier.classify, player=player,
                        config=ListenConfig(partials=use_mic), text_complete=lambda t, acting: complete_request(t, acting, platform))
    print("loading the listener (VAD, turn model, ASR)...", flush=True)
    await asyncio.to_thread(listener.load)
    if hasattr(listener.asr, "set_context"):
        listener.asr.set_context(vocabulary(platform))
    reply_player = None
    if use_mic and args.say:
        source, reply_player = duplex_source(args, listener, classifier)
    else:
        source = MicSource() if use_mic else StreamSource()
    events = listener.subscribe()
    gate = InterruptGate(listener, platform, speech_end_clock=lambda a: (source.t0 or 0.0) + a,
                         on_record=lambda r: print(f"  interrupt: {r.kind} {r.heard!r}"
                                                   + (f" -> {r.note}" if r.note else ""), flush=True), choices=choices)
    runner = Runner(args)
    loop = asyncio.get_running_loop()
    state: dict[str, Any] = {"task": None, "quit": False, "started_at": None}
    queue_left = list(clips)

    def hard_stop(why: str) -> None:
        task = state["task"]
        if task is not None and not task.done():
            print(f"\n  hard stop ({why})", flush=True)
            task.cancel()
        if why == "ctrl-c":
            state["quit"] = True
            if task is None or task.done():
                loop.call_soon(events.put_nowait, None)

    keys = KeyWatch(loop, hard_stop)
    try:
        loop.add_signal_handler(signal.SIGINT, hard_stop, "ctrl-c")
    except (NotImplementedError, RuntimeError):
        pass

    def say_reply(text: str) -> None:
        """Our own TTS when we play replies (talk over them); otherwise the old fire-and-forget ``say``."""
        if reply_player is None:
            speak(text)
            return

        async def go() -> None:
            from ..speech import tts

            try:
                samples = await asyncio.to_thread(tts.render, text[:300])
            except Exception as exc:
                print(f"  (reply not spoken: {exc})", flush=True)
                return
            reply_player.play(samples, text)

        asyncio.ensure_future(go())

    async def run_one(text: str, ev: Any) -> None:
        speech_end = (source.t0 or 0.0) + ev.audio_t
        listener.acting, listener.request = True, text
        gate.drain()
        choices.begin()
        started = time.perf_counter()
        status, line, record = "blocked", "", {}
        try:
            record = await runner.request(text)
            status, line = outcome_line(record)
        except asyncio.CancelledError:
            status, line = "stopped", "hard stop: the request was cancelled"
            await runner.close()  # the cancelled call may have left the MCP stream mid-message: reconnect next time
        finally:
            listener.acting, listener.request = False, ""
            listener.last_request = text
            listener.engaged_until = listener.clock() + listener.cfg.follow_up_s
        if status == "blocked" and line.startswith("Stopped"):
            status = "stopped"
        listener.ask_open = status == "asked"
        ended = time.perf_counter()
        voice = record.get("voice") or {}
        first = record.get("first_dispatch_ms")
        ready = float(record.get("mcp_ready_ms") or 0.0)
        timing = {
            "speech_end_to_commit_ms": round((ev.data.get("commit_t", ev.t) - speech_end) * 1000, 1),
            "speech_end_to_start_ms": round((started - speech_end) * 1000, 1),
            "speech_end_to_first_action_ms": round((started - speech_end) * 1000 + ready + float(first), 1) if first is not None else None,
            "speech_end_to_done_ms": round((ended - speech_end) * 1000, 1),
        }
        print(f"  {status}: {line}", flush=True)
        print(f"  steps {[s.get('path') for s in voice.get('steps') or []]}  commit {timing['speech_end_to_commit_ms']} ms  "
              f"first action {timing['speech_end_to_first_action_ms']} ms  done {timing['speech_end_to_done_ms']} ms", flush=True)
        if args.say:
            say_reply(f"{'Done' if status.startswith('done') else status.capitalize()}. {line}")
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"time": time.time(), "mode": "listen", "heard": ev.data.get("heard", ev.text), "request": text,
                                 "status": status, "result": line, "paths": [s.get("path") for s in voice.get("steps") or []],
                                 "interrupts": [r.record() for r in gate.records], **timing}, ensure_ascii=False, default=str) + "\n")
        gate.records.clear()

    async def feeder() -> None:
        """Clip mode: the next clip goes in --interrupt-delay s after a request starts (one interrupt per request), or
        once the session has been quiet for 1.5 s with nothing running (a new request)."""
        if not queue_left:
            return
        assert isinstance(source, StreamSource)
        source.enqueue(queue_left.pop(0))
        quiet = 0.0
        while queue_left and not state["quit"]:
            await asyncio.sleep(0.05)
            task = state["task"]
            calm = source.idle and not listener.busy
            if task is not None and not task.done():
                quiet = 0.0
                acting_for = time.perf_counter() - (state["started_at"] or time.perf_counter())
                if not state.get("interrupt_sent") and calm and acting_for >= args.interrupt_delay:
                    source.enqueue(queue_left.pop(0))
                    state["interrupt_sent"] = True
                continue
            quiet = quiet + 0.05 if calm else 0.0
            if quiet >= 1.5:
                source.enqueue(queue_left.pop(0))
                quiet = 0.0

    await listener.start(source)
    keys.start()
    feed = asyncio.create_task(feeder())
    print("grounder-voice --listen: talk when you like" + (" (clips)" if clips else "") +
          ". Talk over it to interrupt; Esc Esc stops the current request; Ctrl-C quits.", flush=True)
    idle_since = time.perf_counter()
    try:
        while not state["quit"]:
            try:
                ev = await asyncio.wait_for(events.get(), 0.25)
            except asyncio.TimeoutError:
                ev = None
            task = state["task"]
            if task is not None and task.done():
                state["task"] = None
                idle_since = time.perf_counter()
            if ev is None:
                if clips and not queue_left and feed.done() and state["task"] is None and source.idle \
                        and not listener.busy and time.perf_counter() - idle_since > 2.0:
                    break
                continue
            if ev.kind == "speech_started":
                print("  ...", end="\r", flush=True)
            elif ev.kind == "partial" and use_mic:
                print(f"  ... {ev.text[-70:]}", end="\r", flush=True)
            elif ev.kind == "ignored":
                v = ev.data.get("verdict")
                if str(ev.data.get("reason", "")).startswith("choice: ambiguous") and v is not None and v.choice is not None:
                    ch = v.choice
                    opts = [o for o in ch.options if o != ch.chosen][:3] or ch.options[:3]
                    q = f"Which one do you mean: {' or '.join(repr(o) for o in opts)}?"
                    print(f"  {q}", flush=True)
                    if args.say:
                        say_reply(q)
                elif ev.data.get("heard"):
                    print(f"  (not for me: {ev.data['heard']!r}, {ev.data.get('reason')})", flush=True)
            elif ev.kind in ("request", "answer"):
                if state["task"] is not None:
                    continue  # the gate handles turns while a request runs
                print(f"  heard: {ev.data.get('heard')!r}" + (f" -> {ev.text!r}" if ev.text != ev.data.get('heard') else ""), flush=True)
                # an answer goes to the session as heard ("yes", "I meant Sound"), except a picked option, which the
                # classifier already turned into "I meant <label>"
                choice_answer = str(ev.data.get("reason", "")).startswith("choice:")
                text = ev.text if ev.kind == "request" or choice_answer else ev.data.get("heard", ev.text)
                ctx = contextvars.copy_context()
                ctx.run(INTERRUPT_HOOK.set, gate)
                state["task"] = asyncio.create_task(run_one(text, ev), context=ctx)
                state["started_at"], state["interrupt_sent"] = time.perf_counter(), False
            elif ev.kind == "stopped":
                break
        if state["task"] is not None:
            try:
                await state["task"]
            except asyncio.CancelledError:
                pass
        return 0
    finally:
        keys.close()
        feed.cancel()
        await listener.stop()
        await runner.close()
        try:
            loop.remove_signal_handler(signal.SIGINT)
        except Exception:
            pass
        cpu = listener.cpu
        print(f"listener: {cpu['vad_frames'] * 512 / SAMPLE_RATE:.0f} s of audio, VAD {cpu['vad_s']:.2f} s CPU, "
              f"turn model {cpu['turn_calls']} calls {cpu['turn_s']:.2f} s, ASR {cpu['asr_calls']} calls, "
              f"E4B turn calls {classifier.model_calls}", flush=True)
