"""Drop every example tools.split_guard flags, then re-run the guard until it reports 0 failing.

    uv run python planner/finetune/guard_filter.py runs/planner-sft/v1

Run with the root environment (it imports tools.split_guard). Rewrites train.jsonl and valid.jsonl in place and
adds a ``split_guard`` section to card.json: dropped examples by split, problem and task id, and the final guard
counts (which must be 0 failing).
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path


def guard(path: Path) -> tuple[int, list[dict]]:
    with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as fh:
        report = Path(fh.name)
    proc = subprocess.run([sys.executable, "-m", "tools.split_guard", str(path), "--report", str(report)],
                          capture_output=True, text=True)
    summary = json.loads(proc.stdout[proc.stdout.index("{"):])
    rows = [json.loads(line) for line in report.read_text().splitlines() if line.strip()]
    report.unlink()
    return int(summary["failing"]), rows


def main() -> int:
    root = Path(sys.argv[1])
    card_path = root / "card.json"
    card = json.loads(card_path.read_text())
    section: dict = {}
    for split in ("train", "valid"):
        path = root / f"{split}.jsonl"
        dropped: Counter[str] = Counter()
        problems: Counter[str] = Counter()
        for _ in range(3):
            failing, flagged = guard(path)
            if not failing:
                break
            bad = {int(r["index"]) for r in flagged}
            lines = path.read_text().splitlines()
            for r in flagged:
                dropped[r.get("task_id") or "?"] += 1
                problems.update(r.get("problems", []))
            path.write_text("".join(l + "\n" for i, l in enumerate(lines) if i not in bad))
        failing, _ = guard(path)
        kept = sum(1 for _ in path.open())
        section[split] = {"dropped": sum(dropped.values()), "dropped_by_task": dict(dropped.most_common()),
                          "problems": dict(problems), "examples_after": kept, "final_failing": failing}
        card[f"{split}_examples"] = kept
    card["split_guard"] = section
    card_path.write_text(json.dumps(card, indent=1))
    print(json.dumps(section, indent=1))
    return 0 if all(s["final_failing"] == 0 for s in section.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
