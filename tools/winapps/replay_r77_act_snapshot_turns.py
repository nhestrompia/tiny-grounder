#!/usr/bin/env python3
"""Classify the tool-turn transition from UIA act to snapshot/screenshot in r74/r75."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

from replay_r76_middle_content import REF_RE, RUNS, _load_attempts

try:
    import tiktoken
except ImportError:  # pragma: no cover - optional replay proxy
    tiktoken = None


def _result_by_id(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(event.get("id") or ""): event for event in events if event["type"] == "tool_result"}


def _envelope(event: dict[str, Any] | None) -> dict[str, Any]:
    if event is None or not event.get("parts"):
        return {}
    try:
        value = json.loads(event["parts"][0])
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _classify(data: dict[str, Any], later_used_refs: set[str], receipt_refs: set[str]) -> tuple[str, str]:
    diff = data.get("record_diff") if isinstance(data.get("record_diff"), dict) else {}
    markers = []
    if data.get("window_open") or data.get("windows_opened"):
        markers.append("new_window")
    if data.get("surface_rebound"):
        markers.append("surface_rebound")
    if data.get("dialog_closed"):
        markers.append("dialog_closed")
    if diff.get("page_replaced") or data.get("page_replaced"):
        markers.append("page_replaced")
    if markers:
        return "a", "+".join(markers)
    missing = later_used_refs - receipt_refs
    if missing:
        return "b", f"{len(missing)} later-used ref(s) absent from act receipt"
    has_evidence = bool(
        data.get("confirmed") or data.get("committed") or data.get("readback")
        or data.get("focus_readback") or data.get("state_changes")
    )
    if has_evidence:
        return "c", "act receipt already held state/readback evidence"
    if diff.get("changed") or data.get("changed"):
        return "b", "changed reported without actionable readback"
    return "other", "no transition marker or sufficient receipt evidence"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs-root", type=Path, default=Path(__file__).resolve().parents[3] / "tiny-grounder" / "runs" / "windows")
    args = parser.parse_args()
    aggregate: Counter[tuple[str, str]] = Counter()
    for run, folder in RUNS.items():
        attempts = _load_attempts(args.runs_root, run, folder)
        census: Counter[tuple[str, str]] = Counter()
        by_task: Counter[tuple[str, str, str]] = Counter()
        after_visual: Counter[tuple[str, str]] = Counter()
        refs_by_class: Counter[tuple[str, str, str]] = Counter()
        used_count = 0
        used_refs = 0
        receipt_refs_total = 0
        missing_refs_total = 0
        a_snapshot_refs = 0
        a_snapshot_refs_in_400 = 0
        a_snapshot_pairs_fully_covered = 0
        a_snapshot_prefix_chars = 0
        a_snapshot_prefix_tokens = 0
        a_snapshot_full_chars = 0
        a_snapshot_covered_prefix_chars = 0
        a_snapshot_covered_full_chars = 0
        chars = 0
        calls = 0
        for attempt in attempts:
            events = attempt["events"]
            results = _result_by_id(events)
            tool_calls = [(index, event) for index, event in enumerate(events) if event["type"] == "tool_call"]
            for position, (event_index, call) in enumerate(tool_calls[:-1]):
                if call["tool"] != "act":
                    continue
                _next_index, next_call = tool_calls[position + 1]
                if next_call["tool"] not in {"snapshot", "screenshot"}:
                    continue
                after_index = position + 2
                if after_index < len(tool_calls):
                    following = tool_calls[after_index][1]
                    following_input = following.get("input")
                    encoded_input = json.dumps(following_input, ensure_ascii=False)
                    if following["tool"] == "act" and '"op": "click_at"' in encoded_input:
                        follow_kind = "click_at"
                    elif following["tool"] == "act" and ('"ref"' in encoded_input or '"actions"' in encoded_input):
                        follow_kind = "ref_or_other_act"
                    else:
                        follow_kind = str(following["tool"])
                    after_visual[(next_call["tool"], follow_kind)] += 1
                else:
                    after_visual[(next_call["tool"], "none")] += 1
                act_env = _envelope(results.get(str(call.get("id") or "")))
                act_data = act_env.get("data") if isinstance(act_env.get("data"), dict) else {}
                snapshot_event = results.get(str(next_call.get("id") or ""))
                snap_text = "\n".join(snapshot_event.get("parts", [])) if snapshot_event else ""
                snapshot_refs = set(REF_RE.findall(snap_text))
                later_ref_text = ""
                for _later_index, later_call in tool_calls[position + 2:]:
                    if later_call["tool"] == "snapshot":
                        break
                    later_ref_text += json.dumps(later_call.get("input"), ensure_ascii=False)
                used = {ref for ref in snapshot_refs if ref in later_ref_text}
                act_event = results.get(str(call.get("id") or ""))
                act_text = "\n".join(act_event.get("parts", [])) if act_event else ""
                receipt_refs = set(REF_RE.findall(act_text))
                # Count a ref as new evidence only when the agent had not already seen it
                # earlier in the attempt. Otherwise the snapshot may refresh state, but it
                # did not expose a new target.
                prior_text = "\n".join(
                    part
                    for prior in events[:event_index]
                    if prior.get("type") == "tool_result"
                    for part in prior.get("parts", [])
                )
                prior_refs = set(REF_RE.findall(prior_text))
                newly_exposed_used = used - prior_refs
                category, detail = _classify(act_data, newly_exposed_used, receipt_refs)
                if category == "a" and next_call["tool"] == "snapshot":
                    a_snapshot_full_chars += len(snap_text)
                    prefix_text = snap_text
                    if tiktoken is not None:
                        encoding = tiktoken.get_encoding("cl100k_base")
                        prefix_tokens = encoding.encode(snap_text)[:400]
                        prefix_text = encoding.decode(prefix_tokens)
                        a_snapshot_prefix_chars += len(prefix_text)
                        a_snapshot_prefix_tokens += len(prefix_tokens)
                    a_snapshot_refs += len(newly_exposed_used)
                    prefix_refs = set(REF_RE.findall(prefix_text))
                    a_snapshot_refs_in_400 += len(newly_exposed_used & prefix_refs)
                    pair_covered = bool(newly_exposed_used) and newly_exposed_used <= prefix_refs
                    if used and pair_covered:
                        a_snapshot_pairs_fully_covered += 1
                        a_snapshot_covered_prefix_chars += len(prefix_text)
                        a_snapshot_covered_full_chars += len(snap_text)
                census[(next_call["tool"], category)] += 1
                aggregate[(next_call["tool"], category)] += 1
                by_task[(str(attempt["result"].get("task_id") or "?"), next_call["tool"], category)] += 1
                refs_by_class[(next_call["tool"], category, "used")] += len(newly_exposed_used)
                refs_by_class[(next_call["tool"], category, "already in act")] += len(newly_exposed_used & receipt_refs)
                refs_by_class[(next_call["tool"], category, "missing in act")] += len(newly_exposed_used - receipt_refs)
                calls += 1
                used_count += bool(newly_exposed_used)
                used_refs += len(newly_exposed_used)
                receipt_refs_total += len(newly_exposed_used & receipt_refs)
                missing_refs_total += len(newly_exposed_used - receipt_refs)
                chars += len(snap_text)
        print(f"{run}: {calls} act→snapshot/screenshot pairs; newly exposed next-call refs used {used_count} pairs/{used_refs} refs "
              f"({receipt_refs_total} in act receipts, {missing_refs_total} absent); snapshot text chars={chars}")
        print(f"  class-a act→snapshot: newly exposed later-used refs={a_snapshot_refs}; conservative first-400 cl100k prefix={a_snapshot_refs_in_400}; "
              f"pairs fully covered={a_snapshot_pairs_fully_covered}")
        print(f"  embedding proxy: first-400-token snapshot prefix totals {a_snapshot_prefix_tokens} tokens/{a_snapshot_prefix_chars} chars "
              f"across class-a snapshot transitions; recorded full follow-up snapshots were {a_snapshot_full_chars} chars")
        print(f"  fully-covered pairs: embedded prefix={a_snapshot_covered_prefix_chars} chars; "
              f"recorded follow-up snapshot={a_snapshot_covered_full_chars} chars")
        for key, count in sorted(census.items()):
            print(f"  {key[0]:10s} class {key[1]}: {count}")
        print("  task/tool/category:")
        for key, count in sorted(by_task.items()):
            print(f"    {key[0]} {key[1]} class {key[2]}: {count}")
        print("  next tool after visual observation:")
        for key, count in sorted(after_visual.items()):
            print(f"    {key[0]} → {key[1]}: {count}")
        print("  later-used refs by class:")
        for key, count in sorted(refs_by_class.items()):
            print(f"    {key[0]:10s} class {key[1]} {key[2]}: {count}")
    print("combined:")
    for key, count in sorted(aggregate.items()):
        print(f"  {key[0]:10s} class {key[1]}: {count}")


if __name__ == "__main__":
    main()
