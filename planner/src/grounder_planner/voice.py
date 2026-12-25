"""Voice end to end: recorded utterances -> local speech recognition -> Conversation -> tiny-grounder -> spoken reply.

Each turn is one audio clip fed in real time, as if push-to-talk were held for its length. A stop clip is a hook:
it is played (fed to the recognizer) while a turn is running, and its partial transcripts go to the
``StopController``, exactly as a live spoken stop would. Nothing here opens a microphone; replies go to audio files
by default (``--speak file``), so a VM run never plays sound on the host either.

Measured per turn (one clock, ``time.perf_counter``):

* ``ptt_to_feedback_ms``: push-to-talk press to the listening cue being issued; ``ptt_to_first_partial_ms`` beside it.
* ``speech_end_to_final_ms``: end of speech in the clip (energy-based) to the final transcript.
* ``speech_end_to_first_dispatch_ms``: end of speech to the first tool call sent to tiny-grounder.
* ``speech_end_to_verified_effect_ms``: end of speech to the receipt that verifies the result (the first delivered
  change's readback for an action, the done receipt for a question).
* ``stop``: spoken-stop end to recognition, recognition to acknowledgement, and the generation's return.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import shlex
import threading
import time
from pathlib import Path
from typing import Any, Iterable

from .client import GrounderClient
from .conversation import Conversation, GoalWriter
from .converse import HookRunner, ObservedProvider, load_spec, parse_command, run_check, stop_ack_record
from .session import Limits, RssSampler, Trace
from .speech.resolve import Resolution, new_name_spans, resolve_entities
from .speech import SpeechInput, SpeechOutput, StopController, configure_realtime
from .speech.audio import read_wav, speech_bounds
from .speech.base import Utterance


class NullOutput(SpeechOutput):
    class _Done:
        done = True

        def cancel(self) -> None: ...

        def wait(self, timeout: float | None = None) -> bool:
            return True

    def speak(self, text: str):  # type: ignore[override]
        return self._Done()

    def cancel_all(self) -> None: ...


class FileOutput(SpeechOutput):
    """``say`` into one audio file per reply (no sound on the host); cancellable like the speaker path."""

    def __init__(self, folder: Path) -> None:
        from .speech.output import SayOutput

        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.count = 0
        self._outputs: list[Any] = []
        self._say = SayOutput

    def speak(self, text: str):  # type: ignore[override]
        self.count += 1
        out = self._say(output_file=self.folder / f"reply-{self.count:02d}.aiff")
        self._outputs.append(out)
        return out.speak(text)

    def cancel_all(self) -> None:
        for out in self._outputs:
            out.cancel_all()


def make_input(backend: str, apple_vm: bool, repo: Path) -> SpeechInput:
    if backend == "parakeet":
        from .speech.backends.parakeet import ParakeetSpeechInput, available

        reason = available()
        if reason:
            raise SystemExit(f"parakeet unavailable: {reason}")
        return ParakeetSpeechInput()
    from .speech.backends.apple import AppleSpeechInput

    if not apple_vm:
        raise SystemExit("the Apple recognizer runs only in the macOS test VM here: pass --apple-vm")
    return AppleSpeechInput([str(repo / "demo/macapps/vmssh.sh"), "exec", "speech-bench/apple/.build/release/speechcli"])


def known_names(conv: Any) -> list[str]:
    """File and app names the conversation has seen in receipts, plus its references."""
    labels = getattr(getattr(conv, "client", None), "labels", {}) or {}
    names = [label for label in labels.values() if isinstance(label, str) and "." in label]
    for value in (getattr(conv, "refs", {}) or {}).values():
        if isinstance(value, str) and "." in value:
            names.append(value)
        elif isinstance(value, list):
            names += [v for v in value if isinstance(v, str) and "." in v]
    return list(dict.fromkeys(names))


def resolve_heard(text: str, conv: Any) -> Resolution:
    """Map misheard file names onto names the agent has seen; new names ("rename it X") are left alone."""
    return resolve_entities(text, known_names(conv), protect_new_names=True)


_KEEP_CAPITALIZED = {
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
    "december", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "i",
}


def sentence_case_new_names(text: str, known: Iterable[str] = ()) -> str:
    """Speech carries no letter case, but recognizers often title-case a spoken phrase ("Rename it November Hosting
    Expenses"). A new name whose every word is title-cased is put in sentence case ("November hosting expenses").
    Words in capitals (PDF, Q4), month and weekday names, and words written capitalized in a ``known`` name (a vendor
    such as "Larchpoint" in an existing file name) keep their capital; names typed with other casing are left alone."""
    keep = set(_KEEP_CAPITALIZED)
    for name in known:
        keep.update(w.casefold() for w in re.findall(r"[A-Za-z]+", str(name)) if w[:1].isupper())
    out = text
    for start, end in reversed(new_name_spans(text)):
        words = text[start:end].split(" ")
        alpha = [w for w in words if w.isalpha()]
        if len(alpha) >= 2 and all(w[0].isupper() and (len(w) == 1 or w[1:].islower()) for w in alpha):
            fixed = [words[0]] + [w.lower() if w.isalpha() and w[1:].islower() and w.casefold() not in keep else w
                                  for w in words[1:]]
            out = out[:start] + " ".join(fixed) + out[end:]
    return out


def resolve_clips(items: list[str]) -> dict[str, Path]:
    """Clips by id: a folder with manifest.jsonl (rows {"clip", "id"}), or files (id = file stem)."""
    clips: dict[str, Path] = {}
    for item in items:
        path = Path(item)
        if path.is_dir():
            manifest = path / "manifest.jsonl"
            if manifest.exists():
                for line in manifest.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        row = json.loads(line)
                        clips.setdefault(str(row.get("id") or Path(row["clip"]).stem), path / row["clip"])
            else:
                for wav in sorted(path.glob("*.wav")):
                    clips[wav.stem] = wav
        else:
            clips[path.stem] = path
    return clips


def speech_end_s(path: Path) -> float:
    samples, rate = read_wav(path)
    return speech_bounds(samples, rate)[1]


class VoiceHookRunner(HookRunner):
    """Adds the ``play`` action: feed a clip to a second recognizer stream, its partials go to the StopController."""

    def __init__(self, *args: Any, clips: dict[str, Path], listener: SpeechInput, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.clips = clips
        self.listener = listener
        self.played: list[dict[str, Any]] = []
        self.threads: list[threading.Thread] = []

    def fire(self, hook: Any) -> None:
        if hook.spec.get("action") != "play":
            return super().fire(hook)
        with self._lock:
            if hook.fired_t is not None:
                return
            hook.fired_t = self.clock()
        clip = self.clips[str(hook.spec["audio"])]
        thread = threading.Thread(target=self._play, args=(hook, clip), daemon=True)
        self.threads.append(thread)
        thread.start()

    def _play(self, hook: Any, clip: Path) -> None:
        t0 = self.clock()
        end = speech_end_s(clip)
        info: dict[str, Any] = {"audio": hook.spec["audio"], "start_t": t0, "speech_end_t": t0 + end}

        def on_event(ev: Any) -> None:
            if self.controller.observe_partial(ev.text, t=self.clock(), spoken_t=t0 + end):
                info["stop_text"] = ev.text
                info["stop_trigger_t"] = self.controller.event.trigger_t if self.controller.event else None

        try:
            utt = self.listener.transcribe_file(clip, realtime=True, on_event=on_event)
            info["final"] = utt.text
        except Exception as exc:  # the stop path must never take the turn down
            info["error"] = f"{type(exc).__name__}: {exc}"
        hook.result = "stop" if "stop_text" in info else "not_recognized_as_stop"
        self.played.append(info)
        self.trace.write("hook", spec=hook.spec, result=hook.result, final=info.get("final"))


async def run_voice(client: Any, provider: Any, spec: dict[str, Any], clips: dict[str, Path], speech_in: SpeechInput,
                    stop_in: SpeechInput, speech_out: SpeechOutput, *, limits: Limits, trace: Trace,
                    goal_writer: GoalWriter | None, turn_check: list[str], hook_command: list[str],
                    include_instructions: bool = True, arm: str = "plain", max_elements: int = 40) -> dict[str, Any]:
    observed = ObservedProvider(provider)
    conv = Conversation(client, observed, platform=spec.get("platform", "desktop"), limits=limits, trace=trace,
                        goal_writer=goal_writer, default_location=spec.get("location", ""),
                        include_instructions=include_instructions, arm=arm, max_elements=max_elements)
    clock = time.perf_counter
    turns_out = []
    for index, turn in enumerate(spec["turns"]):
        clip = clips[str(turn["audio"])]
        acks: list[float] = []
        controller = StopController(on_ack=lambda source: acks.append(clock()))
        controller.add_listener(conv.stop_listener)
        controller.add_listener(lambda ev: speech_out.cancel_all())
        hooks = VoiceHookRunner(conv, turn.get("hooks") or [], controller, hook_command, observed, trace,
                                clips=clips, listener=stop_in)
        hooks.install()
        # push-to-talk: the cue comes first and never waits for the recognizer
        t_ptt = clock()
        cue = speech_out.speak("Listening.") if turn.get("cue", True) else None
        t_cue = clock()
        if cue is not None:
            cue.cancel()
        utt: Utterance = await asyncio.to_thread(speech_in.transcribe_file, clip, realtime=True, on_event=None)
        t0 = getattr(speech_in, "_t0", t_ptt)
        t_speech_end = t0 + speech_end_s(clip)
        t_final = t0 + utt.final.t if utt.final else clock()
        resolution = resolve_heard(utt.text, conv)
        said = sentence_case_new_names(resolution.text, known_names(conv))
        try:
            report = await conv.say(said, heard_t=t_speech_end)
        finally:
            hooks.uninstall()
        for thread in hooks.threads:
            thread.join(timeout=20)
        t_reply = clock()
        handle = speech_out.speak(report.reply)
        reply_issue_ms = (clock() - t_reply) * 1000
        handle.wait(30)
        check = run_check(turn_check, str(spec.get("id", "")), index, report.answer)
        timing = report.timing
        effect_t = None
        first_effect = timing.get("to_first_effect_ms")
        if first_effect is not None:
            effect_t = first_effect
        elif report.outcome in ("answered", "asked", "done", "blocked"):
            effect_t = timing.get("turn_ms")
        first_partial = utt.first_partial_t
        stop = stop_ack_record(controller, conv, observed)
        if hooks.played:
            played = hooks.played[-1]
            if played.get("stop_trigger_t") is not None:
                stop["spoken_end_to_trigger_ms"] = round((played["stop_trigger_t"] - played["speech_end_t"]) * 1000, 1)
            stop["stop_transcript"] = played.get("stop_text") or played.get("final")
        if acks and controller.event is not None:
            stop["trigger_to_ack_ms"] = round((acks[0] - controller.event.trigger_t) * 1000, 2)
        row = {
            "index": index, "audio": turn["audio"], "heard": utt.text, "resolved_text": resolution.text, "said": said,
            "entity_matches": [{"status": m.status, "span": m.span, "name": m.candidate} for m in resolution.matches], "expected_text": turn.get("say", ""),
            "transcript_error": utt.error, "report": report.record(), "check": check,
            "passed": bool(check.get("passed")) if check else None, "hooks": hooks.record(t_ptt), "stop": stop,
            "latency": {
                "ptt_to_feedback_ms": round((t_cue - t_ptt) * 1000, 1),
                "ptt_to_first_partial_ms": round((t0 + first_partial - t_ptt) * 1000, 1) if first_partial is not None else None,
                "speech_end_to_final_ms": round((t_final - t_speech_end) * 1000, 1),
                "speech_end_to_first_dispatch_ms": timing.get("to_first_dispatch_ms"),
                "speech_end_to_verified_effect_ms": effect_t,
                "reply_issue_ms": round(reply_issue_ms, 1),
            },
        }
        trace.write("voice_turn", **{k: v for k, v in row.items() if k != "report"})
        turns_out.append(row)
    passed = [t["passed"] for t in turns_out]
    return {"session": spec.get("id"), "turns": turns_out, "refs": conv.refs,
            "passed": all(p is True for p in passed) if passed and all(p is not None for p in passed) else None}


def main_voice(args: argparse.Namespace) -> int:
    from .cli import conversation_limits, conversation_provider, planner_arm
    from .config import load_config

    configure_realtime()
    repo = Path(__file__).resolve().parents[3]
    clips = resolve_clips(args.audio)
    if args.session:
        spec = load_spec(args.session)
    else:
        spec = {"id": "voice", "location": args.location, "turns": [{"audio": cid} for cid in clips]}
    cfg = load_config(args.config) if args.config else None
    provider = conversation_provider(args, cfg)
    writer = GoalWriter(provider if args.goal_writer == "model" and not args.agent else None)
    out_dir = Path(args.out or "voice-out")
    out_dir.mkdir(parents=True, exist_ok=True)
    speech_out: SpeechOutput
    if args.speak == "say":
        from .speech.output import SayOutput

        speech_out = SayOutput()
    elif args.speak == "file":
        speech_out = FileOutput(out_dir / "replies")
    else:
        speech_out = NullOutput()
    speech_in = make_input(args.backend, args.apple_vm, repo)
    stop_in = speech_in  # turns are transcribed before they run, so the stop clip reuses the idle recognizer
    t = time.perf_counter()
    speech_in.load()
    load_ms = round((time.perf_counter() - t) * 1000, 1)
    trace = Trace(out_dir / "voice.jsonl")
    trace.write("config", backend=args.backend, apple_vm=args.apple_vm, agent=args.agent or (cfg.name if cfg else ""),
                run_config=cfg.record() if cfg else None, spec=spec, speech_load_ms=load_ms,
                provider=provider.describe(), goal_writer=args.goal_writer)

    async def go() -> dict[str, Any]:
        with RssSampler() as rss:
            async with GrounderClient(shlex.split(args.server_command), call_timeout=args.call_timeout) as client:
                out = await run_voice(client, provider, spec, clips, speech_in, stop_in, speech_out,
                                      limits=conversation_limits(args, cfg), trace=trace, goal_writer=writer,
                                      turn_check=parse_command(args.turn_check_command),
                                      hook_command=parse_command(args.hook_command),
                                      include_instructions=cfg.planner.include_server_instructions if cfg else True,
                                      arm=planner_arm(args, cfg), max_elements=cfg.planner.max_elements if cfg else 40)
        out.update(rss.record(), speech_backend=args.backend, speech_load_ms=load_ms)
        return out

    try:
        out = asyncio.run(go())
    finally:
        speech_in.close()
    line = json.dumps(out, ensure_ascii=False, default=str)
    (out_dir / "voice-result.json").write_text(line + "\n", encoding="utf-8")
    print(line)
    return 0 if out.get("passed") else 1
