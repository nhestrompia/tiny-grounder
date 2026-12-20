#!/usr/bin/env python3
"""Replay r70 UIA text blocks for repeated, unnamed-control compaction savings.

Usage: python tools/replay_r70_unnamed_controls.py /path/to/ab-r70/N-3167fd4
"""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

CONTROL_LINE = re.compile(r'^(\S+) (\S+) ""$')
SECTION = re.compile(r"^[A-Za-z0-9_.\[\]-]+:$")


def _later_refs(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"ref", "target_ref"} and isinstance(child, str):
                found.add(child)
            found.update(_later_refs(child))
    elif isinstance(value, list):
        for child in value:
            found.update(_later_refs(child))
    return found


def _compact_block(text: str) -> tuple[str, set[str]]:
    lines = text.splitlines()
    sections: list[list[str]] = []
    current: list[str] | None = None
    for line in lines:
        if SECTION.fullmatch(line):
            current = [line]
            sections.append(current)
        elif current is not None:
            current.append(line)
    removed: set[str] = set()
    changed = False
    for section in sections:
        unnamed: dict[str, list[tuple[int, str]]] = defaultdict(list)
        for index, line in enumerate(section[1:], 1):
            match = CONTROL_LINE.fullmatch(line)
            if match and match.group(1) != "-" and match.group(2) != "unknown":
                unnamed[match.group(2)].append((index, match.group(1)))
        replacements: dict[int, str] = {}
        deleted: set[int] = set()
        for role, refs in unnamed.items():
            if len(refs) < 2:
                continue
            indexes = [index for index, _ref in refs]
            noun = {"button": "buttons", "checkbox": "checkboxes", "textbox": "textboxes"}.get(role, f"{role}s")
            summary = f'- summary "unnamed {noun}: {len(refs)}"'
            old_size = sum(len(section[index]) for index in indexes) + len(indexes) - 1
            if old_size <= len(summary):
                continue
            removed.update(ref for _index, ref in refs)
            deleted.update(indexes)
            replacements[indexes[0]] = summary
            changed = True
        section[:] = [
            section[0],
            *[
                replacements[index] if index in replacements else line
                for index, line in enumerate(section[1:], 1)
                if index not in deleted or index in replacements
            ],
        ]
    return ("\n\n".join("\n".join(section) for section in sections) if changed else text), removed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    totals: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    leaked: list[tuple[str, str]] = []
    for path in sorted(args.run.glob("logs/*.agent.jsonl")):
        events: list[tuple[str, dict[str, Any]]] = []
        for raw in path.read_text(encoding="utf-8").splitlines():
            event = json.loads(raw)
            if event.get("type") == "assistant":
                events.extend(("call", item) for item in event.get("message", {}).get("content", [])
                              if isinstance(item, dict) and item.get("type") == "tool_use")
            elif event.get("type") == "user":
                events.extend(("result", item) for item in event.get("message", {}).get("content", [])
                              if isinstance(item, dict) and item.get("type") == "tool_result")
        tool_by_id = {item.get("id"): item.get("name", "unknown").removeprefix("mcp__ui__")
                      for kind, item in events if kind == "call"}
        for index, (kind, result) in enumerate(events):
            if kind != "result":
                continue
            tool = tool_by_id.get(result.get("tool_use_id"), "unknown")
            blocks = result.get("content", [])
            text_blocks = [item.get("text", "") for item in blocks if isinstance(item, dict) and item.get("type") == "text"]
            if len(text_blocks) < 2:
                continue
            compact, removed = _compact_block(text_blocks[-1])
            before, after = len(text_blocks[-1]), len(compact)
            if before == after:
                continue
            stat = totals[tool]
            stat[0] += 1
            stat[1] += before
            stat[2] += after
            stat[3] += len(removed)
            subsequent = {ref for later_kind, item in events[index + 1:] if later_kind == "call"
                          for ref in _later_refs(item.get("input", {}))}
            for ref in sorted(removed & subsequent):
                leaked.append((path.name, ref))
    print("tool\tchanged_results\tchars_before\tchars_after\tchars_saved\trefs_removed\tlater_used_refs")
    for tool, (calls, before, after, refs) in sorted(totals.items()):
        print(f"{tool}\t{calls}\t{before}\t{after}\t{before-after}\t{refs}\t{sum(1 for _file, _ref in leaked)}")
    print(f"TOTAL\t{sum(v[0] for v in totals.values())}\t{sum(v[1] for v in totals.values())}\t"
          f"{sum(v[2] for v in totals.values())}\t{sum(v[1]-v[2] for v in totals.values())}\t"
          f"{sum(v[3] for v in totals.values())}\t{len(leaked)}")
    for filename, ref in leaked:
        print(f"LOST_REF_USED\t{filename}\t{ref}")
    return 1 if leaked else 0


if __name__ == "__main__":
    raise SystemExit(main())
