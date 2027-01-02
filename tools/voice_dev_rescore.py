"""Rescore finished tools/voice_dev rows after a checker fix, from what each row recorded (the front window title it
saw and the answer), with the same rules as tools/voice_dev (title_check on the seen title, answer_check on the answered
value). Only title/answer-checked tasks can be rescored this way; the original row is kept as <id>.row.orig.json.

    python -m tools.voice_dev_rescore TASKS.json RUN_DIR [RUN_DIR ...] --only ID [ID ...]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path


def rescore(t: dict, row: dict) -> dict:
    seen = str(row.get("seen") or "")
    passed = bool(re.search(t["title_check"], seen, re.I)) if t.get("title_check") else True
    if t.get("answer_check"):
        ans = row.get("answer")
        got = str(ans.get("answered") or "") if isinstance(ans, dict) else ""
        passed = passed and bool(re.search(t["answer_check"], got, re.I))
    return {**row, "passed": passed, "false_success": bool(row.get("claimed") and not passed), "rescored": True}


def main(argv: list[str]) -> None:
    only = argv[argv.index("--only") + 1:] if "--only" in argv else []
    args = argv[:argv.index("--only")] if "--only" in argv else argv
    tasks = {t["id"]: t for t in json.loads(Path(args[0]).read_text())["tasks"]}
    for d in map(Path, args[1:]):
        for tid in only:
            p = d / f"{tid}.row.json"
            if not p.exists():
                continue
            t = tasks[tid]
            if not (t.get("title_check") or t.get("answer_check")) or t.get("gui_check"):
                print(f"{d.name}/{tid}: not rescorable from the row")
                continue
            row = json.loads(p.read_text())
            orig = d / f"{tid}.row.orig.json"
            if not orig.exists():
                orig.write_text(p.read_text())
            new = rescore(t, json.loads(orig.read_text()))
            p.write_text(json.dumps(new, ensure_ascii=False, default=str) + "\n")
            print(f"{d.name}/{tid}: passed {row.get('passed')} -> {new['passed']}, false_success -> {new['false_success']}")


if __name__ == "__main__":
    main(sys.argv[1:])
