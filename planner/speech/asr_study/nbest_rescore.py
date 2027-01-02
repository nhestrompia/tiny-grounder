"""Rescore TinyASR's beam n-best with what the agent knows: on-screen names and the step grammar.

    python speech/asr_study/nbest_rescore.py --manifest M --in tiny-nbest.jsonl --names-weight A --grammar-weight B > out.jsonl
    python speech/asr_study/nbest_rescore.py --manifest DEV --in dev-nbest.jsonl --grid   # pick A, B on dev clips only

The runner (with the n-best patch, ``TINYASR_NBEST=1``) writes ``nbest: [[text, logp], ...]`` per clip, best
first. Each hypothesis gets

    score = (logp - logp_best) + A * names + B * grammar

``names`` is the share of the hypothesis' words covered by on-screen names the resolver matches (exact or
resolved, after ``repair_extensions``). ``grammar`` is 1 when ``assistant.steps.compile_request`` accepts the
cleaned text. Both are 0..1, so A and B are in log-probability units. Zero extra model memory.
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "src"))
from score import load_manifest, score_file  # noqa: E402

from grounder_planner.assistant.cleanup import clean  # noqa: E402
from grounder_planner.assistant.steps import compile_request  # noqa: E402
from grounder_planner.speech.resolve import repair_extensions, resolve_entities  # noqa: E402


def features(text: str, context: list[str], platform: str = "macos") -> tuple[float, float, str]:
    fixed = repair_extensions(text)
    r = resolve_entities(fixed, context, protect_new_names=True)
    n_words = max(1, len(fixed.split()))
    covered = sum(len(m.span.split()) for m in r.matches if m.status in ("exact", "resolved"))
    names = min(1.0, covered / n_words)
    final = clean(r.text)
    try:
        ok = 1.0 if final and compile_request(final, platform) is not None else 0.0
    except Exception:  # a grammar error is "not covered"
        ok = 0.0
    return names, ok, text


def choose(row: dict, clip: dict, a: float, b: float, cache: dict) -> str:
    nb = row.get("nbest") or []
    if len(nb) < 2 or clip.get("set") == "libri":
        return row["text"]
    best_lp = nb[0][1]
    ctx = clip.get("context", [])
    best, best_s = row["text"], None
    for text, lp in nb:
        key = (row["clip"], text)
        f = cache.get(key)
        if f is None:
            f = cache[key] = features(text, ctx)
        s = (lp - best_lp) + a * f[0] + b * f[1]
        if best_s is None or s > best_s:
            best, best_s = (row["text"] if text == nb[0][0] else text), s
    return best


def load(path: Path) -> tuple[list[str], list[dict]]:
    meta, rows = [], []
    for line in path.read_text().splitlines():
        r = json.loads(line)
        (rows if "clip" in r else meta).append(r if "clip" in r else line)
    return meta, rows


def write(meta, rows, clips, a, b, cache, out):
    for m in meta:
        print(m, file=out)
    for r in rows:
        c = clips.get(r["clip"], {})
        o = {k: v for k, v in r.items() if k != "nbest"}
        o["text"] = choose(r, c, a, b, cache)
        print(json.dumps(o), file=out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", type=Path, action="append", required=True)
    ap.add_argument("--in", dest="inp", type=Path, required=True)
    ap.add_argument("--names-weight", type=float, default=2.0)
    ap.add_argument("--grammar-weight", type=float, default=1.0)
    ap.add_argument("--grid", action="store_true", help="print e2e critical for a weight grid (use on dev clips)")
    a = ap.parse_args(argv)
    clips = {}
    for m in a.manifest:
        clips.update(load_manifest(m))
    meta, rows = load(a.inp)
    cache: dict = {}
    if not a.grid:
        write(meta, rows, clips, a.names_weight, a.grammar_weight, cache, sys.stdout)
        return 0
    tmp = a.inp.with_suffix(".grid.jsonl")
    for wa, wb in itertools.product([0.0, 1.0, 2.0, 4.0, 8.0, 16.0], [0.0, 1.0, 2.0, 4.0, 8.0]):
        with tmp.open("w") as f:
            write(meta, rows, clips, wa, wb, cache, f)
        o = score_file(tmp, clips)
        g = o["groups"]["all"]
        print(f"A {wa:3.1f} B {wb:3.1f}  crit {g['critical']:.2f} allc {g['all_critical']:.2f} "
              f"e2e {g['e2e_critical']:.2f}/{g['e2e_all_critical']:.2f} wrongres {g['wrong_resolutions']}")
    tmp.unlink()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
