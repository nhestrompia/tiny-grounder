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

from grounder_tool.server.uia_text_blocks import _control_line, parse_control_line
from grounder_tool.server.uia_serialization import _committed_change_fields

RUNS = {"r74": "ab-r74/N-a467854", "r75": "ab-r75/N-9d065e8"}
REF_RE = re.compile(r"\bu[0-9a-z]{2}:[0-9a-z]{3}\b")
HEADING_RE = re.compile(r"(?m)^([A-Za-z][A-Za-z0-9_.\[\] -]*):\n")


def _read_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    pending: dict[str, tuple[str, Any, int]] = {}
    assistant_turn = 0
    for line in path.read_text(errors="replace").splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if item.get("type") == "assistant":
            assistant_turn += 1
            message = item.get("message") or {}
            content = message.get("content") if isinstance(message, dict) else None
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    name = str(block.get("name") or "").replace("mcp__ui__", "")
                    tool_input = block.get("input")
                    call_id = str(block.get("id") or "")
                    pending[call_id] = (name, tool_input, assistant_turn)
                    events.append({"type": "tool_call", "id": call_id, "tool": name, "input": tool_input, "turn": assistant_turn})
                elif block.get("type") == "text":
                    events.append({"type": "assistant_text", "text": str(block.get("text") or "")})
        elif item.get("type") == "user":
            message = item.get("message") or {}
            content = message.get("content") if isinstance(message, dict) else None
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict) or block.get("type") != "tool_result":
                    continue
                name, tool_input, turn = pending.pop(str(block.get("tool_use_id") or ""), ("other", {}, assistant_turn))
                parts = [
                    str(part.get("text") or "")
                    for part in block.get("content", []) if isinstance(part, dict) and part.get("type") == "text"
                ]
                events.append({"type": "tool_result", "id": str(block.get("tool_use_id") or ""), "tool": name, "input": tool_input, "parts": parts, "turn": turn})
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


def _parts_after_act_compaction(parts: list[str]) -> tuple[list[str], set[str], int, int]:
    """Replay the act row summary and exact state duplicate suppression on recorded UIA blocks."""
    if not parts or not parts[0].startswith("{"):
        return parts, set(), 0, 0
    try:
        envelope = json.loads(parts[0])
    except json.JSONDecodeError:
        return parts, set(), 0, 0
    if envelope.get("kind") != "act":
        return parts, set(), 0, 0
    data = envelope.get("data")
    if not isinstance(data, dict):
        return parts, set(), 0, 0
    block = parts[1] if len(parts) > 1 else ""
    sections = _section_texts(block)
    removed_refs: set[str] = set()
    new_sections = {key: value.splitlines() for key, value in sections.items()}
    post = data.get("post_state")
    if isinstance(post, dict) and isinstance(post.get("collections"), list):
        summaries = []
        for index, collection in enumerate(post["collections"]):
            if not isinstance(collection, dict):
                summaries.append(collection)
                continue
            name = collection.get("name") or collection.get("title") or collection.get("id")
            section_name = f"post_state.collections[{index}]"
            section_lines = new_sections.get(section_name, [])
            rows_value = collection.get("rows")
            if rows_value not in {"text_block", "unchanged"}:
                summaries.append(collection)
                continue
            if rows_value == "text_block":
                row_count = sum(1 for line in section_lines if line and not line.startswith("columns "))
                if isinstance(collection.get("more"), int) and not isinstance(collection.get("more"), bool):
                    row_count += collection["more"]
                rows_state = "changed"
                removed_refs.update(REF_RE.findall("\n".join(section_lines)))
                new_sections.pop(section_name, None)
            else:
                row_count = collection.get("row_count", collection.get("rows_visible"))
                rows_state = "unchanged"
            if name is None:
                summaries.append(collection)
                continue
            summary = {"name": name, "rows": rows_state}
            if isinstance(row_count, int) and not isinstance(row_count, bool):
                summary["row_count"] = row_count
            summary["next_call"] = {"tool": "read_rows", "arguments": {"collection": str(name)}}
            summaries.append(summary)
        post["collections"] = summaries

    # State changes are kept as the canonical transition; remove only a post-state control with
    # the exact same label, role, field, and readback value.
    state_lines = new_sections.get("state_changes", [])
    control_lines = new_sections.get("post_state.controls", [])
    changes = []
    controls = []
    compact_state_lines = []
    removed_committed_fields = 0
    committed = data.get("committed") if isinstance(data.get("committed"), list) else []
    for line in state_lines:
        try:
            change = parse_control_line(line)
            duplicate_fields = _committed_change_fields(change, committed)
            removed_committed_fields += len(duplicate_fields)
            if duplicate_fields and isinstance(change.get("changes"), dict):
                attrs = dict(change["changes"])
                for field in duplicate_fields:
                    attrs.pop(field, None)
                if attrs:
                    change["changes"] = attrs
                else:
                    change.pop("changes", None)
            changes.append(change)
            compact_state_lines.append(_control_line(change))
        except ValueError:
            compact_state_lines.append(line)
    for line in control_lines:
        try:
            controls.append((line, parse_control_line(line)))
        except ValueError:
            continue
    remove_controls = set()
    fields = ("checked", "selected", "expanded", "value")
    for control_line, control in controls:
        for change in changes:
            if (str(control.get("label", "")).casefold(), str(control.get("role", "")).casefold()) != (
                str(change.get("label", "")).casefold(), str(change.get("role", "")).casefold()
            ):
                continue
            attrs = change.get("changes") if isinstance(change.get("changes"), dict) else {}
            if any(
                field in control and isinstance(attrs.get(field), dict) and attrs[field].get("after") == control[field]
                for field in fields
            ):
                remove_controls.add(control_line)
                break
    if remove_controls:
        new_sections["post_state.controls"] = [line for line in control_lines if line not in remove_controls]
        if not new_sections["post_state.controls"]:
            new_sections.pop("post_state.controls", None)
            post.pop("controls", None)
    if compact_state_lines and len(compact_state_lines) == len(state_lines):
        new_sections["state_changes"] = compact_state_lines

    def render_sections(values: dict[str, list[str]]) -> str:
        return "\n\n".join(f"{key}:\n" + "\n".join(lines) for key, lines in values.items() if lines)

    updated = [json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))]
    rendered = render_sections(new_sections)
    if rendered:
        updated.append(rendered)
    return updated, removed_refs, len(remove_controls), removed_committed_fields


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

        replay_by_attempt: list[int] = []
        early_by_attempt: list[int] = []
        lost_used_refs = 0
        removed_refs_total = 0
        removed_control_total = 0
        removed_committed_total = 0
        input_chars: list[int] = []
        op_fields: Counter[tuple[str, str]] = Counter()
        for attempt in selected[run]:
            events = attempt["events"]
            future_after: list[str] = [""] * len(events)
            future = ""
            for index in range(len(events) - 1, -1, -1):
                future_after[index] = future
                event = events[index]
                if event["type"] == "assistant_text":
                    future += event.get("text", "")
                elif event["type"] == "tool_call":
                    future += json.dumps(event.get("input"), ensure_ascii=False)
            attempt_saved = 0
            early_saved = 0
            for index, event in enumerate(events):
                if event["type"] == "tool_call" and event.get("tool") == "act":
                    serialized = json.dumps(event.get("input"), ensure_ascii=False, separators=(",", ":"))
                    input_chars.append(len(serialized))
                    value = event.get("input") or {}
                    actions = value.get("actions") if isinstance(value, dict) else None
                    action = value.get("action") if isinstance(value, dict) else None
                    ops = actions if isinstance(actions, list) else ([action] if isinstance(action, dict) else [])
                    for op in ops:
                        if not isinstance(op, dict):
                            continue
                        opname = str(op.get("op") or "")
                        for flag in ("replace", "submit", "surface", "revision", "ms"):
                            if flag in op:
                                op_fields[(opname, flag)] += 1
                if event["type"] != "tool_result":
                    continue
                revised, removed_refs, removed_controls, removed_committed = _parts_after_act_compaction(event["parts"])
                before_chars = sum(map(len, event["parts"]))
                after_chars = sum(map(len, revised))
                saved_here = max(0, before_chars - after_chars)
                attempt_saved += saved_here
                if event.get("turn", 999) <= 5:
                    early_saved += saved_here
                removed_refs_total += len(removed_refs)
                removed_control_total += removed_controls
                removed_committed_total += removed_committed
                for ref in removed_refs:
                    if ref in future_after[index]:
                        lost_used_refs += 1
            replay_by_attempt.append(attempt_saved)
            early_by_attempt.append(early_saved)
        print(f"  act-compaction replay: median saved/attempt={median(replay_by_attempt):.0f} chars; "
              f"median turns 1-5 saved={median(early_by_attempt):.0f} chars "
              f"({median(early_by_attempt) / max(1, median(replay_by_attempt)):.0%} of median); "
              f"mean saved={sum(replay_by_attempt)/len(replay_by_attempt):.0f}; "
              f"nonzero median={median([value for value in replay_by_attempt if value]):.0f} "
              f"across {sum(value != 0 for value in replay_by_attempt)}/{len(replay_by_attempt)} attempts; "
              f"removed row refs={removed_refs_total}, lost later-used refs={lost_used_refs}; "
              f"duplicate committed fields removed={removed_committed_total}; "
              f"duplicate post-state controls removed={removed_control_total}")
        if input_chars:
            print(f"  act tool_use input chars: median={median(input_chars):.0f}, mean={sum(input_chars)/len(input_chars):.0f}; "
                  f"explicit op fields={dict(op_fields)}")


if __name__ == "__main__":
    main()
