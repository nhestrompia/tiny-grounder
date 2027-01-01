"""Two-recognizer combination: one model's final transcript, with on-screen names taken from a biased second model.

    python speech/asr_study/combine.py --manifest M --base PARAKEET.jsonl --names TINY_BIASED.jsonl > combined.jsonl

The base transcript (e.g. Parakeet, no biasing) is kept, except where the name model (e.g. TinyASR with the clip's
on-screen names as context phrases) wrote an on-screen name that the base did not: the aligned span of the base is
replaced by the name model's words for it. Words are aligned with difflib on normalised tokens. If the base is empty
and the name model is not, the name model's transcript is used (TinyASR as a fallback for short words is the reverse
case; see ``--fallback-empty``). ``decode_s`` is the larger of the two (they run side by side on the same audio).
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from score import load_manifest, ntok  # noqa: E402


def names_in(tokens: list[str], context: list[str]) -> list[tuple[int, int]]:
    spans = []
    forms = set()
    for n in context:
        forms.add(n)
        stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", n)
        forms.add(stem)
    for f in forms:
        ft = ntok(f)
        if not ft:
            continue
        for i in range(len(tokens) - len(ft) + 1):
            if tokens[i:i + len(ft)] == ft:
                spans.append((i, i + len(ft)))
    # longest first, no overlaps
    spans.sort(key=lambda s: (-(s[1] - s[0]), s[0]))
    out: list[tuple[int, int]] = []
    for s in spans:
        if all(s[1] <= o[0] or s[0] >= o[1] for o in out):
            out.append(s)
    return sorted(out)


def words(text: str) -> list[str]:
    return text.split()


def combine(base: str, names: str, context: list[str]) -> str:
    if not base.strip():
        return names
    bw, nw = words(base), words(names)
    # one normalised token per surface word (normalisation can split a word; keep the first piece for alignment)
    bt = [" ".join(ntok(w)) for w in bw]
    nt = [" ".join(ntok(w)) for w in nw]
    ntoks = ntok(names)
    btoks = ntok(base)
    want = [s for s in names_in(ntoks, context)]
    if not want:
        return base
    have = {tuple(ntoks[a:b]) for a, b in names_in(btoks, context)}
    missing = [tuple(ntoks[a:b]) for a, b in want if tuple(ntoks[a:b]) not in have]
    if not missing:
        return base
    sm = difflib.SequenceMatcher(a=bt, b=nt, autojunk=False)
    out: list[str] = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            out.extend(bw[i1:i2])
            continue
        seg_n = " ".join(nt[j1:j2]).split()
        take = any(_contains(seg_n, list(m)) or _overlaps(seg_n, list(m)) for m in missing)
        out.extend(nw[j1:j2] if take else bw[i1:i2])
    return " ".join(out)


def _contains(hay, needle):
    return any(hay[i:i + len(needle)] == needle for i in range(len(hay) - len(needle) + 1))


def _overlaps(seg, name):
    return bool(seg) and len(set(seg) & set(name)) >= max(1, len(name) // 2) and len(seg) <= len(name) + 2


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", type=Path, action="append", required=True)
    ap.add_argument("--base", type=Path, required=True)
    ap.add_argument("--names", type=Path, required=True)
    a = ap.parse_args(argv)
    clips = {}
    for m in a.manifest:
        clips.update(load_manifest(m))
    rd = lambda p: {r["clip"]: r for r in map(json.loads, p.read_text().splitlines()) if "clip" in r}  # noqa: E731
    base, names = rd(a.base), rd(a.names)
    print(json.dumps({"_meta": {"combine": True, "base": a.base.name, "names": a.names.name}}))
    for k, b in base.items():
        n = names.get(k, {"text": "", "decode_s": 0})
        c = clips.get(k, {})
        text = combine(b["text"], n["text"], c.get("context", [])) if c.get("set") != "libri" else b["text"]
        print(json.dumps({"clip": k, "text": text, "decode_s": max(b["decode_s"], n["decode_s"]), "audio_s": b["audio_s"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
