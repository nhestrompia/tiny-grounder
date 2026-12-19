#!/usr/bin/env python3
"""Offline replay of r65 Windows snapshots at smaller UIA budgets.

Rebuilds a synthetic Page from the controls present in each recorded 2400-token result and calls
the production snapshot_data packer. Since r65 logs contain the emitted snapshot, not the complete
UIA tree, this is a lower-bound replay: previously omitted candidates cannot be reconstructed.
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import tiktoken

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server import semantic, snapshot
from grounder_tool.server.refs import SurfaceState
from grounder_tool.server.uia_text_blocks import parse_control_line
from grounder_tool.server.uia_text_blocks import compact_uia_text_blocks
from grounder_tool.server.uia import UIA_CAPABILITIES

HEADING = re.compile(r"^(navigation|other_controls|collections\[\d+\]|find\.matches):$")
SHORT_REF = re.compile(r"\bu[0-9a-z]{2}:[0-9a-z]{3}\b")
COLLECTION_ROW = re.compile(r'^- row ("(?:\\.|[^"\\])*") (\{.*\})$')
CELL_LINE = re.compile(r'^("(?:\\.|[^"\\])*\") (\S+) cell ("(?:\\.|[^"\\])*")(?: (\{.*\}))?$')
ACTION_LINE = re.compile(r'^action (\S+) (\S+) ("(?:\\.|[^"\\])*\")(?: (\{.*\}))?$')


def split_result(result: str) -> tuple[dict[str, Any], dict[str, list[str]]]:
    header, _, body = result.partition("\n")
    envelope = json.loads(header)
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in body.splitlines():
        match = HEADING.fullmatch(line)
        if match:
            current = match.group(1)
            sections.setdefault(current, [])
        elif current is not None:
            sections[current].append(line)
    return envelope, sections


def parse_control_sections(sections: dict[str, list[str]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for section in ("navigation", "other_controls", "find.matches"):
        values = []
        for line in sections.get(section, []):
            if not line.strip():
                continue
            try:
                values.append(parse_control_line(line.strip()))
            except ValueError:
                continue
        out[section] = values
    return out


def _element_from_control(ident: int, control: dict[str, Any]) -> Element | None:
    ref = str(control.get("ref") or "")
    if not ref:
        return None
    role = str(control.get("role") or "unknown")
    kind = str(control.get("kind") or "")
    tag = "treeitem" if kind == "tree" else ("menuitem" if role == "menuitem" else "")
    label = str(control.get("label") or control.get("text") or "")
    context = str(control.get("parent") or control.get("group") or control.get("collection") or "")
    return Element(
        id=ident,
        node_id=ref,
        role=role,
        text=label,
        context=context,
        tag=tag,
        enabled=control.get("enabled") is not False,
        checked=control.get("checked"),
        selected=control.get("selected"),
        expanded=control.get("expanded"),
        focused=control.get("focused") is True,
        value=str(control["value"]) if control.get("value") is not None else None,
        group=str(control.get("group") or ""),
    )


def _collection_rows(lines: list[str], columns: list[str], element_ids: dict[str, int]) -> list[Row]:
    rows = []
    for line in lines:
        if not line.startswith("- row "):
            continue
        pieces = line.split(" | ")
        match = COLLECTION_ROW.fullmatch(pieces[0])
        if not match:
            continue
        label = json.loads(match.group(1))
        attrs = json.loads(match.group(2))
        cells = []
        actions = []
        for piece in pieces[1:]:
            cell = CELL_LINE.fullmatch(piece)
            if cell:
                column = str(json.loads(cell.group(1)))
                ref = element_ids.get(cell.group(2))
                value = json.loads(cell.group(3))
                cells.append(Cell(column=column, text=str(value), ref=ref))
                continue
            action = ACTION_LINE.fullmatch(piece)
            if action and action.group(1) in element_ids:
                actions.append(element_ids[action.group(1)])
        cells_by_column = {cell.column: cell for cell in cells}
        for column in columns:
            cells_by_column.setdefault(column, Cell(column=column))
        rows.append(Row(
            key=str(attrs.get("key") or label),
            cells=[cells_by_column[column] for column in columns] + [cell for column, cell in cells_by_column.items() if column not in columns],
            actions=actions,
        ))
    return rows


def rebuild_page(envelope: dict[str, Any], sections: dict[str, list[str]], task_goal: str) -> tuple[SurfaceState, Page, set[str]]:
    data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
    surface_info = data.get("surface") if isinstance(data.get("surface"), dict) else {}
    controls = parse_control_sections(sections)
    raw_controls = controls["navigation"] + controls["other_controls"]
    # Collection-cell/action refs are also retained in the recorded line block.
    for key in sorted(k for k in sections if k.startswith("collections[")):
        for line in sections[key]:
            for ref in SHORT_REF.findall(line):
                if any(str(item.get("ref") or "") == ref for item in raw_controls):
                    continue
                match = re.search(rf"{re.escape(ref)} (\S+) (\"(?:\\.|[^\"\\])*\")", line)
                if match:
                    raw_controls.append({"ref": ref, "role": match.group(1), "label": json.loads(match.group(2))})

    elements: list[Element] = []
    element_ids: dict[str, int] = {}
    for control in raw_controls:
        ref = str(control.get("ref") or "")
        if not ref or ref in element_ids:
            continue
        element = _element_from_control(len(elements) + 1, control)
        if element is not None:
            elements.append(element)
            element_ids[ref] = element.id

    collections = []
    for index, summary in enumerate(data.get("collections") or []):
        if not isinstance(summary, dict):
            continue
        section = sections.get(f"collections[{index}]", [])
        column_line = next((line for line in section if line.startswith("columns ")), "columns []")
        try:
            columns = [str(column) for column in json.loads(column_line[len("columns "):])]
        except (json.JSONDecodeError, TypeError):
            columns = []
        kind = str(summary.get("kind") or "list")
        if kind not in {"table", "grid", "cards", "list", "key_value"}:
            kind = "list"
        collections.append(Collection(
            id=str(summary.get("id") or summary.get("handle") or f"collection-{index}"),
            kind=kind,
            label=str(summary.get("label") or summary.get("name") or ""),
            columns=[{"id": col, "label": col} for col in columns],
            rows=_collection_rows(section, columns, element_ids),
            coverage=dict(summary.get("coverage") or {}),
        ))

    page = Page(
        page_id="r65-replay",
        url=str(surface_info.get("url") or ""),
        site="",
        title=str(surface_info.get("title") or ""),
        viewport=[1920, 1080],
        doc_size=[1920, 1080],
        elements=elements,
        collections=collections,
    )
    state = SurfaceState(
        id=str(envelope.get("surface") or ""),
        adapter="uia",
        kind=str(surface_info.get("kind") or "desktop.window"),
        revision=int(envelope.get("revision") or 1),
        multi_window=len(data.get("windows") or []) > 1,
        page=page,
    )
    for collection in collections:
        state.handles[collection.id] = collection.id

    # Preserve the recorded short refs while using production relevance ranking, envelope sizing,
    # omission counts and section selection.
    snapshot.ref_for_element = lambda _state, element: element.node_id if element else ""
    semantic.ref_for_element = lambda _state, element: element.node_id if element else ""
    return state, page, {str(item.get("ref")) for item in raw_controls if item.get("ref")}


def server_replay(snapshot_call: dict[str, Any], task_goal: str, budget: int) -> tuple[dict[str, Any], set[str], int]:
    envelope, sections = split_result(str(snapshot_call.get("result") or ""))
    state, page, refs = rebuild_page(envelope, sections, task_goal)
    data = snapshot.snapshot_data(
        state,
        page,
        text=(snapshot_call.get("args") or {}).get("text") or (snapshot_call.get("args") or {}).get("subgoal"),
        root=(snapshot_call.get("args") or {}).get("root"),
        budget=budget,
        capabilities=UIA_CAPABILITIES,
        ranking_text=task_goal,
    )
    original_data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
    for key, value in original_data.items():
        if key not in {"surface", "navigation", "other_controls", "collections", "find", "budget", "omitted", "continuation", "breadcrumb", "active_filters", "active_sort"}:
            data.setdefault(key, value)
    emitted = set(SHORT_REF.findall(json.dumps(data, ensure_ascii=False)))
    output_envelope = {
        "surface": state.id,
        "revision": state.revision,
        "kind": "snapshot",
        "data": data,
    }
    compacted, plain = compact_uia_text_blocks(output_envelope)
    serialized = json.dumps(compacted, ensure_ascii=False, separators=(",", ":"))
    if plain:
        serialized += "\n" + plain
    return data, emitted, len(tiktoken.get_encoding("cl100k_base").encode(serialized))


def _refs(value: Any) -> set[str]:
    return set(SHORT_REF.findall(json.dumps(value, ensure_ascii=False)))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--logs", type=Path, required=True, help="r65 N logs directory")
    parser.add_argument("--tasks", type=Path, default=Path("demo/winapps/devset.json"))
    parser.add_argument("--out", type=Path, help="write JSON replay summary")
    args = parser.parse_args()
    from demo.winapps.model import load_tasks

    tasks = {task.id: task for task in load_tasks(args.tasks)}
    enc = tiktoken.get_encoding("cl100k_base")
    tool_tokens: Counter[str] = Counter()
    tool_calls: Counter[str] = Counter()
    section_tokens: Counter[str] = Counter()
    attempts: dict[str, list[dict[str, Any]]] = defaultdict(list)
    budget_token_savings: Counter[int] = Counter()
    simulated_default_tokens = 0
    simulated_tokens_at_budget: dict[int, Counter[str]] = {budget: Counter() for budget in (600, 1000, 1500)}
    baseline_ref_matches = Counter()
    baseline_ref_totals = Counter()
    baseline_exact_snapshots = Counter()
    baseline_snapshot_counts = Counter()
    valid_snapshot_calls = 0

    for path in sorted(args.logs.glob("*.server.jsonl")):
        calls = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") != "call":
                continue
            result = str(event.get("result") or "")
            name = str(event.get("name") or "other")
            event["result"] = result
            calls.append(event)
            tool_calls[name] += 1
            tool_tokens[name] += len(enc.encode(result))
            if name == "snapshot":
                try:
                    envelope, sections = split_result(result)
                    snapshot_data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
                    if envelope.get("kind") != "snapshot" or not isinstance(snapshot_data.get("budget"), dict):
                        continue
                except (json.JSONDecodeError, IndexError):
                    continue
                valid_snapshot_calls += 1
                header = result.split("\n", 1)[0]
                section_tokens["snapshot_envelope"] += len(enc.encode(header))
                for section, lines in sections.items():
                    label = "snapshot_collections" if section.startswith("collections[") else f"snapshot_{section.replace('.', '_')}"
                    section_tokens[label] += len(enc.encode(section + ":\n" + "\n".join(lines)))
        task_id = path.name.split("__")[-2] if "__" in path.name else ""
        # File names are <agent>__<arm>__<task>__<repeat>__<launch>.server.jsonl.
        parts = path.name.split("__")
        task_id = parts[-3] if len(parts) >= 5 else ""
        attempts[task_id].append({"path": path, "calls": calls})

    budget_rows = []
    budgets = (600, 1000, 1500)
    for task_id, run_list in sorted(attempts.items()):
        counts = {budget: {"cut_used": 0, "cut_used_find_label": 0, "cut_used_find_query_observed": 0, "cut_instances": 0} for budget in budgets}
        cut_details: dict[int, list[dict[str, Any]]] = {budget: [] for budget in budgets}
        for run in run_list:
            calls = run["calls"]
            for index, call in enumerate(calls):
                if call.get("name") != "snapshot":
                    continue
                task_goal = str(getattr(tasks.get(task_id), "goal", ""))
                try:
                    _env, _sections = split_result(call["result"])
                    if _env.get("kind") != "snapshot" or not isinstance((_env.get("data") or {}).get("budget"), dict):
                        continue
                    base_refs = _refs(call["result"])
                    replay_2400 = server_replay(call, task_goal, 2400)
                    simulated_default_tokens += replay_2400[2]
                    baseline_snapshot_counts[task_id] += 1
                    baseline_ref_totals[task_id] += len(base_refs)
                    baseline_ref_matches[task_id] += len(base_refs & replay_2400[1])
                    if base_refs == replay_2400[1]:
                        baseline_exact_snapshots[task_id] += 1
                    lowered = {budget: server_replay(call, task_goal, budget) for budget in budgets}
                    for budget in budgets:
                        budget_token_savings[budget] += replay_2400[2] - lowered[budget][2]
                        estimate = int(lowered[budget][0].get("budget", {}).get("estimated_tokens", 0))
                        simulated_tokens_at_budget[budget]["tokens"] += lowered[budget][2]
                        simulated_tokens_at_budget[budget]["snapshots"] += 1
                        if estimate > budget:
                            simulated_tokens_at_budget[budget]["over_budget"] += 1
                except Exception as exc:
                    for budget in budgets:
                        counts[budget].setdefault("replay_errors", 0)
                        counts[budget]["replay_errors"] += 1
                    continue
                later = []
                for later_call in calls[index + 1:]:
                    if later_call.get("name") == "snapshot":
                        break
                    used = _refs(later_call.get("args") or {})
                    if used:
                        later.append((later_call, used))
                used_after = set().union(*(refs for _call, refs in later)) if later else set()
                used_after &= base_refs
                for budget in budgets:
                    cut = used_after - lowered[budget][1]
                    counts[budget]["cut_used"] += len(cut)
                    counts[budget]["cut_instances"] += len(cut)
                    labels = {}
                    _envelope, sections = split_result(call["result"])
                    for section in ("navigation", "other_controls"):
                        for item in parse_control_sections(sections)[section]:
                            if item.get("ref") in cut:
                                labels[str(item.get("ref"))] = str(item.get("label") or "")
                    find_queries = [
                        str((c.get("args") or {}).get("text") or (c.get("args") or {}).get("subgoal") or "").strip().casefold()
                        for c, _ in later if c.get("name") == "find"
                    ]
                    find_queries = [query for query in find_queries if len(query) >= 3]
                    observed = sum(1 for ref, label in labels.items() if label and any(label.casefold() in query or query in label.casefold() for query in find_queries))
                    counts[budget]["cut_used_find_query_observed"] += observed
                    for ref in sorted(cut):
                        label = labels.get(ref, "")
                        found_by_find = bool(label and any(label.casefold() in query or query in label.casefold() for query in find_queries))
                        label_search_found = False
                        if label:
                            query_call = dict(call)
                            query_call["args"] = {**(call.get("args") or {}), "text": label}
                            query_data, _query_refs, _query_tokens = server_replay(query_call, task_goal, 2400)
                            label_search_found = any(
                                isinstance(match, dict) and str(match.get("ref") or "") == ref
                                for match in (query_data.get("find") or {}).get("matches", [])
                            )
                            counts[budget]["cut_used_find_label"] += int(label_search_found)
                        cut_details[budget].append({
                            "ref": ref,
                            "label": label,
                            "find_query_same_interval": find_queries,
                            "find_label_query_observed": found_by_find,
                            "find_label_replay_returns_ref": label_search_found,
                            "task_goal_mentions_label": bool(label and label.casefold() in task_goal.casefold()),
                        })
        for budget in budgets:
            counts[budget]["attempts"] = len(run_list)
            counts[budget]["cut_refs"] = cut_details[budget]
        budget_rows.append({"task": task_id, "budgets": counts})

    totals = sum(tool_tokens.values())
    section_total = sum(section_tokens.values())
    output = {
        "encoding": "tiktoken cl100k_base proxy",
        "logs": str(args.logs),
        "calls_by_tool": dict(tool_calls),
        "valid_snapshot_results": valid_snapshot_calls,
        "tokens_by_tool": dict(tool_tokens),
        "total_result_tokens": totals,
        "tool_shares_percent": {key: 100 * value / totals for key, value in tool_tokens.items()},
        "snapshot_section_tokens": dict(section_tokens),
        "snapshot_sections_total": section_total,
        "snapshot_section_shares_percent": {key: 100 * value / section_total for key, value in section_tokens.items()},
        "replay_2400_ref_match_percent_by_task": {
            task: (100 * baseline_ref_matches[task] / baseline_ref_totals[task] if baseline_ref_totals[task] else None)
            for task in sorted(baseline_ref_totals)
        },
        "baseline_exact_ref_snapshot_counts": {
            task: {"exact": baseline_exact_snapshots[task], "snapshots": baseline_snapshot_counts[task]}
            for task in sorted(baseline_snapshot_counts)
        },
        "simulated_cl100k_tokens_by_budget": {str(budget): dict(values) for budget, values in simulated_tokens_at_budget.items()},
        "simulated_cl100k_tokens_saved_from_snapshot_results": {str(budget): budget_token_savings[budget] for budget in budgets},
        "simulated_cl100k_tokens_at_default_2400": simulated_default_tokens,
        "budget_rows": budget_rows,
    }
    rendered = json.dumps(output, indent=2, ensure_ascii=False)
    if args.out:
        args.out.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
