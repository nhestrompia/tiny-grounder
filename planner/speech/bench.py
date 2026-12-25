"""Speech benchmark: accuracy, latency, stop detection and measured peak memory per backend.

    # host backends (audio fed in real time; each run is a fresh process)
    uv run --extra speech python speech/bench.py run --backend parakeet --manifest ../runs/speech/synth/manifest.jsonl
    uv run --extra speech --extra speech-reference python speech/bench.py run --backend whisper --manifest ...
    # Apple on-device recognition in the macOS test VM (MACVM_HOST, MACVM_KEY, MACVM_KNOWN_HOSTS)
    uv run python speech/bench.py run --backend apple --apple-vm --manifest ...
    # markdown table from result files
    uv run python speech/bench.py table ../runs/speech/results/*.jsonl

Per clip it records every partial and the final transcript with timestamps measured from the first
audio chunk. Audio is fed at real-time speed, so "final latency" is the time from push-to-talk
release (end of the clip) to the final transcript. Speech end (last loud frame) is detected from the
waveform, giving a second latency from end of speech.

Stop detection: the first event whose text ``is_stop_intent`` fires; its time minus the speech end is
the recognition delay (negative when a partial caught "stop" before the speaker finished). The stop
controller's own acknowledgement latency is measured separately (``stop-ack``).

Peak RSS is the kernel's maximum resident set size of the worker process (``wait4``), never an
estimate. For Apple the recognizer runs in the system speech service, so the benchmark samples that
service's resident memory during the run and reports it beside the helper's own peak.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shlex
import statistics
import subprocess
import sys
import tarfile
import io
import tempfile
import threading
import time
from dataclasses import asdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLANNER = HERE.parent
REPO = PLANNER.parent
sys.path.insert(0, str(PLANNER / "src"))

from grounder_planner.speech.audio import read_wav, speech_bounds  # noqa: E402
from grounder_planner.speech.base import StopController, TranscriptEvent, Utterance, is_stop_intent  # noqa: E402
from grounder_planner.speech.manifest import Clip, load_commands, load_manifest  # noqa: E402
from grounder_planner.speech.scoring import CorpusScore, percentile  # noqa: E402

DEFAULT_OUT = REPO / "runs/speech/results"
BUDGET_BYTES = 4 * 1024**3
PLANNER_Q4_BYTES = int(2.84 * 1000**3)


def load_context_set(path: Path) -> dict:
    """speech/context.json: per-command relevant names plus shared distractors."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def context_for(ctx_set: dict, command_id: str) -> list[str]:
    from grounder_planner.speech.context import dedupe

    return dedupe([*ctx_set.get("relevant", {}).get(command_id, []), *ctx_set.get("distractors", [])])


# ---------------------------------------------------------------------------------------------
# backends

def make_backend(name: str):
    if name == "parakeet":
        from grounder_planner.speech.backends.parakeet import ParakeetSpeechInput, available

        why = available()
        if why:
            raise SystemExit(f"parakeet unavailable: {why}")
        return ParakeetSpeechInput()
    if name == "whisper":
        from grounder_planner.speech.backends.whisper import WhisperSpeechInput, available

        why = available()
        if why:
            raise SystemExit(f"whisper unavailable: {why}")
        return WhisperSpeechInput()
    raise SystemExit(f"unknown in-process backend {name!r}")


def _utt_row(clip: Clip, u: Utterance, index: int) -> dict:
    return {
        "clip": clip.key, "id": clip.command.id, "index": index, "audio_s": u.audio_s, "end_audio_t": u.end_audio_t,
        "error": u.error, "events": [asdict(e) for e in u.events],
    }


def cmd_worker(args) -> int:
    """One fresh process: load the backend (cold), then transcribe clips in order."""
    commands = load_commands(args.commands)
    clips = load_manifest(args.manifest, commands)
    if args.clips:
        wanted = set(args.clips.split(","))
        clips = [c for c in clips if c.key in wanted]
    if args.limit:
        clips = clips[: args.limit]
    backend = make_backend(args.backend)
    t = time.perf_counter()
    backend.load()
    load_s = time.perf_counter() - t
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(json.dumps({"kind": "load", "backend": backend.name, "load_s": load_s}) + "\n")
        ctx_set = load_context_set(args.context_set) if args.context_set else None
        for i, clip in enumerate(clips):
            u = backend.transcribe_file(clip.path, realtime=not args.no_realtime,
                                        context=context_for(ctx_set, clip.command.id) if ctx_set else None)
            f.write(json.dumps({"kind": "clip", **_utt_row(clip, u, i)}) + "\n")
            f.flush()
        extra = {}
        if hasattr(backend, "gpu_peak_bytes"):
            extra["gpu_peak_bytes"] = backend.gpu_peak_bytes()
        import resource

        f.write(json.dumps({"kind": "summary", "self_maxrss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, **extra}) + "\n")
    return 0


def run_worker(backend: str, args, out: Path, clips: list[str] | None = None, limit: int = 0) -> tuple[list[dict], int]:
    argv = [sys.executable, str(Path(__file__).resolve()), "worker", "--backend", backend, "--manifest", str(args.manifest),
            "--commands", str(args.commands), "--out", str(out)]
    if args.no_realtime:
        argv.append("--no-realtime")
    if args.context_set:
        argv += ["--context-set", str(args.context_set)]
    if clips:
        argv += ["--clips", ",".join(clips)]
    if limit:
        argv += ["--limit", str(limit)]
    proc = subprocess.Popen(argv)
    _, status, rusage = os.wait4(proc.pid, 0)
    proc.returncode = os.waitstatus_to_exitcode(status)
    if proc.returncode != 0:
        raise SystemExit(f"worker failed with {proc.returncode}")
    maxrss = rusage.ru_maxrss if sys.platform == "darwin" else rusage.ru_maxrss * 1024
    rows = [json.loads(l) for l in out.read_text(encoding="utf-8").splitlines() if l.strip()]
    return rows, maxrss


# ---------------------------------------------------------------------------------------------
# Apple via the macOS test VM

VM_DIR = "speech-bench"


def _vm():
    sys.path.insert(0, str(REPO))
    from demo.macapps.vm import VMConfig

    return VMConfig.from_env_or_args()


def _vmssh(vm, *args: str, input_bytes: bytes | None = None, timeout: float = 600.0) -> subprocess.CompletedProcess:
    return subprocess.run([str(REPO / "demo/macapps/vmssh.sh"), "exec", *args], input=input_bytes, capture_output=True,
                          timeout=timeout, env=vm.env(), check=False)


def _tar(paths: list[tuple[Path, str]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for p, arc in paths:
            tar.add(str(p), arcname=arc)
    return buf.getvalue()


def apple_prepare_vm(vm, clips: list[Clip], *, skip_build: bool = False) -> None:
    if skip_build:
        proc = _vmssh(vm, "sh", "-c", f"test -x ~/{VM_DIR}/apple/.build/release/speechcli && ls ~/{VM_DIR}/clips | wc -l")
        if proc.returncode == 0 and int(proc.stdout.decode().strip() or 0) >= len(clips):
            return
    src = HERE / "apple"
    files = [(src / "Package.swift", "apple/Package.swift"), (src / "Sources", "apple/Sources")]
    files += [(c.path, f"clips/{c.key}") for c in clips]
    proc = _vmssh(vm, "sh", "-c", f"rm -rf ~/{VM_DIR} && mkdir -p ~/{VM_DIR} && cd ~/{VM_DIR} && tar xzf - && "
                  "cd apple && swift build -c release 2>&1 | tail -3", input_bytes=_tar(files), timeout=900)
    if proc.returncode != 0 or b"Build complete" not in proc.stdout:
        raise SystemExit(f"speechcli build failed in VM: {proc.stdout.decode()[-1500:]} {proc.stderr.decode()[-500:]}")


_SAMPLER = r"""
peak=0; : > /tmp/speech-rss.txt
( while :; do
    r=$(ps -axo rss=,comm= | awk '/localspeechrecognition|corespeechd|siriinferenced/ {s+=$1} END {print s+0}')
    echo "$r" >> /tmp/speech-rss.txt; sleep 0.25
  done ) &
SP=$!
"""


def apple_run(vm, clips: list[Clip], args, *, kill_service: bool) -> tuple[list[tuple[Clip, Utterance]], dict]:
    from grounder_planner.speech.backends.apple import parse_events

    files = " ".join(shlex.quote(f"clips/{c.key}") for c in clips)
    kill = "killall localspeechrecognition 2>/dev/null; sleep 1; " if kill_service else ""
    realtime = "" if args.no_realtime else "--realtime"
    ctx_arg = ""
    if args.context_set:
        ctx_set = load_context_set(args.context_set)
        cmap = {f"clips/{c.key}": context_for(ctx_set, c.command.id) for c in clips}
        _vmssh(vm, "sh", "-c", f"cat > ~/{VM_DIR}/context-map.json", input_bytes=json.dumps(cmap).encode())
        ctx_arg = "--context-map context-map.json "
    retention = f"--retention {args.apple_retention} " if args.apple_retention != "default" else ""
    script = (f"cd ~/{VM_DIR} && {kill}{_SAMPLER}"
              f"apple/.build/release/speechcli transcribe --module {args.apple_module} {realtime} {ctx_arg}{retention}{files}; rc=$?; "
              "kill $SP 2>/dev/null; "
              "echo \"{\\\"event\\\":\\\"service_rss\\\",\\\"peak_kb\\\":$(sort -n /tmp/speech-rss.txt | tail -1),"
              "\\\"idle_kb\\\":$(head -1 /tmp/speech-rss.txt)}\"; exit $rc")
    proc = _vmssh(vm, "sh", "-c", script, timeout=max(600.0, 20.0 * len(clips)))
    lines = proc.stdout.decode(errors="replace").splitlines()
    utts, summary = parse_events(lines)
    for line in lines:
        if '"service_rss"' in line:
            summary["service_rss"] = json.loads(line)
    summary["returncode"] = proc.returncode
    if proc.returncode != 0:
        summary["stderr"] = proc.stderr.decode(errors="replace")[-1000:]
    return [(c, utts.get(f"clips/{c.key}", Utterance(error="no output"))) for c in clips], summary


_STREAM_SAMPLER = r"""
rm -f /tmp/speech-rss.stop; : > /tmp/speech-rss.txt
while [ ! -f /tmp/speech-rss.stop ]; do
  ps -axo rss=,comm= | awk '/localspeechrecognition|corespeechd|siriinferenced/ {s+=$1} END {print s+0}' >> /tmp/speech-rss.txt
  sleep 0.25
done
echo "{\"event\":\"service_rss\",\"peak_kb\":$(sort -n /tmp/speech-rss.txt | tail -1),\"idle_kb\":$(head -1 /tmp/speech-rss.txt)}"
"""


def apple_stream_run(vm, clips: list[Clip], args, *, kill_service: bool) -> tuple[list[tuple[Clip, Utterance]], dict]:
    """Live path: one persistent ``speechcli stream`` in the VM, audio pushed over ssh in real time.

    Event times are on the host clock, so they include the ssh transport both ways.
    """
    from grounder_planner.speech.backends.apple import AppleSpeechInput

    if kill_service:
        _vmssh(vm, "sh", "-c", "killall localspeechrecognition 2>/dev/null; sleep 1")
    sampler = subprocess.Popen([str(REPO / "demo/macapps/vmssh.sh"), "exec", "sh", "-c", _STREAM_SAMPLER],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=vm.env())
    b = AppleSpeechInput([str(REPO / "demo/macapps/vmssh.sh"), "exec", args.apple_bin or f"{VM_DIR}/apple/.build/release/speechcli"],
                         module=args.apple_module, prepare=args.apple_prepare, retention=args.apple_retention)
    ctx_set = load_context_set(args.context_set) if args.context_set else None
    out: list[tuple[Clip, Utterance]] = []
    summary: dict = {"helper_finals": []}
    try:
        b.load()
        summary["helper_start_s"] = b.helper_start_s
        for c in clips:
            n0 = len(b.helper_events)
            try:
                out.append((c, b.transcribe_file(c.path, realtime=True,
                                                 context=context_for(ctx_set, c.command.id) if ctx_set else None)))
            except Exception as exc:  # keep going; the row records the failure
                out.append((c, Utterance(error=f"{type(exc).__name__}: {exc}")))
                b.close()
            fin = next((e for e in b.helper_events[n0:] if e.get("event") == "final"), {})
            ctx_ev = next((e for e in b.helper_events[n0:] if e.get("event") == "context"), {})
            summary["helper_finals"].append({"final_t": fin.get("t"), "finalize_s": fin.get("finalize_s"),
                                             "rss_bytes": fin.get("rss_bytes"), "context_s": ctx_ev.get("seconds")})
    finally:
        b.close()
        _vmssh(vm, "sh", "-c", "touch /tmp/speech-rss.stop")
        try:
            line = sampler.communicate(timeout=30)[0].decode().strip().splitlines()[-1]
            summary["service_rss"] = json.loads(line)
        except Exception:
            sampler.kill()
    summary.update(b.last_summary)
    summary["prepare_s"] = b.prepare_s
    summary["stderr"] = b.stderr_tail[-1000:]
    return out, summary


def apple_status(vm) -> dict:
    proc = _vmssh(vm, "sh", "-c", f"~/{VM_DIR}/apple/.build/release/speechcli status")
    try:
        return json.loads(proc.stdout.decode().strip().splitlines()[-1])
    except Exception:
        return {"error": proc.stderr.decode()[-300:]}


# ---------------------------------------------------------------------------------------------
# scoring

def stop_detection(u: Utterance) -> float | None:
    for ev in u.events:
        if is_stop_intent(ev.text):
            return ev.t
    return None


def score_clip(clip: Clip, u: Utterance) -> dict:
    samples, rate = read_wav(clip.path)
    _, speech_end = speech_bounds(samples, rate)
    sc = CorpusScore()
    detail = sc.add(clip.command.text, u.text, list(clip.command.critical))
    stop_t = stop_detection(u)
    return {
        "clip": clip.key, "id": clip.command.id, "category": clip.command.category, "voice": clip.voice, "rate": clip.rate,
        "noise_snr_db": clip.noise_snr_db, "source": clip.source, "ref": clip.command.text, "hyp": u.text,
        "wer": detail["wer"], "critical_hits": detail["critical_hits"], "all_critical": detail["all_critical"],
        "edits_ref_words": [sc.edits, sc.ref_words], "audio_s": u.audio_s, "speech_end_s": speech_end,
        "final_latency_s": u.final_latency_s,
        "final_from_speech_end_s": (u.final.t - speech_end) if u.final else None,
        "first_partial_s": u.first_partial_t,
        "first_partial_from_speech_start_s": None,
        "n_partials": len(u.partials), "is_stop": clip.command.stop,
        "stop_detected": stop_t is not None, "stop_delay_from_speech_end_s": (stop_t - speech_end) if stop_t is not None else None,
        "stop_delay_from_audio_end_s": (stop_t - u.end_audio_t) if stop_t is not None else None,
        "error": u.error, "events": [asdict(e) for e in u.events],
    }


def summarize(backend: str, rows: list[dict], *, load_s: float | None, peak_rss: int | None, extra: dict) -> dict:
    sc = CorpusScore()
    for r in rows:
        sc.n += 1
        sc.edits += r["edits_ref_words"][0]
        sc.ref_words += r["edits_ref_words"][1]
        sc.critical_total += len(r["critical_hits"])
        sc.critical_hit += sum(r["critical_hits"])
        sc.utter_all_critical += int(r["all_critical"])
    warm = [r for r in rows if not r.get("cold")]
    cold = [r for r in rows if r.get("cold")]
    lat = [r["final_latency_s"] for r in warm if r["final_latency_s"] is not None]
    lat_se = [r["final_from_speech_end_s"] for r in warm if r["final_from_speech_end_s"] is not None]
    fp = [r["first_partial_s"] for r in warm if r["first_partial_s"] is not None]
    stops = [r for r in rows if r["is_stop"]]
    stop_delays = [r["stop_delay_from_speech_end_s"] for r in stops if r["stop_detected"]]
    false_stops = [r["clip"] for r in rows if not r["is_stop"] and r["stop_detected"]]
    by_cat: dict[str, CorpusScore] = {}
    for r in rows:
        c = by_cat.setdefault(r["category"], CorpusScore())
        c.n += 1
        c.critical_total += len(r["critical_hits"])
        c.critical_hit += sum(r["critical_hits"])
        c.utter_all_critical += int(r["all_critical"])
        c.edits += r["edits_ref_words"][0]
        c.ref_words += r["edits_ref_words"][1]
    noisy = [r for r in rows if r["noise_snr_db"] is not None]
    noisy_crit = sum(sum(r["critical_hits"]) for r in noisy) / max(1, sum(len(r["critical_hits"]) for r in noisy))
    return {
        "kind": "summary", "backend": backend, "clips": len(rows), "errors": sum(1 for r in rows if r["error"]),
        "wer": sc.wer, "critical_accuracy": sc.critical_accuracy, "utterance_all_critical": sc.utterance_critical_rate,
        "critical_accuracy_noisy": noisy_crit,
        "final_latency_p50_s": percentile(lat, 50), "final_latency_p95_s": percentile(lat, 95),
        "final_from_speech_end_p50_s": percentile(lat_se, 50), "final_from_speech_end_p95_s": percentile(lat_se, 95),
        "first_partial_p50_s": percentile(fp, 50), "first_partial_p95_s": percentile(fp, 95),
        "cold_final_latency_s": [r["final_latency_s"] for r in cold], "load_s": load_s,
        "stop_clips": len(stops), "stop_detected": len(stop_delays),
        "stop_delay_p50_s": percentile(stop_delays, 50), "stop_delay_p95_s": percentile(stop_delays, 95),
        "false_stops": false_stops, "peak_rss_bytes": peak_rss,
        "by_category": {k: {"n": v.n, "wer": v.wer, "critical_accuracy": v.critical_accuracy} for k, v in sorted(by_cat.items())},
        "host": {"machine": platform.machine(), "system": platform.platform()}, **extra,
    }


# ---------------------------------------------------------------------------------------------
# commands

def cmd_run(args) -> int:
    commands = load_commands(args.commands)
    clips = load_manifest(args.manifest, commands)
    if args.limit:
        clips = clips[: args.limit]
    by_key = {c.key: c for c in clips}
    args.out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    label = args.label or f"{args.backend}-{stamp}"
    rows: list[dict] = []
    extra: dict = {"manifest": str(args.manifest), "realtime": not args.no_realtime,
                   "context_set": str(args.context_set) if args.context_set else None,
                   "load_avg_start": os.getloadavg()}
    load_s = peak = None
    if args.backend in ("parakeet", "whisper"):
        with tempfile.TemporaryDirectory() as tmp:
            # Cold starts: separate fresh processes, one clip each, so load and first decode are counted.
            cold_lat, cold_load = [], []
            for k in range(args.cold_runs):
                c = clips[(k * 7) % len(clips)]
                out = Path(tmp) / f"cold{k}.jsonl"
                res, _ = run_worker(args.backend, args, out, clips=[c.key])
                cold_load.append(next(r["load_s"] for r in res if r["kind"] == "load"))
                for r in res:
                    if r["kind"] == "clip":
                        cold_lat.append(_row_to_utt(r).final_latency_s)
            extra["cold_load_s"] = cold_load
            extra["cold_first_final_latency_s"] = cold_lat
            out = Path(tmp) / "main.jsonl"
            res, peak = run_worker(args.backend, args, out, limit=args.limit)
            for r in res:
                if r["kind"] == "load":
                    load_s = r["load_s"]
                elif r["kind"] == "clip":
                    row = score_clip(by_key[r["clip"]], _row_to_utt(r))
                    row["cold"] = r["index"] == 0
                    rows.append(row)
                elif r["kind"] == "summary":
                    extra.update({k: v for k, v in r.items() if k != "kind"})
    elif args.backend == "apple":
        if not args.apple_vm:
            raise SystemExit("apple runs only in the macOS test VM here: pass --apple-vm (never on the host desktop)")
        vm = _vm()
        apple_prepare_vm(vm, clips, skip_build=args.apple_skip_build)
        extra["status"] = apple_status(vm)
        batch = args.no_realtime or args.apple_batch
        run = apple_run if batch else apple_stream_run
        extra["apple_path"] = "batch transcribe" if batch else "live stream (stdin over ssh)"
        extra["apple_prepare"] = args.apple_prepare
        extra["apple_retention"] = args.apple_retention
        cold_lat, cold_start, cold_prepare = [], [], []
        for k in range(args.cold_runs):
            c = clips[(k * 7) % len(clips)]
            res, summ = run(vm, [c], args, kill_service=True)
            cold_lat.append(res[0][1].final_latency_s)
            cold_start.append(summ.get("helper_start_s"))
            cold_prepare.append((summ.get("prepare_s") or [None])[0])
        extra["cold_first_final_latency_s"] = cold_lat
        extra["cold_helper_start_s"] = cold_start
        extra["cold_prepare_s"] = cold_prepare
        res, summ = run(vm, clips, args, kill_service=False)
        helper = summ.get("helper_finals") or []
        for i, (c, u) in enumerate(res):
            row = score_clip(c, u)
            row["cold"] = i == 0
            if i < len(helper):
                row["helper"] = helper[i]
            rows.append(row)
        extra["helper_start_s"] = summ.get("helper_start_s")
        prep = [p for p in (summ.get("prepare_s") or []) if p is not None]
        if prep:
            extra["prepare_first_s"] = prep[0]
            extra["prepare_rewarm_p50_s"] = percentile(prep[1:], 50) if len(prep) > 1 else None
        peak = summ.get("peak_rss_bytes")
        extra["apple_module"] = summ.get("module")
        extra["helper_peak_rss_bytes"] = peak
        svc = summ.get("service_rss") or {}
        extra["service_peak_rss_bytes"] = (svc.get("peak_kb") or 0) * 1024
        extra["service_idle_rss_bytes"] = (svc.get("idle_kb") or 0) * 1024
        extra["vm_returncode"] = summ.get("returncode")
        if summ.get("stderr") and any(r["error"] for r in rows):
            extra["vm_stderr"] = summ["stderr"]
        peak = (peak or 0) + extra["service_peak_rss_bytes"]
        extra["host"] = "macOS test VM"
    else:
        raise SystemExit(f"unknown backend {args.backend}")
    extra["load_avg_end"] = os.getloadavg()
    if args.context_set:
        ctx_set = load_context_set(args.context_set)
        for r in rows:
            r["context"] = context_for(ctx_set, r["id"])
    summary = summarize(args.backend, rows, load_s=load_s, peak_rss=peak, extra=extra)
    out_file = args.out_dir / f"{label}.jsonl"
    with out_file.open("w", encoding="utf-8") as f:
        f.write(json.dumps(summary) + "\n")
        for r in rows:
            f.write(json.dumps(r) + "\n")
    print(json.dumps({k: v for k, v in summary.items() if k not in ("by_category",)}, indent=1))
    print(f"wrote {out_file}")
    return 0


def _row_to_utt(r: dict) -> Utterance:
    return Utterance(events=[TranscriptEvent(**e) for e in r["events"]], audio_s=r["audio_s"], end_audio_t=r["end_audio_t"], error=r["error"])


def cmd_rescore(args) -> int:
    """Re-score stored transcripts with the current scorer (no audio is re-run)."""
    for p in args.results:
        lines = Path(p).read_text(encoding="utf-8").splitlines()
        old = json.loads(lines[0])
        rows = [json.loads(l) for l in lines[1:] if l.strip()]
        commands = load_commands(args.commands)
        for r in rows:
            cmd = commands.get(r["id"])
            crit = list(cmd.critical) if cmd else []
            sc = CorpusScore()
            d = sc.add(r["ref"], r["hyp"], crit)
            r.update(wer=d["wer"], critical_hits=d["critical_hits"], all_critical=d["all_critical"],
                     edits_ref_words=[sc.edits, sc.ref_words])
            u = _row_to_utt({"events": r["events"], "audio_s": r["audio_s"], "end_audio_t": 0.0, "error": r["error"]})
            st = stop_detection(u)
            r["stop_detected"] = st is not None
            r["stop_delay_from_speech_end_s"] = (st - r["speech_end_s"]) if st is not None else None
        keep = {k: v for k, v in old.items() if k not in summarize(old["backend"], rows, load_s=None, peak_rss=None, extra={})
                or k in ("load_s", "peak_rss_bytes")}
        new = summarize(old["backend"], rows, load_s=old.get("load_s"), peak_rss=old.get("peak_rss_bytes"), extra=keep)
        new["rescored"] = True
        Path(p).write_text("".join(json.dumps(x) + "\n" for x in [new, *rows]), encoding="utf-8")
        print(f"rescored {p}: critical {old['critical_accuracy']:.3f} -> {new['critical_accuracy']:.3f}, wer {old['wer']:.3f} -> {new['wer']:.3f}")
    return 0


def cmd_stop_ack(args) -> int:
    """Stop-event -> acknowledgement latency while a pure-Python "generation" thread spins.

    The event is written to a pipe by the main thread; a listener thread (the key handler or the
    speech thread) blocks on the pipe and calls the controller. So the measurement includes the
    wake-up and the GIL hand-off from the busy generation thread, not just a function call.
    """
    if args.switch_interval:
        sys.setswitchinterval(args.switch_interval)
    stop_spin = threading.Event()

    def generation():
        while not stop_spin.is_set():  # a planner step that never sleeps or releases the GIL voluntarily
            sum(i * i for i in range(2000))

    gens = [threading.Thread(target=generation, daemon=True) for _ in range(args.busy_threads)]
    for g in gens:
        g.start()
    results: dict[str, list[float]] = {"key": [], "speech": []}
    for source in ("key", "speech"):
        for _ in range(args.trials):
            r, w = os.pipe()
            ctl = StopController(on_ack=lambda src: None)
            sent = [0.0]

            def listener():
                os.read(r, 1)
                if source == "key":
                    ctl.key_event(sent[0])  # trigger time = when the OS delivered the event
                else:
                    ctl.observe_partial("wait, stop", t=sent[0])

            th = threading.Thread(target=listener)
            th.start()
            time.sleep(0.001)
            sent[0] = time.perf_counter()
            os.write(w, b"x")
            th.join()
            os.close(r); os.close(w)
            results[source].append(ctl.event.ack_t - sent[0])
    stop_spin.set()
    for g in gens:
        g.join()
    res = {"kind": "stop_ack", "trials": args.trials, "busy_threads": args.busy_threads,
           "switch_interval_s": sys.getswitchinterval()}
    for k, v in results.items():
        res.update({f"{k}_ack_p50_ms": 1000 * statistics.median(v), f"{k}_ack_p95_ms": 1000 * percentile(v, 95),
                    f"{k}_ack_max_ms": 1000 * max(v)})
    print(json.dumps(res, indent=1))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(res) + "\n", encoding="utf-8")
    return 0


def _read_rows(p) -> tuple[dict, list[dict]]:
    lines = Path(p).read_text(encoding="utf-8").splitlines()
    return json.loads(lines[0]), [json.loads(l) for l in lines[1:] if l.strip()]


def _contains_seq(hay: list[str], needle: list[str]) -> bool:
    return any(hay[i:i + len(needle)] == needle for i in range(len(hay) - len(needle) + 1))


_DECOY_POOL = (
    "invoice report review budget draft final notes meeting photo team summary plan project hosting posting domain "
    "receipt contract lease tax travel itinerary screenshot scan backup archive export data sheet slides deck agenda "
    "minutes expenses estimate letter memo proposal schedule roster ledger statement order quote ticket timer "
    "settings displays reminders preview finder safari numbers pages keynote notes mail music photos maps calendar "
    "messages contacts terminal editor viewer player"
).split()


def decoys_for(names: list[str], phrases: list[str]) -> list[str]:
    """Near-miss decoys: each name or phrase with one whole word swapped for the most similar pool
    word that is still a different word (not ``_close``). A correct resolver never picks one."""
    import re as _re

    from grounder_planner.speech.resolve import _close, _sim

    out = []
    for name in names + phrases:
        words = _re.findall(r"[A-Za-z]+|\d+|[^A-Za-z\d]+", name)
        for k, w in enumerate(words):
            lw = w.lower()
            if not w.isalpha() or len(w) < 3 or lw in ("the", "and", "dot", "pdf", "docx", "xlsx", "txt", "jpg"):
                continue
            pool = [x for x in _DECOY_POOL if x != lw and not _close(lw, x)]
            if not pool:
                continue
            best = max(pool, key=lambda x: (_sim(lw, x), x))
            rep = best.capitalize() if w[:1].isupper() else best
            out.append("".join(words[:k] + [rep] + words[k + 1:]))
    seen, uniq = set(), []
    for d in out:
        if d.lower() not in seen and d.lower() not in {n.lower() for n in names}:
            seen.add(d.lower())
            uniq.append(d)
    return uniq


def cmd_resolve(args) -> int:
    """Post-recognition name repair on stored transcripts: critical words before/after, wrong resolutions.

    Candidates for each clip are its context strings (the row's ``context``, else ``--context-set``).
    A resolution is wrong when the name it substitutes is not what was said (not in the reference),
    or when it turns a correct critical word into a wrong one.
    """
    from grounder_planner.speech.resolve import repair_extensions, resolve_entities
    from grounder_planner.speech.scoring import critical_hits, normalize

    ctx_set = load_context_set(args.context_set)
    commands = load_commands(args.commands)
    out = []
    for p in args.results:
        head, rows = _read_rows(p)
        tot = before = after = 0
        resolved = ambiguous = wrong = fixed_words = broken_words = insertions = 0
        after_ext = ext_fixed = ext_broken = 0
        n_decoys = decoy_wrong = 0
        details = []
        for r in rows:
            cmd = commands[r["id"]]
            crit = list(cmd.critical)
            cands = list(r.get("context") or context_for(ctx_set, r["id"]))
            decoys: set[str] = set()
            if args.decoys:
                rel = ctx_set.get("relevant", {}).get(r["id"], [])
                ds = decoys_for(rel, [c for c in crit if " " in c or len(c) > 3])
                decoys = {d.lower() for d in ds}
                n_decoys += len(ds)
                cands += ds
            ext = repair_extensions(r["hyp"])
            res = resolve_entities(ext, cands, protect_new_names=not args.no_protect_new_names)
            h0, hx, h1 = critical_hits(crit, r["hyp"]), critical_hits(crit, ext), critical_hits(crit, res.text)
            tot += len(crit); before += sum(h0); after += sum(h1); after_ext += sum(hx)
            ext_fixed += sum(1 for a, b in zip(h0, hx) if not a and b)
            ext_broken += sum(1 for a, b in zip(h0, hx) if a and not b)
            if ext != r["hyp"]:
                details.append({"clip": r["clip"], "status": "extension", "hyp": r["hyp"], "text": ext})
            fixed_words += sum(1 for a, b in zip(h0, h1) if not a and b)
            broken_words += sum(1 for a, b in zip(h0, h1) if a and not b)
            ref = normalize(cmd.text)
            hyp_n = normalize(r["hyp"])
            for c in (r.get("context") or []):  # names the recognizer wrote out that the speaker never said
                cn = normalize(c)
                if cn and _contains_seq(hyp_n, cn) and not _contains_seq(ref, cn):
                    insertions += 1
                    details.append({"clip": r["clip"], "status": "context-insertion", "hyp": r["hyp"], "name": c})
            for m in res.matches:
                if m.status == "ambiguous":
                    ambiguous += 1
                    details.append({"clip": r["clip"], "status": "ambiguous", "hyp": r["hyp"], "alternatives": m.alternatives})
                elif m.status == "resolved":
                    resolved += 1
                    form = normalize(m.form)
                    ok = any(ref[i:i + len(form)] == form for i in range(len(ref) - len(form) + 1))
                    bad = not ok or any(a and not b for a, b in zip(h0, h1))
                    wrong += int(bad)
                    decoy_wrong += int(m.candidate.lower() in decoys)
                    details.append({"clip": r["clip"], "status": "wrong" if bad else "resolved", "hyp": r["hyp"], "text": res.text,
                                    "candidate": m.candidate, "score": m.score})
        res_row = {"file": Path(p).name, "backend": head.get("backend"), "context_set": head.get("context_set"),
                   "critical_total": tot, "critical_before": before, "critical_after_extensions": after_ext,
                   "critical_after": after, "extension_fixed": ext_fixed, "extension_broken": ext_broken,
                   "misses_before": tot - before, "misses_after": tot - after, "fixed_words": fixed_words,
                   "broken_words": broken_words, "resolutions": resolved, "wrong_resolutions": wrong, "ambiguous": ambiguous,
                   "context_insertions": insertions, "decoys": n_decoys, "decoy_resolutions": decoy_wrong,
                   "details": details}
        out.append(res_row)
        print(f"{Path(p).name}: critical {before}/{tot} -> extensions {after_ext} -> names {after}/{tot} "
              f"({100 * before / tot:.1f}% -> {100 * after / tot:.1f}%), extension fixed {ext_fixed} broken {ext_broken}, "
              f"fixed {fixed_words}, broken {broken_words}, resolutions {resolved} (wrong {wrong}), ambiguous {ambiguous}, "
              f"context insertions {insertions}" + (f", decoys {n_decoys} (resolved to a decoy: {decoy_wrong})" if args.decoys else ""))
        for d in details:
            print("   ", json.dumps(d))
    if args.out:
        args.out.write_text("".join(json.dumps(o) + "\n" for o in out), encoding="utf-8")
    return 0


def cmd_stops(args) -> int:
    """Replay stored partials through the spoken-stop hold for each setting (no audio is re-run).

    Release (push-to-talk end) is the clip end, ``end_audio_t``. Delay from intent is fire time minus
    the first partial that read as a stop: 0 for the immediate default.
    """
    from grounder_planner.speech.base import simulate_spoken_stop

    holds = []
    for h in args.hold_ms.split(","):  # "300" holds every first stop partial; "300b" only a lone "Stop."
        holds.append((float(h.rstrip("b")) / 1000, h.endswith("b")))
    res = []
    for p in args.results:
        head, rows = _read_rows(p)
        for hold, bare in holds:
            caught, false, delays, from_intent, reasons = 0, [], [], [], {}
            n_stop = sum(1 for r in rows if r["is_stop"])
            for r in rows:
                evs = [TranscriptEvent(**e) for e in r["events"]]
                release = r.get("end_audio_t")
                if release is None:  # older rows: audio end relative to the first chunk
                    release = r.get("audio_s")
                got = simulate_spoken_stop(evs, release, hold, bare_only=bare)
                if got is None:
                    continue
                fire_t, first_t, why = got
                if r["is_stop"]:
                    caught += 1
                    delays.append(fire_t - r["speech_end_s"])
                    from_intent.append(fire_t - first_t)
                    reasons[why] = reasons.get(why, 0) + 1
                else:
                    false.append(r["clip"])
            row = {"file": Path(p).name, "backend": head.get("backend"), "hold_ms": round(hold * 1000), "bare_only": bare,
                   "stop_clips": n_stop,
                   "caught": caught, "false_stops": len(false), "false_clips": false,
                   "delay_from_speech_end_p50_s": percentile(delays, 50), "delay_from_speech_end_p95_s": percentile(delays, 95),
                   "added_from_intent_p50_ms": 1000 * (percentile(from_intent, 50) or 0),
                   "added_from_intent_p95_ms": 1000 * (percentile(from_intent, 95) or 0),
                   "added_from_intent_max_ms": 1000 * max(from_intent or [0]),
                   "over_100ms_from_intent": sum(1 for d in from_intent if d > 0.1), "fired_by": reasons}
            res.append(row)
            print(json.dumps(row))
    if args.out:
        args.out.write_text("".join(json.dumps(o) + "\n" for o in res), encoding="utf-8")
    return 0


def _fmt(v, unit="", scale=1.0, digits=2):
    if v is None:
        return "—"
    return f"{v * scale:.{digits}f}{unit}"


def cmd_table(args) -> int:
    sums = []
    for p in args.results:
        first = Path(p).read_text(encoding="utf-8").splitlines()[0]
        s = json.loads(first)
        s["_file"] = Path(p).name
        sums.append(s)
    print("| Backend | Clips | WER | Critical words | All critical | Final latency p50 / p95 | First partial p50 | "
          "Stop detected | Stop delay p50 / p95 | False stops | Cold start | Peak RSS |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for s in sums:
        cold = s.get("cold_first_final_latency_s") or []
        cold_load = s.get("cold_load_s") or []
        cold_txt = ""
        if cold_load:
            cold_txt = f"load {statistics.median(cold_load):.2f} s + final {statistics.median([c for c in cold if c is not None]):.2f} s"
        elif cold:
            vals = [c for c in cold if c is not None]
            cold_txt = f"final {statistics.median(vals):.2f} s" if vals else "—"
        name = s["backend"] + (f" ({s.get('apple_module')})" if s.get("apple_module") else "")
        print(f"| {name} | {s['clips']} | {_fmt(s['wer'], '%', 100, 1)} | {_fmt(s['critical_accuracy'], '%', 100, 1)} | "
              f"{_fmt(s['utterance_all_critical'], '%', 100, 1)} | {_fmt(s['final_latency_p50_s'], ' s')} / {_fmt(s['final_latency_p95_s'], ' s')} | "
              f"{_fmt(s['first_partial_p50_s'], ' s')} | {s['stop_detected']}/{s['stop_clips']} | "
              f"{_fmt(s['stop_delay_p50_s'], ' s')} / {_fmt(s['stop_delay_p95_s'], ' s')} | {len(s['false_stops'])} | {cold_txt or '—'} | "
              f"{_fmt(s['peak_rss_bytes'], ' GB', 1 / 1024**3, 2)} |")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "worker"):
        p = sub.add_parser(name)
        p.add_argument("--backend", required=True, choices=["parakeet", "whisper", "apple"])
        p.add_argument("--manifest", type=Path, required=True)
        p.add_argument("--commands", type=Path, default=HERE / "commands.jsonl")
        p.add_argument("--limit", type=int, default=0)
        p.add_argument("--no-realtime", action="store_true", help="feed audio as fast as possible (latencies are then meaningless)")
        p.add_argument("--context-set", type=Path, default=None,
                       help="speech/context.json: pass each command's names plus distractors as context")
        if name == "run":
            p.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
            p.add_argument("--label", default="")
            p.add_argument("--cold-runs", type=int, default=3)
            p.add_argument("--apple-vm", action="store_true")
            p.add_argument("--apple-module", default="auto", choices=["auto", "speech", "dictation", "sf"])
            p.add_argument("--apple-prepare", default="after-final", choices=["after-final", "at-begin"])
            p.add_argument("--apple-retention", default="default", choices=["default", "whileInUse", "lingering", "processLifetime"])
            p.add_argument("--apple-skip-build", action="store_true", help="reuse the speechcli build and clips already in the VM")
            p.add_argument("--apple-bin", default="", help="helper path in the VM, relative to home (default: the fresh build)")
            p.add_argument("--apple-batch", action="store_true", help="batch `transcribe --realtime` path instead of the live stream")
        else:
            p.add_argument("--out", type=Path, required=True)
            p.add_argument("--clips", default="")
    p = sub.add_parser("stop-ack")
    p.add_argument("--trials", type=int, default=300)
    p.add_argument("--busy-threads", type=int, default=1)
    p.add_argument("--switch-interval", type=float, default=0.0, help="sys.setswitchinterval for the run (default: Python's 5 ms)")
    p.add_argument("--out", type=Path)
    p = sub.add_parser("rescore")
    p.add_argument("results", nargs="+")
    p.add_argument("--commands", type=Path, default=HERE / "commands.jsonl")
    p = sub.add_parser("resolve")
    p.add_argument("results", nargs="+")
    p.add_argument("--context-set", type=Path, default=HERE / "context.json")
    p.add_argument("--commands", type=Path, default=HERE / "commands.jsonl")
    p.add_argument("--no-protect-new-names", action="store_true", help="also resolve inside 'rename ... to X' (to test alignment alone)")
    p.add_argument("--decoys", action="store_true", help="add near-miss decoys (one whole word swapped) to each clip's candidates")
    p.add_argument("--out", type=Path)
    p = sub.add_parser("stops")
    p.add_argument("results", nargs="+")
    p.add_argument("--hold-ms", default="0,150,300,150b,300b")
    p.add_argument("--out", type=Path)
    p = sub.add_parser("table")
    p.add_argument("results", nargs="+")
    args = ap.parse_args(argv)
    return {"run": cmd_run, "worker": cmd_worker, "stop-ack": cmd_stop_ack, "table": cmd_table, "rescore": cmd_rescore,
            "resolve": cmd_resolve, "stops": cmd_stops}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
