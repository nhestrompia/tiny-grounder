"""Per-clip biasing phrase lists for TinyASR (``CTX`` file of the batch runner: ``clip<TAB>p1|p2|...``).

    python speech/asr_study/make_ctx.py --manifest M --source screen|screen+aliases --out ctx.tsv

``screen``: the clip's on-screen names (its ``context``: the relevant names mixed with the shared
distractor files and running apps), in a fixed per-clip shuffled order so the relevant names are not
always first. File names are given without the extension as well ("lease renewal.pdf" also as
"lease renewal"), since the recognizer writes the spoken words. ``aliases`` appends the spoken app and
setting words from ``skills/library/aliases.json`` (keys and the labels they map to), after the screen names.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
ALIASES = HERE.parents[1] / "src/grounder_planner/skills/library/aliases.json"


def alias_words(platform: str = "macos") -> list[str]:
    d = json.loads(ALIASES.read_text())[platform]
    out: list[str] = []

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if not k.startswith("_"):
                    out.append(k)
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, str):
            out.append(x)
    walk(d)
    return dedupe(out)


def dedupe(xs):
    seen, out = set(), []
    for x in xs:
        x = " ".join(str(x).replace("‐", "-").split())
        if x and x.lower() not in seen:
            seen.add(x.lower())
            out.append(x)
    return out


def spoken_forms(name: str) -> list[str]:
    m = re.match(r"^(.+)\.([A-Za-z0-9]{1,5})$", name)
    return [name, m.group(1)] if m else [name]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", type=Path, required=True)
    ap.add_argument("--source", default="screen")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    extra = alias_words() if "aliases" in args.source else []
    lines = []
    for line in args.manifest.read_text().splitlines():
        r = json.loads(line)
        names = list(r.get("context", []))
        random.Random(int(hashlib.md5(r["clip"].encode()).hexdigest()[:8], 16)).shuffle(names)
        phrases = dedupe([f for n in names for f in spoken_forms(n)] + extra)
        lines.append(r["clip"] + "\t" + "|".join(p.replace("|", " ") for p in phrases))
    args.out.write_text("\n".join(lines) + "\n")
    print(f"{len(lines)} clips, phrases per clip ~{len(phrases)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
