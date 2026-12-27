"""Rebalance a native SFT train set (round 2b). Valid is copied unchanged; nothing new enters train.

Rules (seeded, recorded in card.json):
- snapshot right after an act whose receipt already carried the outcome (readback, state or row changes, rows) and did
  not fail: keep only `--keep-redundant-snapshot` of them. tiny-grounder's conventions call these re-reads unnecessary.
- done whose last receipt is a successful read (find, read_rows, ocr, snapshot): the evidence is in the latest, full
  receipt, so the turn is repeated `--done-read-repeat` extra times.
- find: rows are repeated until find reaches `--find-share` of the train set (the pooled native share is about 0.164).

  python planner/finetune/rebalance.py --src runs/planner-sft/native-v1 --out runs/planner-sft/native-v1b
"""
from __future__ import annotations

import argparse
import collections
import json
import random
import re
import shutil
from pathlib import Path
from typing import Any

EVIDENCE = re.compile(r'"(readback|state_changes|record_diff|changed|first_rows|rows)"')
READS = {"find", "read_rows", "ocr", "snapshot"}


def last_call(row: dict[str, Any]) -> tuple[str | None, str]:
    msgs = row["messages"][:-1]
    calls = [m for m in msgs if m["role"] == "assistant" and m.get("tool_calls")]
    tools = [m for m in msgs if m["role"] == "tool"]
    return (calls[-1]["tool_calls"][0]["function"]["name"] if calls else None, str(tools[-1]["content"]) if tools else "")


def failed(content: str) -> bool:
    return '"error"' in content[:400] or '"status":"stopped"' in content or '"status":"failed"' in content


def kind(row: dict[str, Any]) -> str:
    name, content = last_call(row)
    if row["tool"] == "snapshot" and name == "act" and not failed(content) and EVIDENCE.search(content):
        return "redundant_snapshot"
    if row["tool"] == "done" and name in READS and not failed(content):
        return "done_after_read"
    return row["tool"]


def rebalance(rows: list[dict[str, Any]], keep_redundant: float, done_repeat: int, find_share: float,
              seed: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rng = random.Random(seed)
    kinds = [kind(r) for r in rows]
    out: list[dict[str, Any]] = []
    stats: collections.Counter = collections.Counter()
    for r, k in zip(rows, kinds):
        if k == "redundant_snapshot":
            stats["redundant_snapshot_seen"] += 1
            if rng.random() >= keep_redundant:
                stats["redundant_snapshot_dropped"] += 1
                continue
        out.append(r)
        if k == "done_after_read":
            out += [r] * done_repeat
            stats["done_after_read_repeated"] += done_repeat
    finds = [r for r in rows if r["tool"] == "find"]
    extra = 0
    while finds and (sum(r["tool"] == "find" for r in out) + 0) / len(out) < find_share:
        out.append(rng.choice(finds))
        extra += 1
    stats["find_repeated"] = extra
    rng.shuffle(out)
    return out, dict(stats)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--keep-redundant-snapshot", type=float, default=0.10)
    ap.add_argument("--done-read-repeat", type=int, default=1)
    ap.add_argument("--find-share", type=float, default=0.18)
    ap.add_argument("--seed", type=int, default=17)
    a = ap.parse_args()
    src, out = Path(a.src), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = [json.loads(line) for line in (src / "train.jsonl").open(encoding="utf-8")]
    new, stats = rebalance(rows, a.keep_redundant_snapshot, a.done_read_repeat, a.find_share, a.seed)
    (out / "train.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in new), encoding="utf-8")
    for name in ("valid.jsonl", "valid-cap25.jsonl"):
        if (src / name).exists():
            shutil.copy(src / name, out / name)
    share = lambda rs: {k: round(v / len(rs), 3) for k, v in collections.Counter(r["tool"] for r in rs).most_common()}  # noqa: E731
    card = json.loads((src / "card.json").read_text())
    card["rebalance"] = {"from": str(src), "rules": vars(a), "stats": stats, "train_before": len(rows), "train_after": len(new),
                         "share_before": share(rows), "share_after": share(new)}
    card["train_examples"] = len(new)
    (out / "card.json").write_text(json.dumps(card, indent=1))
    print(json.dumps(card["rebalance"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
