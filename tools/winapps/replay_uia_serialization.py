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
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from grounder_tool.server.mcp_app import WINDOWS_DESKTOP_ACTION_DESCRIPTION  # noqa: E402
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
                        if isinstance(envelope, dict) and isinstance(envelope.get("kind"), str):
                            yield path, text, envelope


def _control_count(value: Any) -> int:
    if isinstance(value, list):
        return sum(_control_count(item) for item in value)
    if not isinstance(value, dict):
        return 0
    own = int(("ref" in value and ("role" in value or "label" in value)) or value.get("type") in {"control", "view_control"})
    own += int(value.get("repeated") or 0) if own else 0
    return own + sum(_control_count(item) for item in value.values())


def _control_refs(value: Any) -> list[str]:
    if isinstance(value, list):
        return [ref for item in value for ref in _control_refs(item)]
    if not isinstance(value, dict):
        return []
    own = [value["ref"]] if isinstance(value.get("ref"), str) else []
    return own + [ref for item in value.values() for ref in _control_refs(item)]


def _named_refs(value: Any):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "ref" and isinstance(item, str) and item.startswith("uia-"):
                yield item
            yield from _named_refs(item)
    elif isinstance(value, list):
        for item in value:
            yield from _named_refs(item)


def audit_later_used_refs(paths: list[Path]) -> tuple[int, int]:
    """Check that transcript-used refs remain represented after receipt compaction."""
    available: set[str] = set()
    original: set[str] = set()
    used: set[str] = set()
    for path in paths:
        with path.open(encoding="utf-8") as source:
            for line in source:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                message = event.get("message") if isinstance(event, dict) else None
                if not isinstance(message, dict):
                    continue
                for block in message.get("content", []) or []:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "tool_result":
                        for item in block.get("content", []) or []:
                            if not isinstance(item, dict) or item.get("type") != "text":
                                continue
                            try:
                                envelope = json.loads(item.get("text") or "")
                            except (json.JSONDecodeError, TypeError):
                                continue
                            if isinstance(envelope, dict) and isinstance(envelope.get("data"), dict):
                                compacted = compact_uia_envelope(envelope)
                                available.update(_control_refs(compacted.get("data")))
                                original.update(_control_refs(envelope.get("data")))
                    elif block.get("type") == "tool_use":
                        used.update(_named_refs(block.get("input")))
    previously_present_and_used = used & original
    return len(previously_present_and_used), len(previously_present_and_used - available)


def measure(paths: list[Path]) -> dict[str, dict[str, int]]:
    totals: dict[str, dict[str, int]] = defaultdict(
        lambda: {"calls": 0, "before_bytes": 0, "after_bytes": 0, "controls_before": 0, "controls_after": 0}
    )
    for path, text, envelope in _tool_results(paths):
        kind = str(envelope["kind"])
        before_count = _control_count(envelope.get("data"))
        before_refs = _control_refs(envelope.get("data"))
        compacted = compact_uia_envelope(envelope)
        after_count = _control_count(compacted.get("data"))
        if before_count != after_count:
            raise AssertionError(f"{kind} changed control count: {before_count} -> {after_count}")
        if set(before_refs) != set(_control_refs(compacted.get("data"))):
            raise AssertionError(f"{kind} changed ref values")
        serialized = json.dumps(compacted, ensure_ascii=False, separators=(",", ":"))
        row = totals[kind]
        row["calls"] += 1
        row["before_bytes"] += len(text.encode("utf-8"))
        row["after_bytes"] += len(serialized.encode("utf-8"))
        row["controls_before"] += before_count
        row["controls_after"] += after_count
    return dict(totals)


def image_payload_bytes(paths: list[Path]) -> dict[str, dict[str, int]]:
    """Count image block payloads separately; UIA serialization does not alter image pixels."""
    totals: dict[str, dict[str, int]] = defaultdict(lambda: {"calls": 0, "bytes": 0})
    for path in paths:
        with path.open(encoding="utf-8") as source:
            for line in source:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                message = event.get("message")
                if event.get("type") != "user" or not isinstance(message, dict):
                    continue
                for block in message.get("content", []) or []:
                    if not isinstance(block, dict) or block.get("type") != "tool_result":
                        continue
                    kind = "unknown"
                    image_bytes = 0
                    for content in block.get("content", []) or []:
                        if not isinstance(content, dict):
                            continue
                        if content.get("type") == "text" and isinstance(content.get("text"), str):
                            try:
                                envelope = json.loads(content["text"])
                            except json.JSONDecodeError:
                                continue
                            if isinstance(envelope, dict) and isinstance(envelope.get("kind"), str):
                                kind = envelope["kind"]
                        elif content.get("type") == "image":
                            source_data = (content.get("source") or {}).get("data")
                            if isinstance(source_data, str):
                                image_bytes += len(source_data.encode("utf-8"))
                    if image_bytes:
                        totals[kind]["calls"] += 1
                        totals[kind]["bytes"] += image_bytes
    return dict(totals)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", help="full agent.jsonl transcript paths or shell-expanded globs")
    parser.add_argument("--prefix-baseline-chars", type=int, default=1142)
    parser.add_argument("--median-turns", type=int, default=14)
    args = parser.parse_args()
    paths = [Path(match) for pattern in args.logs for match in (glob.glob(pattern) or [pattern])]
    result = measure(paths)
    used_checked, used_missing = audit_later_used_refs(paths)
    if used_missing:
        raise AssertionError(f"{used_missing}/{used_checked} later-used refs were absent from earlier receipts")
    print("tool calls text_before_bytes text_after_bytes saved_bytes reduction_pct controls_before controls_after")
    total = {"calls": 0, "before_bytes": 0, "after_bytes": 0, "controls_before": 0, "controls_after": 0}
    for tool in sorted(result):
        row = result.get(tool, {"calls": 0, "before_bytes": 0, "after_bytes": 0, "controls_before": 0, "controls_after": 0})
        saved = row["before_bytes"] - row["after_bytes"]
        pct = 100 * saved / row["before_bytes"] if row["before_bytes"] else 0.0
        print(
            f"{tool} {row['calls']} {row['before_bytes']} {row['after_bytes']} {saved} "
            f"{pct:.2f}% {row['controls_before']} {row['controls_after']}"
        )
        for key in total:
            total[key] += row[key]
    saved = total["before_bytes"] - total["after_bytes"]
    pct = 100 * saved / total["before_bytes"] if total["before_bytes"] else 0.0
    print(f"text_total {total['calls']} {total['before_bytes']} {total['after_bytes']} {saved} {pct:.2f}% {total['controls_before']} {total['controls_after']}")
    field_totals: dict[str, Counter[str]] = defaultdict(Counter)
    for _path, _text, envelope in _tool_results(paths):
        if envelope.get("kind") in {"act", "snapshot"}:
            kind = envelope["kind"]
            for key, value in (envelope.get("data") or {}).items():
                field_totals[kind][key] += len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    for kind in ("act", "snapshot"):
        print(f"largest_{kind}_fields " + ", ".join(f"{key}={value}" for key, value in field_totals[kind].most_common(3)))
    print(f"later_used_refs checked={used_checked} missing={used_missing}")
    print("per_task task text_before_bytes text_after_bytes saved_bytes")
    task_saved = []
    for path in paths:
        task_result = measure([path])
        before = sum(row["before_bytes"] for row in task_result.values())
        after = sum(row["after_bytes"] for row in task_result.values())
        task_name = path.stem.split("__tiny-grounder__")[-1].split("__", 1)[0]
        task_saved.append(before - after)
        print(f"task {task_name} {before} {after} {before - after}")
    average_saved = sum(task_saved) / len(task_saved) if task_saved else 0.0
    prefix_chars = len(WINDOWS_DESKTOP_ACTION_DESCRIPTION)
    prefix_added = prefix_chars - args.prefix_baseline_chars
    prefix_overhead = prefix_added * args.median_turns
    print(
        f"prefix baseline_chars={args.prefix_baseline_chars} after_chars={prefix_chars} added_chars={prefix_added} "
        f"median_turns={args.median_turns} added_chars_x_turns={prefix_overhead} "
        f"avg_text_saved_per_task={average_saved:.1f} net_avg_saved_per_task={average_saved - prefix_overhead:.1f}"
    )
    images = image_payload_bytes(paths)
    image_total = sum(row["bytes"] for row in images.values())
    for tool, row in sorted(images.items()):
        print(f"{tool}_images {row['calls']} {row['bytes']} {row['bytes']} 0 0.00% 0 0")
    all_before, all_after = total["before_bytes"] + image_total, total["after_bytes"] + image_total
    all_saved = all_before - all_after
    all_pct = 100 * all_saved / all_before if all_before else 0.0
    print(f"all_payloads {total['calls']} {all_before} {all_after} {all_saved} {all_pct:.2f}% {total['controls_before']} {total['controls_after']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
