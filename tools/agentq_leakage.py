"""Leakage keys and audit helpers for the agent-query training mixture.

The audit is deliberately exact and conservative in the sense required by the agentq experiment:
page ids, site names, and normalised query strings in a training JSONL must not appear in any
evaluation set. It does not try to judge semantic similarity; content near-duplicates are the job
of the older corpus-wide audit in tools/leakage_audit.py.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parent.parent

REGRESSION_EXAMPLES = {
    "guirilla-test-unseen-apps": ROOT / "data/guirilla/examples/test_unseen_apps.jsonl",
    "nextstep-mac-test-v2": ROOT / "data/nextstep/mac_test_v2.jsonl",
    "heldout-select": ROOT / "data/heldout/select.jsonl",
    "web-test": ROOT / "data/examples/test.jsonl",
}
REGRESSION_PAGE_DIRS = {
    "guirilla-test-unseen-apps": [ROOT / "data/guirilla/pages/test"],
    "nextstep-mac-test-v2": [ROOT / "data/nextstep/pages_mac_test_v2"],
    "heldout-select": [ROOT / "data/heldout/pages/test"],
    "web-test": [ROOT / "data/pages/test"],
}
TRAIN_PAGE_DIRS = [
    ROOT / "data/pages/train",
    ROOT / "data/pages/dev",
    ROOT / "data/pages_ax/train",
    ROOT / "data/pages_s2ax/train",
    ROOT / "data/deskforge/pages/train",
    ROOT / "data/deskforge/pages/dev",
    ROOT / "data/mind2web/pages/train",
    ROOT / "data/groundcua/pages",
    ROOT / "data/agentnet/pages",
    ROOT / "data/nextstep/pages_mac_train_v2",
    ROOT / "data/realq/pages",
    ROOT / "data/agentq/pages",
]


def norm_query(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().casefold())


def read_jsonl(path: Path) -> Iterable[dict]:
    if not path.exists():
        return
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


@dataclass
class EvalKeys:
    page_ids: set[str] = field(default_factory=set)
    sites: set[str] = field(default_factory=set)
    queries: set[str] = field(default_factory=set)
    counts: dict[str, dict[str, int]] = field(default_factory=dict)

    def add(self, name: str, page_ids: Iterable[str] = (), sites: Iterable[str] = (), queries: Iterable[str] = ()) -> None:
        p, s, q = set(page_ids), {x for x in sites if x}, {norm_query(x) for x in queries if norm_query(x)}
        self.page_ids |= p
        self.sites |= s
        self.queries |= q
        self.counts[name] = {"page_ids": len(p), "sites": len(s), "queries": len(q)}


def page_id_from_path(path: Path) -> str:
    name = path.name
    return name[:-len(".json.gz")] if name.endswith(".json.gz") else path.stem


def scan_page_dirs(dirs: Iterable[Path]) -> dict[str, str]:
    """page_id -> site for page files, using the directory layout without decompressing pages."""
    out: dict[str, str] = {}
    for directory in dirs:
        if not directory.exists():
            continue
        for path in directory.glob("*/*.json.gz"):
            out.setdefault(page_id_from_path(path), path.parent.name)
    return out


def webarena_task_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    import yaml

    rows = yaml.safe_load(path.read_text(encoding="utf-8"))
    return rows if isinstance(rows, list) else []


def task_objective(goal: str) -> str:
    match = re.search(r"\*\*Task Objective:\*\*\s*`([^`]+)`", goal or "")
    return match.group(1).strip() if match else ""


def webarena_log_queries(root: Path) -> list[str]:
    queries: list[str] = []
    for directory in (root / "runs/webarena/pilot/logs", root / "runs/webarena/smoke/logs", root / "runs/webarena/selftest/logs"):
        for path in sorted(directory.glob("*.server.jsonl")) if directory.exists() else []:
            for row in read_jsonl(path):
                if row.get("name") not in {"find", "observe"}:
                    continue
                args = row.get("args") or {}
                queries.extend(str(args.get(key) or "") for key in ("query", "goal"))
    return queries


def eval_keys(root: Path = ROOT) -> EvalKeys:
    keys = EvalKeys()
    wa_path = root / "runs/grounding/webarena-dev-examples.jsonl"
    wa_rows = list(read_jsonl(wa_path))
    keys.add(
        "webarena-fresh-dev",
        (row.get("page_id", "") for row in wa_rows),
        (str((row.get("metadata") or {}).get("site") or "") for row in wa_rows),
        (row.get("query", "") for row in wa_rows),
    )
    wa_pages = scan_page_dirs([root / "runs/grounding/pages/webarena-dev"])
    keys.add("webarena-fresh-dev-pages", wa_pages, wa_pages.values(), ())

    # The entire WebArena benchmark is evaluation-only: task definitions, the canonical
    # webarena-verified dataset, and every logged find/observe query from pilot/smoke/selftest runs.
    wa_task_queries: list[str] = []
    wa_sites: set[str] = set()
    for task_file in sorted((root / "demo").glob("tasks_wa*.yaml")):
        rows = webarena_task_rows(task_file)
        wa_sites.update(str(row.get("site") or "") for row in rows)
        for row in rows:
            goal = str(row.get("goal") or "")
            wa_task_queries.extend((goal, task_objective(goal)))
    keys.add("webarena-task-definitions", (), sorted(wa_sites), wa_task_queries)

    dataset_path = root / "runs/webarena/webarena-verified/assets/dataset/webarena-verified.json"
    if dataset_path.exists():
        dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
        keys.add(
            "webarena-verified-dataset",
            (),
            (site for row in dataset for site in row.get("sites", [])),
            (part for row in dataset for part in (row.get("intent", ""), row.get("intent_template", ""))),
        )
    keys.add("webarena-agent-run-queries", (), (), webarena_log_queries(root))

    for name, path in REGRESSION_EXAMPLES.items():
        rows = list(read_jsonl(path))
        keys.add(name, (row.get("page_id", "") for row in rows), (), (row.get("query", "") for row in rows))
    for name, dirs in REGRESSION_PAGE_DIRS.items():
        pages = scan_page_dirs(dirs)
        keys.add(f"{name}-pages", pages, pages.values(), ())
    return keys


def train_page_index(root: Path = ROOT, extra_dirs: Iterable[Path] = ()) -> dict[str, str]:
    return scan_page_dirs([*TRAIN_PAGE_DIRS, *extra_dirs])


def audit_examples(paths: Iterable[Path], keys: EvalKeys | None = None, page_index: dict[str, str] | None = None,
                   root: Path = ROOT) -> dict:
    """Exact page-id/site/query overlap of JSONL example files with every evaluation key set."""
    keys = keys or eval_keys(root)
    page_index = page_index if page_index is not None else train_page_index(root)
    overlaps = {"page_ids": {}, "sites": {}, "queries": {}}
    totals: dict[str, int] = {}
    missing_pages: dict[str, int] = {}
    for path in paths:
        name = str(path)
        totals[name] = 0
        missing_pages[name] = 0
        for row in read_jsonl(path):
            totals[name] += 1
            page_id = str(row.get("page_id", ""))
            query = norm_query(str(row.get("query", "")))
            site = page_index.get(page_id, "")
            if not site:
                missing_pages[name] += 1
            if page_id in keys.page_ids:
                overlaps["page_ids"].setdefault(page_id, {"file": name, "query": row.get("query", "")})
            if site and site in keys.sites:
                overlaps["sites"].setdefault(site, {"file": name, "page_id": page_id})
            if query in keys.queries:
                overlaps["queries"].setdefault(query, {"file": name, "page_id": page_id})
    return {
        "ok": not any(overlaps.values()),
        "totals": totals,
        "missing_page_metadata": missing_pages,
        "eval_counts": keys.counts,
        "overlap_counts": {kind: len(values) for kind, values in overlaps.items()},
        "overlaps": {kind: dict(list(values.items())[:20]) for kind, values in overlaps.items()},
    }


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("examples", nargs="+", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = audit_examples(args.examples)
    text = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    print(text, end="")
    if not result["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
