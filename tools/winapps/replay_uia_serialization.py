#!/usr/bin/env python3
"""Measure UIA serialization savings on full Claude agent transcript tool results.

Example:
  python tools/winapps/replay_uia_serialization.py runs/windows/dev-r55-full/logs/*tiny*.agent.jsonl
"""

from __future__ import annotations

import argparse
import glob
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from grounder_tool.server.uia_serialization import compact_uia_envelope  # noqa: E402


def _tool_results(paths: Iterable[Path]):
    for path in paths:
        with path.open(encoding="utf-8") as source:
            for line in source:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if event.get("type") != "user" or not isinstance(event.get("message"), dict):
                    continue
                for result_block in event["message"].get("content", []) or []:
                    if not isinstance(result_block, dict) or result_block.get("type") != "tool_result":
                        continue
                    for content in result_block.get("content", []) or []:
                        if not isinstance(content, dict) or content.get("type") != "text":
                            continue
                        text = content.get("text")
                        if not isinstance(text, str):
                            continue
                        try:
                            envelope = json.loads(text)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(envelope, dict) and envelope.get("kind") in {"snapshot", "act", "find"}:
                            yield path, text, envelope


def _control_count(value: Any) -> int:
    if isinstance(value, list):
        return sum(_control_count(item) for item in value)
    if not isinstance(value, dict):
        return 0
    own = int("ref" in value and ("role" in value or "label" in value))
    return own + sum(_control_count(item) for item in value.values())


def _control_refs(value: Any) -> list[str]:
    if isinstance(value, list):
        return [ref for item in value for ref in _control_refs(item)]
    if not isinstance(value, dict):
        return []
    own = [value["ref"]] if isinstance(value.get("ref"), str) and ("role" in value or "label" in value) else []
    return own + [ref for item in value.values() for ref in _control_refs(item)]


def measure(paths: list[Path]) -> dict[str, dict[str, int]]:
    totals: dict[str, dict[str, int]] = defaultdict(
        lambda: {"calls": 0, "before_bytes": 0, "after_bytes": 0, "controls_before": 0, "controls_after": 0}
    )
    for _path, text, envelope in _tool_results(paths):
        kind = str(envelope["kind"])
        before_count = _control_count(envelope.get("data"))
        before_refs = _control_refs(envelope.get("data"))
        compacted = compact_uia_envelope(envelope)
        after_count = _control_count(compacted.get("data"))
        if before_count != after_count:
            raise AssertionError(f"{kind} changed control count: {before_count} -> {after_count}")
        if before_refs != _control_refs(compacted.get("data")):
            raise AssertionError(f"{kind} changed ref values or order")
        serialized = json.dumps(compacted, ensure_ascii=False, separators=(",", ":"))
        row = totals[kind]
        row["calls"] += 1
        row["before_bytes"] += len(text.encode("utf-8"))
        row["after_bytes"] += len(serialized.encode("utf-8"))
        row["controls_before"] += before_count
        row["controls_after"] += after_count
    return dict(totals)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", help="full agent.jsonl transcript paths or shell-expanded globs")
    args = parser.parse_args()
    paths = [Path(match) for pattern in args.logs for match in (glob.glob(pattern) or [pattern])]
    result = measure(paths)
    print("tool calls before_bytes after_bytes saved_bytes reduction_pct controls_before controls_after")
    for tool in ("snapshot", "act", "find"):
        row = result.get(tool, {"calls": 0, "before_bytes": 0, "after_bytes": 0, "controls_before": 0, "controls_after": 0})
        saved = row["before_bytes"] - row["after_bytes"]
        pct = 100 * saved / row["before_bytes"] if row["before_bytes"] else 0.0
        print(
            f"{tool} {row['calls']} {row['before_bytes']} {row['after_bytes']} {saved} "
            f"{pct:.2f}% {row['controls_before']} {row['controls_after']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
