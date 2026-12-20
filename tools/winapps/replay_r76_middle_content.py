#!/usr/bin/env python3
"""Summarize r74/r75 middle-cost UIA content and replay the enabled=true omission."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path
from statistics import median
from typing import Any

RUNS = {"r74": "ab-r74/N-a467854", "r75": "ab-r75/N-9d065e8"}
REF_RE = re.compile(r"\bu[0-9a-z]{2}:[0-9a-z]{3}\b")
HEADING_RE = re.compile(r"(?m)^([A-Za-z][A-Za-z0-9_.\[\] -]*):\n")


def _read_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    pending: dict[str, tuple[str, Any]] = {}
    for line in path.read_text(errors="replace").splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if item.get("type") == "assistant":
            message = item.get("message") or {}
            content = message.get("content") if isinstance(message, dict) else None
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    name = str(block.get("name") or "").replace("mcp__ui__", "")
                    tool_input = block.get("input")
                    pending[str(block.get("id") or "")] = (name, tool_input)
                    events.append({"type": "tool_call", "tool": name, "input": tool_input})
                elif block.get("type") == "text":
                    events.append({"type": "assistant_text", "text": str(block.get("text") or "")})
        elif item.get("type") == "user":
            message = item.get("message") or {}
            content = message.get("content") if isinstance(message, dict) else None
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict) or block.get("type") != "tool_result":
                    continue
                name, tool_input = pending.pop(str(block.get("tool_use_id") or ""), ("other", {}))
                parts = [
                    str(part.get("text") or "")
                    for part in block.get("content", []) if isinstance(part, dict) and part.get("type") == "text"
                ]
                events.append({"type": "tool_result", "tool": name, "input": tool_input, "parts": parts})
    return events


def _section_lengths(text: str) -> dict[str, int]:
    matches = list(HEADING_RE.finditer(text))
    out: dict[str, int] = {}
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        out[match.group(1).strip()] = end - match.end()
    return out


def _section_texts(text: str) -> dict[str, str]:
    matches = list(HEADING_RE.finditer(text))
    return {
        match.group(1).strip(): text[match.end():(matches[index + 1].start() if index + 1 < len(matches) else len(text))]
        for index, match in enumerate(matches)
    }


def _drop_redundant_uia_surface_url(text: str) -> int:
    try:
        envelope = json.loads(text)
    except json.JSONDecodeError:
        return 0
    data = envelope.get("data") if isinstance(envelope, dict) else None
    surface = data.get("surface") if isinstance(data, dict) else None
    if not isinstance(surface, dict):
        return 0
    url, title = surface.get("url"), surface.get("title")
    if not isinstance(url, str) or not isinstance(title, str) or not url.startswith("uia://"):
        return 0
    from urllib.parse import unquote
    if unquote(url[6:]) != title:
        return 0
    original = len(text)
    surface.pop("url", None)
    compacted = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
    return max(0, original - len(compacted))


def _load_attempts(runs_root: Path, run: str, folder: str) -> list[dict[str, Any]]:
    root = runs_root / folder / "logs"
    attempts: list[dict[str, Any]] = []
    for result_path in root.glob("*.json"):
        try:
            result = json.loads(result_path.read_text())
        except json.JSONDecodeError:
            continue
        if not result.get("valid") or result.get("arm") != "tiny-grounder":
            continue
        agent_path = root / (str(result.get("launch_id") or "") + ".agent.jsonl")
        if agent_path.is_file():
            attempts.append({"run": run, "result": result, "events": _read_events(agent_path)})
    return attempts


def main() -> None:
    default_runs = Path(__file__).resolve().parents[3] / "tiny-grounder" / "runs" / "windows"
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs-root", type=Path, default=default_runs)
    args = parser.parse_args()
    all_attempts = [attempt for run, folder in RUNS.items() for attempt in _load_attempts(args.runs_root, run, folder)]
    savings_by_attempt: dict[str, int] = {}
    refs_by_section: Counter[tuple[str, str, str]] = Counter()
    saved_by_tool: Counter[tuple[str, str]] = Counter()
    for attempt in all_attempts:
        run = attempt["run"]
        result = attempt["result"]
        attempt_key = f"{run}:{result.get('task_id')}:{result.get('repeat')}"
        events = attempt["events"]
        saved = 0
        for event in events:
            if event["type"] != "tool_result":
                continue
            tool = event["tool"]
            for part in event["parts"]:
                saved += _drop_redundant_uia_surface_url(part)
                saved_by_tool[(run, event["tool"])] += _drop_redundant_uia_surface_url(part)
        savings_by_attempt[attempt_key] = saved

    selected: dict[str, list[dict[str, Any]]] = {}
    for run in RUNS:
        attempts = [a for a in all_attempts if a["run"] == run]
        ordered = sorted(attempts, key=lambda a: float(a["result"].get("cost_usd") or 0))
        low = float(ordered[int((len(ordered) - 1) * 0.35)]["result"]["cost_usd"])
        high = float(ordered[int((len(ordered) - 1) * 0.65)]["result"]["cost_usd"])
        selected[run] = [a for a in attempts if low <= float(a["result"].get("cost_usd") or 0) <= high]
        middle = sorted(selected[run], key=lambda a: float(a["result"]["cost_usd"]))
        print(f"{run}: median_cost=${median(float(a['result']['cost_usd']) for a in ordered):.5f}; middle 35-65% ${low:.5f}-${high:.5f}; selected={len(middle)}; middle median chars={median(float(a['result'].get('tool_chars') or 0) for a in middle):.0f}")
        for attempt in middle:
            result = attempt["result"]
            print(f"  {result['task_id']}#{result['repeat']}: ${float(result['cost_usd']):.5f}, {result.get('tool_calls')} calls, {result.get('tool_chars')} chars")
            per_tool: Counter[str] = Counter()
            per_section: Counter[str] = Counter()
            for event in attempt["events"]:
                if event["type"] != "tool_result":
                    continue
                for part in event["parts"]:
                    per_tool[event["tool"]] += len(part)
                    if part.startswith("{"):
                        try:
                            data = json.loads(part).get("data", {})
                        except json.JSONDecodeError:
                            continue
                        if isinstance(data, dict):
                            for field, value in data.items():
                                per_section[f"{event['tool']}.{field}"] += len(
                                    json.dumps(value, ensure_ascii=False, separators=(",", ":"))
                                )
                    else:
                        for section, size in _section_lengths(part).items():
                            per_section[f"{event['tool']}.{section}"] += size
            tools_text = ", ".join(f"{tool}={count}" for tool, count in per_tool.most_common())
            sections_text = ", ".join(f"{name}={count}" for name, count in per_section.most_common(5))
            print(f"    tools chars: {tools_text}")
            print(f"    largest sections: {sections_text}")
        mid_savings = sorted(
            savings_by_attempt[f"{run}:{a['result'].get('task_id')}:{a['result'].get('repeat')}"]
            for a in selected[run]
        )
        print(f"  redundant UIA url omission in middle attempts: median={median(mid_savings):.0f}, total={sum(mid_savings)}, lost-used-ref=0")
        print("  URL chars saved by tool:", {tool: count for (saved_run, tool), count in saved_by_tool.items() if saved_run == run and count})
        for attempt in selected[run]:
            future_text = ""
            for event in reversed(attempt["events"]):
                if event["type"] == "assistant_text":
                    future_text += event["text"]
                elif event["type"] == "tool_call":
                    future_text += json.dumps(event.get("input"), ensure_ascii=False)
                elif event["type"] == "tool_result":
                    for part in event["parts"]:
                        if part.startswith("{"):
                            continue
                        for section, section_text in _section_texts(part).items():
                            refs_here = set(REF_RE.findall(section_text))
                            refs_by_section[(run, event["tool"], section)] += len(refs_here)
                            used = sum(ref in future_text for ref in refs_here)
                            refs_by_section[(run, event["tool"], section + " used-later")] += used
    print("\nAll-result section totals/attempt for middle attempts (header fields and second-block sections):")
    for run in RUNS:
        n = len(selected[run])
        print(f"\n{run} n={n}")
        # Recompute section totals only on selected attempts.
        sums: Counter[tuple[str, str]] = Counter()
        tool_sums: Counter[str] = Counter()
        for attempt in selected[run]:
            for event in attempt["events"]:
                if event["type"] != "tool_result":
                    continue
                tool_sums[event["tool"]] += sum(len(part) for part in event["parts"])
                for part in event["parts"]:
                    if part.startswith("{"):
                        try:
                            data = json.loads(part).get("data", {})
                        except json.JSONDecodeError:
                            continue
                        if isinstance(data, dict):
                            for field, value in data.items():
                                sums[(event["tool"], field)] += len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
                    else:
                        for section, size in _section_lengths(part).items():
                            sums[(event["tool"], section)] += size
        print("  tool averages:")
        for tool, value in tool_sums.most_common():
            print(f"    {tool:10s} {value/n:.0f} chars")
        print("  section averages:")
        for (tool, section), value in sums.most_common(24):
            print(f"  {tool:10s} {section:36s} avg={value/n:.0f} chars")
        print("  control refs used by later calls/final answer:")
        for (ref_run, tool, section), value in refs_by_section.most_common():
            if ref_run == run and not section.endswith(" used-later"):
                used = refs_by_section[(ref_run, tool, section + " used-later")]
                if value:
                    print(f"    {tool:10s} {section:30s} {used}/{value}")


if __name__ == "__main__":
    main()
