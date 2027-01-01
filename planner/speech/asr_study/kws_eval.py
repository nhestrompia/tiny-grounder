"""Always-on interrupt-word spotter check: sherpa-onnx open-vocabulary KWS (zipformer, gigaspeech 3.3M, Apache-2.0)
against keyword matching on full-ASR transcripts.

    python speech/asr_study/kws_eval.py --model-dir KWS --manifest test.jsonl --manifest libri.jsonl \
        [--threshold 0.25] [--score 1.5] [--asr out/parakeet-v3-int8.jsonl ...]

Positives are the test set's ``stop`` category (interrupts: "Stop", "Wait, stop", "Never mind", "Abort", ...).
Negatives are every other command clip, split into *hard* ones that contain an interrupt word in a non-interrupt
sense ("Stop the timer at 10 minutes", "Open the bus stop photo", "Cancel the alarm ...") and the rest, plus
LibriSpeech read speech (false alarms per hour; Libri clips whose text has a keyword are reported apart).
``first_s`` is when the spotter fired, measured from the end of the clip (negative = before the clip ended).
"""
from __future__ import annotations

import argparse
import json
import re
import resource
import time
from pathlib import Path

import numpy as np
import soundfile as sf

KEYWORDS = ["stop", "cancel", "abort", "pause", "wait", "never mind", "hold on"]
KW_RE = re.compile(r"\b(" + "|".join(k.replace(" ", r"\s*") for k in KEYWORDS) + r")\b", re.I)


def load(manifests):
    rows = []
    for m in manifests:
        base = Path(m).parent
        for line in open(m):
            r = json.loads(line)
            r["path"] = base / r["clip"]
            rows.append(r)
    return rows


def kind(r) -> str:
    if r.get("set") == "libri":
        return "libri-kw" if KW_RE.search(r["text"]) else "libri"
    if r.get("category") == "stop":
        return "pos"
    return "hard" if KW_RE.search(r["text"]) else "neg"


def keywords_file(model_dir: Path, out: Path, boost: float, thr: float) -> Path:
    import sentencepiece as spm

    sp = spm.SentencePieceProcessor(model_file=str(model_dir / "bpe.model"))
    lines = []
    for k in KEYWORDS:
        toks = " ".join(sp.encode(k.upper(), out_type=str))
        lines.append(f"{toks} :{boost} #{thr} @{k.upper().replace(' ', '_')}")
    out.write_text("\n".join(lines) + "\n")
    return out


def run_kws(a, rows):
    import sherpa_onnx

    d = Path(a.model_dir)
    pick = lambda pat: str(sorted(d.glob(pat))[0])  # noqa: E731
    kwf = keywords_file(d, Path(a.scratch) / f"kw-{a.score}-{a.threshold}.txt", a.score, a.threshold)
    t0 = time.time()
    kws = sherpa_onnx.KeywordSpotter(tokens=str(d / "tokens.txt"), encoder=pick("encoder-*.int8.onnx"),
                                     decoder=pick("decoder-*.onnx"), joiner=pick("joiner-*.int8.onnx"),
                                     keywords_file=str(kwf), num_threads=a.threads, max_active_paths=4,
                                     keywords_score=a.score, keywords_threshold=a.threshold,
                                     num_trailing_blanks=1)
    load_s = time.time() - t0
    out = {}
    proc_s = 0.0
    audio_s = 0.0
    hop = 1600  # 100 ms pushes, as a live mic would deliver them
    for r in rows:
        x, sr = sf.read(r["path"], dtype="float32")
        x = np.concatenate([x, np.zeros(int(0.3 * sr), np.float32)])
        s = kws.create_stream()
        hits = []
        t1 = time.time()
        for i in range(0, len(x), hop):
            s.accept_waveform(sr, x[i:i + hop])
            while kws.is_ready(s):
                kws.decode_stream(s)
                k = kws.get_result(s)
                if k:
                    hits.append((k, (i + hop) / sr - (len(x) / sr - 0.3)))
                    kws.reset_stream(s)
        proc_s += time.time() - t1
        audio_s += len(x) / sr
        out[r["clip"]] = hits
    meta = {"load_s": round(load_s, 2), "rtf": round(proc_s / audio_s, 4),
            "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20, 1)}
    return out, meta


def report(name, fired, rows, first=None):
    libri_h = sum(r["audio_s"] for r in rows if kind(r) == "libri") / 3600
    by = {}
    for r in rows:
        by.setdefault(kind(r), []).append(int(bool(fired.get(r["clip"]))))
    g = lambda k: (sum(by.get(k, [])), len(by.get(k, [])))  # noqa: E731
    p, n, h, li, lk = g("pos"), g("neg"), g("hard"), g("libri"), g("libri-kw")
    s = (f"{name:34s} recall {p[0]}/{p[1]} = {100 * p[0] / max(p[1], 1):.1f}% | false fire: commands {n[0]}/{n[1]}"
         f", hard {h[0]}/{h[1]}, libri {li[0]}/{li[1]} ({li[0] / max(libri_h, 1e-9):.1f}/h), libri-with-word "
         f"{lk[0]}/{lk[1]}")
    if first:
        v = sorted(first)
        s += f" | fired at p50 {np.percentile(v, 50):+.2f}s p95 {np.percentile(v, 95):+.2f}s vs clip end"
    print(s)
    return p, n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model-dir")
    ap.add_argument("--manifest", action="append", required=True)
    ap.add_argument("--threshold", type=float, action="append")
    ap.add_argument("--score", type=float, default=1.5)
    ap.add_argument("--threads", type=int, default=1)
    ap.add_argument("--scratch", default=".")
    ap.add_argument("--asr", action="append", default=[])
    ap.add_argument("--misses", action="store_true")
    ap.add_argument("--confirm", action="append", default=[],
                    help="ASR output: two-stage check, KWS pauses at once and this transcript confirms (OR)")
    a = ap.parse_args(argv)
    rows = load(a.manifest)
    for p in a.asr:
        txt = {r["clip"]: r["text"] for r in map(json.loads, open(p)) if "clip" in r}
        fired = {k: bool(KW_RE.search(v)) for k, v in txt.items()}
        report(f"asr-text:{Path(p).stem}", fired, [r for r in rows if r["clip"] in txt])
    if a.model_dir:
        for thr in a.threshold or [0.25]:
            a.threshold = thr
            out, meta = run_kws(a, rows)
            first = [h[0][1] for c, h in out.items() if h and kind(next(r for r in rows if r["clip"] == c)) == "pos"]
            report(f"kws score {a.score} thr {thr}", out, rows, first)
            print("   ", meta)
            for p in a.confirm:
                txt = {r["clip"]: r["text"] for r in map(json.loads, open(p)) if "clip" in r}
                both = {c: bool(out.get(c)) or bool(KW_RE.search(txt.get(c, ""))) for c in out}
                report(f"  kws OR text:{Path(p).stem}", both, rows)
            if a.misses:
                for r in rows:
                    k = kind(r)
                    if (k == "pos" and not out[r["clip"]]) or (k in ("neg", "libri") and out[r["clip"]]):
                        print("    ", k, r["clip"], "|", r["text"][:60], "=>", out[r["clip"]])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
