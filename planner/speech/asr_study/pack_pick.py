"""Two-pack TinyASR ensemble: run en-ru-uk and en-es-it-pt on the same audio, keep the primary pack's transcript
unless the other one names more on-screen things (resolver coverage) or is the only one the step grammar accepts.

    python speech/asr_study/pack_pick.py --manifest M --primary tiny-ru.jsonl --other tiny-es.jsonl > pick.jsonl

A fixed rule (no weights fitted on the test set). An empty primary transcript takes the other one.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from nbest_rescore import features  # noqa: E402
from score import load_manifest  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", type=Path, action="append", required=True)
    ap.add_argument("--primary", type=Path, required=True)
    ap.add_argument("--other", type=Path, required=True)
    a = ap.parse_args(argv)
    clips = {}
    for m in a.manifest:
        clips.update(load_manifest(m))
    rd = lambda p: {r["clip"]: r for r in map(json.loads, p.read_text().splitlines()) if "clip" in r}  # noqa: E731
    p, o = rd(a.primary), rd(a.other)
    print(json.dumps({"_meta": {"pack_pick": True, "primary": a.primary.name, "other": a.other.name}}))
    for k, r in p.items():
        c = clips.get(k, {})
        t = r["text"]
        ot = o.get(k, {}).get("text", "")
        if c.get("set") != "libri" and ot and ot != t:
            if not t.strip():
                t = ot
            else:
                fp, fo = features(t, c.get("context", [])), features(ot, c.get("context", []))
                if fo[0] > fp[0] + 1e-9 or (fo[1] > fp[1] and fo[0] >= fp[0]):
                    t = ot
        d = max(r["decode_s"], o.get(k, {}).get("decode_s", 0))
        print(json.dumps({"clip": k, "text": t, "decode_s": d, "audio_s": r["audio_s"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
