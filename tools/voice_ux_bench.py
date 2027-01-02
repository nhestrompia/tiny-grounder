"""Measure the hands-free listener on the voice-ux clip sets (tools/voice_ux_clips.py). No microphone, no GUI.

    planner/.venv/bin/python -m tools.voice_ux_bench complete|pause|background|interrupt|ram|all [--clips DIR] [--out FILE]
        [--no-model]   # interrupts/background: rules only (no E4B call to 127.0.0.1:8091)

complete / pause / interrupt clips are streamed in real time (latencies are wall-clock, as a speaker would see them);
the background clip is streamed as fast as the engine takes it (it counts turns, not latency). The E4B fallback uses
the local llama-server at 127.0.0.1:8091 when it answers /health.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "planner" / "src"))


def rss_mb() -> float:
    import psutil

    return psutil.Process(os.getpid()).memory_info().rss / 2**20


def pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    lo, hi = int(k), min(len(xs) - 1, int(k) + 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 1)


def provider_or_none(use_model: bool):
    if not use_model:
        return None
    import urllib.request

    try:
        with urllib.request.urlopen("http://127.0.0.1:8091/health", timeout=3) as r:
            if b"ok" not in r.read():
                return None
    except Exception:
        return None
    from grounder_planner.providers.llamacpp import LlamaCppProvider

    return LlamaCppProvider("http://127.0.0.1:8091", 0.0, 1.0, 0, 0, 64)


class Shared:
    def __init__(self, use_model: bool) -> None:
        from grounder_planner.assistant.turns import TurnClassifier
        from grounder_planner.speech import turn_models
        from grounder_planner.speech.asr import make_asr

        self.asr = make_asr()
        self.asr.load()
        if hasattr(self.asr, "set_context") and os.environ.get("VOICE_UX_CONTEXT", "1") == "1":
            from grounder_planner.assistant.listen import vocabulary

            self.asr.set_context(vocabulary("macos"))  # what a --listen session gives the recognizer
        self.vad = turn_models.SileroVAD()
        self.turn = turn_models.SmartTurn()
        self.provider = provider_or_none(use_model)
        self.classifier = TurnClassifier(self.provider, "macos")
        self.no_text = False


async def stream(shared: Shared, path: Path, realtime: bool, acting: bool = False, request: str = "",
                 partials: bool = False):
    import numpy as np

    from grounder_planner.speech.audio import read_wav
    from grounder_planner.speech.listener import ArraySource, ListenConfig, Listener

    samples, rate = read_wav(path)
    assert rate == 16000, path
    shared.vad.reset()
    from grounder_planner.assistant.turns import complete_request

    lis = Listener(shared.asr, vad=shared.vad, turn=shared.turn, classify=shared.classifier.classify,
                   config=ListenConfig(partials=partials), text_complete=None if shared.no_text else complete_request)
    lis.acting, lis.request = acting, request
    src = ArraySource(np.asarray(samples, dtype=np.float32), realtime=realtime)
    await lis.start(src)
    await lis.wait_stopped()
    while lis.pending_classify:
        await asyncio.sleep(0.01)
    return lis, src


def text_timing(commit, end_wall: float) -> dict:
    """Streaming ASR: the finish call's wall time, when the final text arrived against speech end, and how long the
    commit waited on it (0 when the text was in before the turn decision)."""
    if commit is None or not commit.data.get("streamed"):
        return {"streamed": False}
    ft = commit.data["final_t"]
    return {"streamed": True, "finish_ms": round(commit.data["finish_ms"], 1),
            "final_after_speech_end_ms": round((ft - end_wall) * 1000, 1),
            "commit_to_final_ms": round(max(0.0, ft - commit.t) * 1000, 1),
            "final_before_commit_ms": round((commit.t - ft) * 1000, 1)}


def timing_summary(rows: list[dict]) -> dict:
    s = [r for r in rows if r.get("streamed")]
    if not s:
        return {"streamed_turns": 0}
    return {"streamed_turns": len(s), "finish_p50_ms": pct([r["finish_ms"] for r in s], 0.5),
            "finish_p90_ms": pct([r["finish_ms"] for r in s], 0.9),
            "commit_to_final_p50_ms": pct([r["commit_to_final_ms"] for r in s], 0.5),
            "final_after_speech_end_p50_ms": pct([r["final_after_speech_end_ms"] for r in s], 0.5)}


def load_manifest(d: Path) -> list[dict]:
    return json.loads((d / "manifest.json").read_text())


async def run_complete(shared: Shared, clips: Path) -> dict:
    rows = []
    for m in load_manifest(clips / "complete"):
        lis, src = await stream(shared, clips / "complete" / m["file"], True)
        commits = [e for e in lis.history if e.kind == "turn_committed"]
        reqs = [e for e in lis.history if e.kind == "request"]
        end_wall = src.t0 + m["speech_end"]
        first = commits[0] if commits else None
        rows.append({"file": m["file"], "text": m["text"], "turns": len(commits),
                     "heard": first.text if first else "", "why": first.data.get("why") if first else None, "by_text": first.data.get("by_text") if first else None,
                     "p_complete": first.data.get("probability") if first else None,
                     "commit_ms": round((first.t - end_wall) * 1000, 1) if first else None,
                     "vad_end_ms": round((first.audio_t - m["speech_end"]) * 1000, 1) if first else None,
                     "request": bool(reqs), "got_it_ms": round((reqs[0].t - end_wall) * 1000, 1) if reqs else None,
                     "classify": reqs[0].data.get("source") if reqs else (lis.history[-2].data.get("reason") if len(lis.history) > 1 else ""),
                     **text_timing(first, end_wall)})
        print(json.dumps(rows[-1]), flush=True)
    lat = [r["commit_ms"] for r in rows if r["commit_ms"] is not None]
    got = [r["got_it_ms"] for r in rows if r["got_it_ms"] is not None]
    return {"set": "complete", "clips": len(rows), "one_turn": sum(r["turns"] == 1 for r in rows), **timing_summary(rows),
            "commit_p50_ms": pct(lat, 0.5), "commit_p90_ms": pct(lat, 0.9), "commit_max_ms": max(lat) if lat else None,
            "within_350": sum(x <= 350 for x in lat), "timeouts": sum(r["why"] == "timeout" for r in rows),
            "requests": sum(r["request"] for r in rows), "got_it_p50_ms": pct(got, 0.5), "rows": rows}


async def run_pause(shared: Shared, clips: Path) -> dict:
    rows = []
    for m in load_manifest(clips / "pause"):
        lis, src = await stream(shared, clips / "pause" / m["file"], True)
        commits = [e for e in lis.history if e.kind == "turn_committed"]
        early = [e for e in commits if e.audio_t < m["resume_t"]]
        last = commits[-1] if commits else None
        rows.append({"file": m["file"], "text": m["text"], "gaps": m["gaps"], "turns": len(commits),
                     "cut_early": bool(early), "heard": [e.text for e in commits],
                     "why": [e.data.get("why") for e in commits], "p": [e.data.get("probability") for e in commits],
                     "commit_ms": round((last.t - (src.t0 + m["speech_end"])) * 1000, 1) if last and not early else None,
                     **text_timing(last, src.t0 + m["speech_end"])})
        print(json.dumps(rows[-1]), flush=True)
    lat = [r["commit_ms"] for r in rows if r["commit_ms"] is not None]
    return {"set": "pause", "clips": len(rows), "cut_early": sum(r["cut_early"] for r in rows), **timing_summary(rows),
            "commit_p50_ms": pct(lat, 0.5), "commit_p90_ms": pct(lat, 0.9), "rows": rows}


async def run_background(shared: Shared, clips: Path, name: str = "background") -> dict:
    m = load_manifest(clips / name)[0]
    t = time.perf_counter()
    calls0 = shared.classifier.model_calls
    lis, _ = await stream(shared, clips / name / m["file"], False)
    kinds: dict[str, int] = {}
    for e in lis.history:
        kinds[e.kind] = kinds.get(e.kind, 0) + 1
    started = [{"kind": e.kind, "text": e.data.get("heard"), "source": e.data.get("source")} for e in lis.history
               if e.kind in ("request", "answer")]
    ignored = [{"heard": e.data.get("heard", ""), "reason": e.data.get("reason"), "source": e.data.get("source")}
               for e in lis.history if e.kind == "ignored"]
    return {"set": name, "seconds": m["seconds"], "sentences": m["sentences"], "events": kinds,
            "work_started": len(started), "started": started, "model_calls": shared.classifier.model_calls - calls0,
            "wall_s": round(time.perf_counter() - t, 1), "ignored_sample": ignored[:200]}


SHORT_OK = {
    "stop": {"stop"}, "cancel": {"cancel"}, "mute": {"mute"}, "pause": {"pause"}, "yes": {"yes", "yeah"},
    "no": {"no"}, "mm hmm": {"mm hmm", "mhm", "mm", "hmm", "uh huh", "mm hm", "mmhmm", "mmhm"}, "okay": {"okay", "ok"},
}


def short_norm(text: str) -> str:
    import re

    return " ".join(re.sub(r"[^a-z ]", " ", text.lower().replace("-", " ")).split())


async def run_short(shared: Shared, clips: Path) -> dict:
    """One-word commands while acting: the first turn's text must be the word (non-empty and correct)."""
    rows = []
    for m in load_manifest(clips / "short"):
        lis, src = await stream(shared, clips / "short" / m["file"], True, acting=True,
                                request="open Safari and go to the news")
        commits = [e for e in lis.history if e.kind == "turn_committed"]
        started = next((e for e in lis.history if e.kind == "speech_started"), None)
        want = short_norm(m["text"])
        heard = commits[0].text if commits else ""
        ok = short_norm(heard) in SHORT_OK[want]
        rows.append({"file": m["file"], "text": m["text"], "voice": m["voice"], "rate": m.get("rate"), "heard": heard,
                     "empty": not short_norm(heard), "ok": ok,
                     "vad_onset_ms": round((started.audio_t - m["speech_start"]) * 1000, 1) if started else None,
                     "fed_from_ms": round((started.data.get("fed_from", m["speech_start"]) - m["speech_start"]) * 1000, 1)
                     if started else None,
                     "ignored": next((e.data.get("reason") for e in lis.history if e.kind == "ignored"), None)})
        print(json.dumps(rows[-1]), flush=True)
    by: dict[str, list[int]] = {}
    for r in rows:
        k = short_norm(r["text"])
        by.setdefault(k, [0, 0])
        by[k][0] += r["ok"]
        by[k][1] += 1
    return {"set": "short", "clips": len(rows), "correct": sum(r["ok"] for r in rows),
            "non_empty": sum(not r["empty"] for r in rows),
            "accuracy": round(sum(r["ok"] for r in rows) / max(1, len(rows)), 3), "by_word": by,
            "vad_onset_p50_ms": pct([r["vad_onset_ms"] for r in rows if r["vad_onset_ms"] is not None], 0.5),
            "vad_onset_p90_ms": pct([r["vad_onset_ms"] for r in rows if r["vad_onset_ms"] is not None], 0.9), "rows": rows}


async def run_interrupt(shared: Shared, clips: Path) -> dict:
    rows = []
    for m in load_manifest(clips / "interrupt"):
        lis, src = await stream(shared, clips / "interrupt" / m["file"], True, acting=True,
                                request="open Safari and go to the news")
        ints = [e for e in lis.history if e.kind == "interrupt"]
        commits = [e for e in lis.history if e.kind == "turn_committed"]
        end_wall = src.t0 + m["speech_end"]
        got = ints[0].data.get("kind") if ints else "other"
        rows.append({"file": m["file"], "text": m["text"], "want": m["kind"], "got": got, "ok": got == m["kind"],
                     "heard": commits[0].text if commits else "", "source": ints[0].data.get("source") if ints else None,
                     "words": ints[0].text if ints else "",
                     "verdict_ms": round((ints[0].t - end_wall) * 1000, 1) if ints else None,
                     "commit_ms": round((commits[0].t - end_wall) * 1000, 1) if commits else None,
                     "onset_ms": round((next(e for e in lis.history if e.kind == "speech_started").t - (src.t0 + m["speech_start"])) * 1000, 1)
                     if any(e.kind == "speech_started" for e in lis.history) else None,
                     **text_timing(commits[0] if commits else None, end_wall)})
        print(json.dumps(rows[-1]), flush=True)
    lat = [r["verdict_ms"] for r in rows if r["verdict_ms"] is not None]
    rules_lat = [r["verdict_ms"] for r in rows if r["verdict_ms"] is not None and r["source"] == "rules"]
    by: dict[str, list[int]] = {}
    for r in rows:
        by.setdefault(r["want"], [0, 0])
        by[r["want"]][0] += r["ok"]
        by[r["want"]][1] += 1
    return {"set": "interrupt", "clips": len(rows), "correct": sum(r["ok"] for r in rows), **timing_summary(rows),
            "accuracy": round(sum(r["ok"] for r in rows) / max(1, len(rows)), 3), "by_kind": by,
            "verdict_p50_ms": pct(lat, 0.5), "verdict_p90_ms": pct(lat, 0.9), "verdict_max_ms": max(lat) if lat else None,
            "rules_verdict_p50_ms": pct(rules_lat, 0.5), "model_calls": shared.classifier.model_calls,
            "onset_p50_ms": pct([r["onset_ms"] for r in rows if r["onset_ms"] is not None], 0.5), "rows": rows}


def run_ram(clips: Path) -> dict:
    """RSS before and after loading VAD + Smart Turn (onnxruntime imported first, as Parakeet already loads it),
    then CPU seconds per second of audio for the VAD and turn model on the complete set (fast feed)."""
    import gc

    import numpy as np
    import onnxruntime  # noqa: F401 - the ASR already has it loaded in a real session

    from grounder_planner.speech import turn_models
    from grounder_planner.speech.audio import read_wav

    if os.environ.get("RAM_WITH_ASR") == "1":  # a real session: the recognizer is already loaded
        from grounder_planner.speech.asr import make_asr

        asr = make_asr()
        asr.load()
        asr.transcribe(np.zeros(16000 * 3, dtype=np.float32))
    gc.collect()
    before = rss_mb()
    vad = turn_models.SileroVAD()
    after_vad = rss_mb()
    turn = turn_models.SmartTurn()
    turn.predict(np.zeros(16000, dtype=np.float32))
    after = rss_mb()
    audio_s = vad_cpu = turn_cpu = 0.0
    calls = 0
    for m in load_manifest(clips / "complete"):
        x = np.asarray(read_wav(clips / "complete" / m["file"])[0], dtype=np.float32)
        vad.reset()
        t = time.process_time()
        for i in range(0, len(x) - 511, 512):
            vad.prob(x[i:i + 512])
        vad_cpu += time.process_time() - t
        t = time.process_time()
        turn.predict(x[: int((m["speech_end"] + 0.2) * 16000)])
        turn_cpu += time.process_time() - t
        calls += 1
        audio_s += len(x) / 16000
    peak = rss_mb()
    return {"set": "ram", "asr_loaded_first": os.environ.get("RAM_WITH_ASR") == "1", "rss_before_mb": round(before, 1), "rss_after_vad_mb": round(after_vad, 1),
            "rss_after_both_mb": round(after, 1), "added_mb": round(after - before, 1),
            "rss_after_runs_mb": round(peak, 1), "added_after_runs_mb": round(peak - before, 1),
            "audio_s": round(audio_s, 1), "vad_cpu_s_per_audio_s": round(vad_cpu / audio_s, 4),
            "turn_cpu_ms_per_call": round(turn_cpu / calls * 1000, 1), "turn_calls": calls,
            "cpu_s_per_audio_s_with_one_turn_call_per_utterance": round((vad_cpu + turn_cpu) / audio_s, 4)}


async def amain(args: argparse.Namespace) -> dict:
    clips = Path(args.clips)
    if args.set == "ram":
        return run_ram(clips)
    shared = Shared(not args.no_model)
    shared.no_text = args.no_text_check
    out: dict = {"model": shared.provider is not None, "asr": shared.asr.name, "clips": str(clips)}
    sets = ["complete", "pause", "interrupt", "background", "background_spaced"] if args.set == "all" else args.set.split(",")
    for s in sets:
        fn = {"complete": run_complete, "pause": run_pause, "background": run_background, "interrupt": run_interrupt, "short": run_short,
              "background_spaced": lambda sh, c: run_background(sh, c, "background_spaced")}[s]
        out[s] = await fn(shared, clips)
        print(json.dumps({k: v for k, v in out[s].items() if k not in ("rows", "ignored_sample", "started")}), flush=True)
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("set", help="complete | pause | background | background_spaced | interrupt | ram | all (comma list ok)")
    p.add_argument("--clips", default=str(REPO / "runs" / "voice-ux" / "clips"))
    p.add_argument("--out", default="")
    p.add_argument("--no-model", action="store_true")
    p.add_argument("--no-text-check", action="store_true", help="Smart Turn alone decides (no rules text check)")
    args = p.parse_args(argv)
    res = asyncio.run(amain(args))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(res, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
