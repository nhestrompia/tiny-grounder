"""Replay the three shipped ranking paths on the frozen offline relevance probe."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import median
from unittest.mock import patch

from grounder.records import Page
from grounder_tool.server import snapshot
from grounder_tool.server.find_text import find_text_data
from grounder_tool.server.navigation_model import RulesEdgeRanker
from grounder_tool.server.refs import SurfaceState
from grounder_tool.server.semantic import navigation_edges, semantic_collection_names
from grounder_tool.server.view import ViewService

CALLS = ("snapshot", "find", "open")
SLICES = ("all", "literal", "paraphrase", "icon")


class Capture:
    def __init__(self, path: Path):
        self.page = Page.from_dict(json.loads(path.read_text())["page"])
        self.state = SurfaceState("probe", "captured", "window", revision=1)
        self.views = ViewService(lambda _: self.page)
        self.views.remember_handles(self.state, self.page, "")
        self.edges = navigation_edges(self.page, self.state)
        self.nodes = {e.node_id: f"e:{e.id}" for e in self.page.elements if e.node_id}
        names = semantic_collection_names(self.page)
        handles = {cid: handle for handle, cid in self.state.handles.items()}
        self.rows = defaultdict(list)
        for i, collection in enumerate(self.page.collections):
            for j, row in enumerate(collection.rows):
                row_id = f"r:{i}:{j}"
                self.rows["snapshot", names[collection.id], row.key].append(row_id)
                self.rows["find", handles.get(collection.id, collection.id), row.key].append(row_id)

    def project(self, call, payloads):
        ids = []
        for payload in payloads:
            if "row_key" in payload:
                ids.extend(self.rows[call, payload.get("collection"), payload["row_key"]])
            elif cid := self.nodes.get((payload.get("ref") or "").split(":", 2)[-1]):
                ids.append(cid)
        return list(dict.fromkeys(ids))

    def replay(self, call, query):
        if call == "open":
            rank = RulesEdgeRanker().rank(query, self.edges, (query,))
            return {"rank": list(dict.fromkeys(f"e:{item.edge.element_id}" for item in rank))}
        if call == "find":
            return {
                f"top{k}": self.project(call, find_text_data(self.state, self.page, query, k)["matches"])
                for k in (5, 10)
            }

        made = []
        candidate_type = snapshot._Candidate

        def remember(*args, **kwargs):
            candidate = candidate_type(*args, **kwargs)
            made.append(candidate)
            return candidate

        with patch.object(snapshot, "_Candidate", remember):
            data = snapshot.snapshot_data(self.state, self.page, text=query, budget=500, view_service=self.views)
        sections = ("find_matches", "navigation", "other_controls")
        ranked = sorted(made, key=lambda c: c.priority)
        return {
            "rank": self.project(call, (c.value for c in ranked if c.section in sections)),
            "kept": self.project(call, [*data.get("find", {}).get("matches", []), *data.get("navigation", []), *data.get("other_controls", [])]),
            "snapshot_tokens": data["budget"]["estimated_tokens"],
            "over_budget": bool(data.get("omitted") or data["budget"].get("exceeded", False)),
            "lexical_confidence": max((-c.priority[0] for c in ranked), default=0),
        }


def baseline(item):
    rule = item["rules"]
    return {
        key: list(dict.fromkeys(cid for cid, _ in result)) if key in {"rank", "top5", "top10"} else result
        for key, result in rule.items()
        if key in {"rank", "top5", "top10", "kept", "snapshot_tokens"}
    }


def recall(rows, side, k=None):
    total = 0.0
    for row in rows:
        result = row[side]
        relevant = set(row["relevant_ids"])
        ids = result["kept"] if k is None else result[f"top{k}"] if f"top{k}" in result else result["rank"][:k]
        total += len(relevant.intersection(ids)) / len(relevant)
    return 100 * total / len(rows)


def tokens(rows, side):
    values = sorted(row[side]["snapshot_tokens"] for row in rows)
    return f"{median(values):g} / {values[(95 * len(values) + 99) // 100 - 1]} / {max(values)}"


def report(rows, title):
    print(f"\n{title}\n")
    print("| Call | Slice | N+ | R@5 before -> after | R@10 before -> after |")
    print("|---|---|---:|---:|---:|")
    for call in CALLS:
        for slice_name in SLICES:
            positive = [
                row for row in rows
                if row["call"] == call and row["relevant_ids"] and (slice_name == "all" or row["slice"] == slice_name)
            ]
            if positive:
                r5, r10 = (" -> ".join(f"{recall(positive, side, k):.1f}" for side in ("before", "after")) for k in (5, 10))
                print(f"| {call} | {slice_name} | {len(positive)} | {r5} | {r10} |")

    print("\nSnapshot replies at 500 tokens, sizes are median / p95 / max.\n")
    print("| Slice | N | Tokens before | Tokens after | Kept recall before -> after |")
    print("|---|---:|---:|---:|---:|")
    for slice_name in SLICES:
        group = [
            row for row in rows if row["call"] == "snapshot" and (slice_name == "all" or row["slice"] == slice_name)
        ]
        if group:
            positive = [row for row in group if row["relevant_ids"]]
            kept = " -> ".join(f"{recall(positive, side):.1f}" for side in ("before", "after"))
            print(f"| {slice_name} | {len(group)} | {tokens(group, 'before')} | {tokens(group, 'after')} | {kept} |")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("probe_dir", type=Path, help="Directory with the original items.jsonl and captures/")
    parser.add_argument("--split", choices=("fixture", "public", "all"), default="fixture")
    args = parser.parse_args()
    items = [json.loads(line) for line in (args.probe_dir / "items.jsonl").read_text().splitlines()]
    captures = {}
    rows = []
    for item in items:
        split = "public" if item["source"].startswith("https:") else "fixture"
        call, name = item["call"], item["capture"]
        if call not in CALLS or args.split not in (split, "all"):
            continue
        if name not in captures:
            captures[name] = Capture(args.probe_dir / "captures" / f"{name}.json")
        rows.append({
            "call": call, "slice": item["slice"], "split": split, "relevant_ids": item["relevant_ids"],
            "before": baseline(item), "after": captures[name].replay(call, item["query"]),
        })
    for split in ("fixture", "public"):
        group = [row for row in rows if row["split"] == split]
        if group:
            report(group, "Fixtures" if split == "fixture" else "Public pages (held out)")
    if args.split == "all":
        report(rows, "Combined")


if __name__ == "__main__":
    main()
