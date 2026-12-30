"""Precision of the clause rules by parse shape on the step-split pilot's eval sets (A, C, C_haiku).

A shape is what a rule parse looks like: the step types in order, with a web open's intent ("open:weather+read").
For each shape: how often the rules produced it and how often that parse was exactly the gold (the pilot's
``compare``, with its two folded conventions). voice-v2 keeps the rules as a fast path only for shapes at >= 98%.

    python tools/voice_rule_shapes.py PILOT_WORKTREE [--min 0.98] [--min-n 3]

PILOT_WORKTREE is a checkout of t3/step-split-pilot with its gitignored runs/step-split-pilot/data (nothing of it is
committed here). Prints counts per shape, no request text.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "planner" / "src"))

from grounder_planner.assistant.cleanup import clean  # noqa: E402
from grounder_planner.assistant.steps import compile_request  # noqa: E402

SETS = ("evalA", "evalC", "evalC_haiku")


def shape(steps) -> str:
    out = []
    for s in steps:
        out.append(f"open:{s.args['intent']}" if s.type == "open" and "intent" in s.args else s.type)
    return "+".join(out)


def main(argv: list[str]) -> int:
    pilot = Path(argv[0]).resolve()
    min_p = float(argv[argv.index("--min") + 1]) if "--min" in argv else 0.98
    min_n = int(argv[argv.index("--min-n") + 1]) if "--min-n" in argv else 3
    sys.path.insert(0, str(pilot))
    from tools.step_split.schema import canonical, compare  # the pilot's scorer

    stats: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for name in SETS:
        for line in (pilot / "runs" / "step-split-pilot" / "data" / f"{name}.jsonl").read_text().splitlines():
            r = json.loads(line)
            got = compile_request(clean(r["request"]), r["platform"])
            if got is None:
                continue
            key = shape(got[0])
            stats[key][0] += 1
            stats[key][1] += int(compare(r["gold"], canonical([s.record() for s in got[0]]))["exact"])
    keep = []
    print(f"{'shape':40} fired exact precision")
    for key, (n, ok) in sorted(stats.items(), key=lambda kv: -kv[1][0]):
        p = ok / n
        mark = "KEEP" if p >= min_p and n >= min_n else ""
        print(f"{key:40} {n:5} {ok:5} {p:9.3f} {mark}")
        if mark:
            keep.append(key)
    print("keep:", json.dumps(keep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
