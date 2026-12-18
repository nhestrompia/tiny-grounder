#!/usr/bin/env python3
"""Measure UIA serialization savings on full Claude agent transcript tool results.

Example:
  python tools/winapps/replay_uia_serialization.py runs/windows/dev-r55-full/logs/*tiny*.agent.jsonl
"""

from __future__ import annotations

import argparse
import copy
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
                        if isinstance(envelope, dict) and isinstance(envelope.get("kind"), str):
                            yield path, text, envelope


def _control_count(value: Any) -> int:
    if isinstance(value, list):
        return sum(_control_count(item) for item in value)
    if not isinstance(value, dict):
        return 0
    own = int(("ref" in value and ("role" in value or "label" in value)) or value.get("type") in {"control", "view_control"})
    return own + sum(_control_count(item) for item in value.values())


def _control_refs(value: Any) -> list[str]:
    if isinstance(value, list):
        return [ref for item in value for ref in _control_refs(item)]
    if not isinstance(value, dict):
        return []
    own = [value["ref"]] if isinstance(value.get("ref"), str) else []
    return own + [ref for item in value.values() for ref in _control_refs(item)]


def measure(paths: list[Path]) -> dict[str, dict[str, int]]:
    totals: dict[str, dict[str, int]] = defaultdict(
        lambda: {"calls": 0, "before_bytes": 0, "after_bytes": 0, "controls_before": 0, "controls_after": 0}
    )
    prior_post: dict[tuple[Path, str], dict[str, Any]] = {}
    for path, text, envelope in _tool_results(paths):
        kind = str(envelope["kind"])
        before_count = _control_count(envelope.get("data"))
        before_refs = _control_refs(envelope.get("data"))
        compacted = compact_uia_envelope(envelope)
        if envelope.get("kind") == "act" and str(envelope.get("surface") or "").startswith("uia-"):
            original_data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
            original_post = original_data.get("post_state")
            key = (path, str(envelope.get("surface") or ""))
            if isinstance(original_post, dict):
                previous = prior_post.get(key)
                compact_data = compacted.get("data") or {}
                compact_post = compact_data.get("post_state")
                if previous is not None and isinstance(compact_post, dict):
                    compact_post = dict(compact_post)
                    for field in ("title", "focused"):
                        if field in original_post and original_post.get(field) == previous.get(field):
                            compact_post.pop(field, None)
                    compact_data["post_state"] = compact_post
                prior_post[key] = copy.deepcopy(original_post)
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
    args = parser.parse_args()
    paths = [Path(match) for pattern in args.logs for match in (glob.glob(pattern) or [pattern])]
    result = measure(paths)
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
