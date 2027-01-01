"""The study's held-out clips through the agent's TinyASR backend (speech/backends/tinyasr.py), not the study runner.

    python speech/asr_study/agent_eval.py --manifest R/test/manifest.jsonl --ctx R/ctx-screen.tsv --out OUT.jsonl \
        [--mode turn|span] [--pad-ms 300] [--interrupts] [--extra-pack en-es-it-pt] [--realtime]

Writes one row per clip in the format ``score.py`` reads (``clip``, ``text``, ``decode_s``, ``audio_s``, ``final_s``)
plus a ``_meta`` line (load time, helper peak RSS). ``final_s`` is wall time from the end of the clip's audio (the
``finish_turn`` call, before the pad) to the final text arriving in Python.

``--interrupts``: the always-on listener session runs beside the turn on the same audio (``feed`` reaches both), one
listener span per clip; its text goes to OUT.listener.jsonl (for ``kws_eval.py --asr``) and its hits to the row.
``--mode span``: ``transcribe()`` (the listening engine's one-call path) instead of start/feed/finish.
``--realtime``: feed at real-time speed (slow: the clips are ~25 min); the default pushes 0.64 s chunks at once, as
the study's streaming runs did.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "src"))

from grounder_planner.speech.audio import read_wav  # noqa: E402
from grounder_planner.speech.backends.tinyasr import FEED_SAMPLES, TinyASRSpeechInput  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", type=Path, required=True)
    ap.add_argument("--ctx", type=Path, help="clip<TAB>p1|p2|... (make_ctx.py); none: no context")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--mode", choices=("turn", "span"), default="turn")
    ap.add_argument("--pad-ms", type=int, default=300)
    ap.add_argument("--interrupts", action="store_true")
    ap.add_argument("--extra-pack", default="")
    ap.add_argument("--realtime", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--lead-ms", type=int, default=None, help="silence before each session (default: the backend's)")
    ap.add_argument("--no-short", action="store_true", help="no short-command context or short-turn picks")
    a = ap.parse_args(argv)
    import numpy as np

    rows = [json.loads(line) for line in a.manifest.read_text().splitlines() if line.strip()]
    if a.limit:
        rows = rows[: a.limit]
    ctx: dict[str, list[str]] = {}
    if a.ctx:
        for line in a.ctx.read_text().splitlines():
            if "\t" in line:
                clip, phrases = line.split("\t", 1)
                ctx[clip] = [p for p in phrases.split("|") if p]
    from grounder_planner.speech.backends.tinyasr import LEAD_MS, SHORT_COMMANDS

    asr = TinyASRSpeechInput(pad_ms=a.pad_ms, extra_pack=a.extra_pack,
                             lead_ms=LEAD_MS if a.lead_ms is None else a.lead_ms,
                             short_commands=() if a.no_short else SHORT_COMMANDS)
    asr.load()
    assert asr.helper is not None
    meta = {"load_s": round(asr.load_s or 0, 4), "rss_after_load": asr.helper.ready.get("peak_rss"), "mode": a.mode,
            "pad_ms": a.pad_ms, "interrupts": a.interrupts, "extra_pack": a.extra_pack, "realtime": a.realtime,
            "context_score": asr.context_score, "interrupt_score": asr.interrupt_score}
    out = a.out.open("w")
    lst = a.out.with_suffix(".listener.jsonl").open("w") if a.interrupts else None
    out.write(json.dumps({"_meta": meta}) + "\n")
    for r in rows:
        samples, rate = read_wav(a.manifest.parent / r["clip"])
        x = np.asarray(samples, dtype=np.float32)
        names = ctx.get(r["clip"], [])
        row: dict = {"clip": r["clip"], "audio_s": round(len(x) / rate, 3)}
        t1 = time.perf_counter()
        if a.mode == "span":
            row["text"] = asr.transcribe(x, context=names)
            row["decode_s"] = round(time.perf_counter() - t1, 4)
        else:
            if a.interrupts:
                asr.start_interrupts()
            asr.start_turn(names)
            for i in range(0, len(x), FEED_SAMPLES):
                chunk = x[i:i + FEED_SAMPLES]
                asr.feed(chunk)
                if a.realtime:
                    time.sleep(len(chunk) / rate)
            if not a.realtime:
                asr.drain()  # pushed faster than real time: let the decoder catch up, as it would live
            tf = time.perf_counter()
            utt = asr.finish_turn()
            row["final_s"] = round(time.perf_counter() - tf, 4)
            row["decode_s"] = round(time.perf_counter() - t1, 4)
            row["text"] = utt.text
            row["partials"] = len(utt.partials)
            if a.interrupts:
                fired = asr.stop_interrupts()
                row["interrupts"] = [{"word": h.word, "stage": h.stage, "audio_s": h.audio_s} for h in fired]
                assert lst is not None
                lst.write(json.dumps({"clip": r["clip"], "text": asr.listener_text, "fired": row["interrupts"],
                                      "hits": [{"word": h.word, "stage": h.stage, "audio_s": h.audio_s} for h in asr.hits]}) + "\n")
        out.write(json.dumps(row, ensure_ascii=False) + "\n")
        out.flush()
    out.write(json.dumps({"_meta": {**meta, "peak_rss": asr.peak_rss()}}) + "\n")
    asr.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
