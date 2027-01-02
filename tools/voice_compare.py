"""Per-task comparison of everyday runs (task ids and outcomes only, no request text).

    .venv/bin/python -m tools.voice_compare product=runs/voice/A strict=runs/voice/B haiku=PATH [--surface web --platform win]

Outcome per task uses everyday.report.outcome (pass / FALSE = claimed finish that failed the checker / FAIL ...).
The summary counts are over the tasks every named run has a record for ("shared tasks").
"""
from __future__ import annotations

import statistics
import sys
from pathlib import Path

from everyday.report import outcome, records


def main(argv: list[str]) -> int:
    runs, filt = {}, {"platform": "", "surface": ""}
    it = iter(argv)
    for a in it:
        if a.startswith("--"):
            filt[a[2:]] = next(it)
        else:
            name, path = a.split("=", 1)
            runs[name] = records(Path(path))
    want = ""
    if filt["platform"]:
        want = f"ev-web-{filt['platform']}-" if filt["surface"] == "web" else f"ev-{filt['platform']}-"
    ids = sorted(set.intersection(*(set(k for k in r if k.startswith(want)) for r in runs.values())))
    names = list(runs)
    print("| task | " + " | ".join(names) + " |")
    print("|---|" + "---|" * len(names))
    for t in ids:
        cells = []
        for n in names:
            rec = runs[n][t]
            cells.append(f"{outcome(rec)} {float(rec.get('wall_seconds') or 0):.0f}s")
        print(f"| {t} | " + " | ".join(cells) + " |")
    print()
    print("| run | shared tasks | pass | false successes | median s (all) | median s (passes) |")
    print("|---|---|---|---|---|---|")
    for n in names:
        recs = [runs[n][t] for t in ids]
        oc = [outcome(r) for r in recs]
        walls = [float(r.get("wall_seconds") or 0) for r in recs]
        pw = [w for w, o in zip(walls, oc) if o == "pass"]
        print(f"| {n} | {len(ids)} | {oc.count('pass')} ({100 * oc.count('pass') / max(1, len(ids)):.0f}%) | "
              f"{oc.count('FALSE')} | {statistics.median(walls) if walls else 0:.1f} | "
              f"{statistics.median(pw) if pw else 0:.1f} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
