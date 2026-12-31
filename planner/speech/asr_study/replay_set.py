"""General-English replay clips for the fine-tune pilot: a LibriSpeech dev-clean subset (CC BY 4.0).

    python speech/asr_study/replay_set.py --src DIR_WITH_LibriSpeech --out ../runs/asr-study/replay --n 1200

dev-clean speakers are disjoint from test-clean, which is the general-English check. The targets are
pseudo-labels written later by the shipped TinyASR pack (``--labels`` JSONL from the batch runner), so
replay keeps the model's own casing and punctuation instead of LibriSpeech's upper-case, unpunctuated text.
"""
import argparse
import glob
import json
import os
import random

import soundfile as sf


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src")
    ap.add_argument("--out", required=True)
    ap.add_argument("--n", type=int, default=1200)
    ap.add_argument("--labels", help="tinyasr-run JSONL over --out: rewrite the manifest with these texts")
    a = ap.parse_args()
    if a.labels:
        lab = {r["clip"]: r["text"] for r in map(json.loads, open(a.labels)) if "clip" in r}
        rows = [json.loads(l) for l in open(f"{a.out}/manifest.jsonl")]
        keep = [dict(r, text=lab[r["clip"]], ref=r["text"]) for r in rows if lab.get(r["clip"], "").strip()]
        open(f"{a.out}/manifest.jsonl", "w").write("".join(json.dumps(r) + "\n" for r in keep))
        print(f"{len(keep)} of {len(rows)} labelled")
        return
    items = []
    for tf in glob.glob(f"{a.src}/LibriSpeech/dev-clean/*/*/*.trans.txt"):
        d = os.path.dirname(tf)
        for line in open(tf):
            uid, txt = line.strip().split(" ", 1)
            items.append((uid, txt, f"{d}/{uid}.flac"))
    items.sort()
    random.Random(4).shuffle(items)
    os.makedirs(a.out, exist_ok=True)
    rows = []
    for uid, txt, p in items:
        if not 1.5 <= sf.info(p).duration <= 12.0:
            continue
        x, sr = sf.read(p, dtype="int16")
        sf.write(f"{a.out}/{uid}.wav", x, sr, subtype="PCM_16")
        rows.append({"clip": f"{uid}.wav", "id": uid, "text": txt.lower(), "set": "replay", "source": "librispeech-dev-clean"})
        if len(rows) == a.n:
            break
    open(f"{a.out}/manifest.jsonl", "w").write("".join(json.dumps(r) + "\n" for r in rows))
    print(len(rows), "clips")


if __name__ == "__main__":
    main()
