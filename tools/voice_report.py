"""Per-task summary of voice-v0 everyday runs WITHOUT the request text (keeps the held-out phrasings out of view).

    uv run python -m tools.voice_report runs/voice/bench-product [--markdown]

Columns: task number, checker pass, false success, wall seconds, tool calls, model calls, plan path, and each
step as type/path/ok (an error code only, never step arguments), then the final done tag.
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path


def rows(root: Path):
    for rec_path in sorted(root.glob("*/logs/*__0.json")):
        rec = json.loads(rec_path.read_text(encoding="utf-8"))
        launch = rec.get("launch_id") or ""
        res = rec_path.parent / f"{launch}.planner-result.jsonl"
        voice, outcome, done = {}, "", ""
        if res.is_file():
            line = res.read_text(encoding="utf-8").strip().splitlines()[-1]
            r = json.loads(line)
            voice, outcome = r.get("voice") or {}, r.get("outcome")
            done = next(iter(((r.get("done_args") or {}).get("result") or {"-": 1})), "-")
        steps = []
        for s in voice.get("steps") or []:
            code = (s.get("error") or "").split(":")[0].split(" ")[0][:14]
            steps.append(f"{s['step'].get('type')}/{s.get('path')}/{'V' if s.get('verified') else ('ok' if s.get('ok') else 'x:' + code)}")
        answer = str(rec.get("answer") or "")
        claimed = rec.get("done_called") and not answer.startswith('{"blocked"') and not answer.startswith('{"not_found"')
        yield {"platform": rec_path.parent.parent.name, "success": bool(rec.get("success")), "valid": rec.get("valid", True),
               "false": bool(claimed and not rec.get("checker_ok")), "wall": rec.get("wall_seconds"),
               "calls": rec.get("tool_calls"), "model_calls": voice.get("model_calls", 0), "plan": voice.get("plan_path", "?"),
               "source": voice.get("plan_source") or "", "replans": int(voice.get("replans") or 0),
               "steps": steps, "done": done, "outcome": outcome, "policy": bool(rec.get("policy_violations")),
               "surface": "web" if "-web-" in rec.get("task_id", "") else "desktop"}


def main() -> int:
    root = Path(sys.argv[1])
    data = list(rows(root))
    by = {}
    for d in data:
        by.setdefault((d["platform"], d["surface"]), []).append(d)
    for (plat, surf), items in sorted(by.items()):
        ok = [d for d in items if d["valid"]]
        n = len(ok)
        passed = sum(d["success"] for d in ok)
        print(f"## {plat} {surf}: pass {passed}/{n} ({100 * passed / max(n, 1):.0f}%), false successes "
              f"{sum(d['false'] for d in ok)}, median {statistics.median([d['wall'] or 0 for d in ok]) if ok else 0:.1f}s, "
              f"instant (no model call, not handed to the planner) {sum(1 for d in ok if d['model_calls'] == 0 and not any('/planner/' in s for s in d['steps']))}, "
              f"planner hand-overs {sum(1 for d in ok if any(s.startswith('planner/') for s in d['steps']))}, "
              f"policy {sum(d['policy'] for d in ok)}")
        paths = {}
        for d in ok:
            for s in d["steps"]:
                p = s.split("/")[1]
                paths[p] = paths.get(p, 0) + 1
        print("   step paths:", dict(sorted(paths.items())))
        sources: dict[str, int] = {}
        for d in ok:
            end = "ask" if any(s.startswith("ask/") for s in d["steps"]) else "stop" if any(s.startswith("stop/") for s in d["steps"]) else ""
            key = (d["source"] or d["plan"]) + (f"/{end}" if end else "")
            sources[key] = sources.get(key, 0) + 1
        print("   plan source (/how it ended when not done):", dict(sorted(sources.items())),
              f"| recovery used {sum(1 for d in ok if d['replans'])} (re-plans {sum(d['replans'] for d in ok)})")
        if "--rows" in sys.argv:
            for i, d in enumerate(items, 1):
                print(f"   {i:2} {'PASS' if d['success'] else ('FALSE' if d['false'] else 'fail')} {d['wall']}s calls={d['calls']} "
                      f"model={d['model_calls']} plan={d['plan']} src={d['source'] or '-'} replans={d['replans']} {' '.join(d['steps'])} done={d['done']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
