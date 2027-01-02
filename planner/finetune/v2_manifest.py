"""Manifest of the successful prompt-v2 plain-arm recordings, per platform and task, for relabelling.

    planner/.venv/bin/python planner/finetune/v2_manifest.py runs/planner-ft/rec-v2/mac runs/planner-ft/rec-v2/windows \
        --out runs/planner-ft/rec-v2/manifest.json

Selection is the native-v2 builder's own (grounder_planner.distill.native.run_episodes): bench success, valid, done
called, no nudge, prompt v2, task in a rights-clear dev family of the data freeze. Each run lists its planner trace
(``transcript`` event = the full plain-arm conversation, ``session_start`` = system prompt and tool schemas), its
bench result record and server log. Paths are absolute and local; the files stay on this machine.
"""
from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path

from grounder_planner.distill.native import run_episodes, run_families


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("roots", nargs="+")
    ap.add_argument("--out", required=True)
    ap.add_argument("--ledger", default="runs/planner-data/freeze/ledger.jsonl")
    ap.add_argument("--pool", default="runs/planner-data/freeze/pool.jsonl")
    args = ap.parse_args()
    stats: collections.Counter = collections.Counter()
    eps = run_episodes([Path(r) for r in args.roots], run_families(Path(args.ledger), Path(args.pool)), stats)
    tasks: dict[str, dict[str, dict]] = collections.defaultdict(dict)
    for ep in eps:
        trace = Path(ep["transcript"]).resolve()
        run_dir = trace.parent.parent
        rec = json.loads((run_dir / "results.jsonl").read_text().strip().splitlines()[-1])
        entry = tasks[ep["platform"]].setdefault(ep["task_id"], {"family": ep["family"], "runs": []})
        entry["runs"].append({
            "run_dir": str(run_dir), "planner_trace": str(trace), "result": str(run_dir / "results.jsonl"),
            "server_log": str(run_dir / "logs" / rec.get("server_log", "")) if rec.get("server_log") else "",
            "launch_id": rec.get("launch_id", ""), "calls": len(ep["calls"]), "wall_seconds": rec.get("wall_seconds"),
            "checker": rec.get("checker_message", "")})
    out = {
        "what": "successful prompt-v2 plain-arm (planner:plain-haiku-w3) recordings; local files, never uploaded",
        "agent": "planner:plain-haiku-w3 (Claude Haiku 5.5, history window 3, prompt v2)",
        "selection": "bench success + valid + done called, no nudge, prompt_version v2, rights-clear dev family",
        "excluded": {k: v for k, v in sorted(stats.items())},
        "totals": {plat: {"tasks": len(v), "runs": sum(len(t["runs"]) for t in v.values())} for plat, v in sorted(tasks.items())},
        "platforms": {plat: dict(sorted(v.items())) for plat, v in sorted(tasks.items())},
    }
    Path(args.out).write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(json.dumps({"totals": out["totals"], "excluded": out["excluded"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
