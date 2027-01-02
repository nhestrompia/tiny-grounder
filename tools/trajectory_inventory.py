"""Inventory recorded agent runs across worktrees for planner training (Step 0 of the local agent plan).

Reads benchmark result records (``results.jsonl`` rows and per-run ``logs/<run_id>.json`` files) under each
root's ``runs/`` directory, attaches the agent transcript when one exists, deduplicates identical
transcripts across worktrees by content hash, and classifies each run by platform, tool, split and
outcome. Held-out material (WebArena TEST, Windows Agent Arena, macOSWorld) is marked excluded, so no
training example can be derived from it.

Writes ``manifest.json`` (counts), ``runs.jsonl`` (one row per distinct run: paths, labels and the short final
answer, no transcript contents) and ``dropped.jsonl`` (every record that did not become a row, with the reason) to
``--out``. Keep the output under ``runs/``, which is not committed.
"""
from __future__ import annotations

import argparse
import collections
import glob
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Iterable, Iterator

DEFAULT_ROOT_GLOBS = (
    str(Path.home() / "Projects/tiny-grounder*"),
    str(Path.home() / ".t3/worktrees/tiny-grounder/*"),
)
INVENTORY_VERSION = 2  # 2: dropped.jsonl, answer, record split/family and tool commit stamps on each row
COMMIT_IN_PATH = re.compile(r"(?:^|[-_/])([0-9a-f]{7,40})(?:$|[-_/])")
TINY_TOOLS = {"grounder", "tiny-grounder", "tiny", "tg", "find", "top20", "small", "full"}
HELD_OUT_MARKERS = ("test30", "webarena-test", "/test/", "waa", "macosworld", "heldout", "held-out", "held_out")


def roots_from(globs: Iterable[str]) -> list[Path]:
    seen: dict[str, Path] = {}
    for pattern in globs:
        for path in glob.glob(pattern):
            runs = Path(path) / "runs"
            if runs.is_dir():
                seen.setdefault(os.path.realpath(runs), Path(path))
    return sorted(seen.values())


def read_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict):
                    yield row
    except OSError:
        return


def records(root: Path) -> Iterator[tuple[Path, dict[str, Any]]]:
    """(directory the record belongs to, record) for every result row under root/runs."""
    for path in (root / "runs").rglob("results.jsonl"):
        for row in read_jsonl(path):
            yield path.parent, row
    for path in (root / "runs").rglob("logs/*.json"):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(row, dict) and ("task_id" in row or "task" in row):
            row.setdefault("run_id", path.stem)
            yield path.parent.parent, row


def agent_log_for(base: Path, row: dict[str, Any]) -> Path | None:
    candidates = []
    if isinstance(row.get("agent_log"), str) and row["agent_log"]:
        candidates += [Path(row["agent_log"]), base / row["agent_log"], base / "logs" / row["agent_log"]]
    run_id = str(row.get("run_id") or "")
    if run_id:
        candidates += [base / "logs" / f"{run_id}.agent.jsonl", base / f"{run_id}.agent.jsonl"]
    launch_id = str(row.get("launch_id") or "")
    if launch_id and str(row.get("agent_kind") or "") == "planner":
        # a planner run (the session runner has no agent transcript): its trace holds every decision and receipt
        candidates += [base / "logs" / f"{launch_id}.planner.jsonl"]
    for path in candidates:
        if path.is_file():
            return path
    return None


def platform_of(suite_path: str, row: dict[str, Any]) -> str:
    text = suite_path.casefold()
    if "windows" in text or "winapps" in text or str(row.get("task_id", "")).startswith(("dev-", "v2-")) and "win" in text:
        return "windows"
    if "mac" in text:
        return "mac"
    return "web"


def tool_of(row: dict[str, Any], suite_path: str) -> str:
    for key in ("competitor", "arm", "tool", "config"):
        value = row.get(key)
        if isinstance(value, str) and value:
            return value
    parts = suite_path.split("/")
    return parts[-1] if parts else ""


def is_tiny(tool: str, suite_path: str) -> bool:
    name = tool.casefold()
    if name in TINY_TOOLS or name.startswith(("tiny", "grounder", "n-")):
        return True
    leaf = suite_path.rsplit("/", 1)[-1].casefold()
    return leaf.startswith(("n-", "tiny", "grounder")) and name in {"", leaf}


def webarena_test_ids(roots: Iterable[Path]) -> set[str]:
    """Task ids of the locked WebArena TEST split, from the frozen split file of any root."""
    for root in roots:
        path = root / "runs/webarena/split/split.json"
        try:
            split = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        return {f"wa-{task}" for task in split.get("test", [])}
    return set()


def held_out(row: dict[str, Any], suite_path: str, test_ids: set[str] = frozenset()) -> bool:
    if str(row.get("task_id") or row.get("task") or "") in test_ids:
        return True
    if row.get("held_out") is True or str(row.get("split", "")).casefold() in {"test", "heldout", "held_out"}:
        return True
    text = f"/{suite_path.casefold()}/ {str(row.get('task_id', '')).casefold()}"
    return any(marker in text for marker in HELD_OUT_MARKERS)


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tool_commit_of(row: dict[str, Any], suite_path: str) -> str:
    """The tool commit a run was stamped with: a record field, else a short sha in the suite path, else ''."""
    for key in ("tool_commit", "grounder_commit", "commit", "git_commit"):
        value = row.get(key)
        if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{7,40}", value):
            return value
    match = COMMIT_IN_PATH.search(suite_path.casefold())
    return match.group(1) if match and not match.group(1).isdigit() else ""


def short_answer(row: dict[str, Any], limit: int = 300) -> str:
    value = row.get("answer", row.get("final_answer"))
    if value is None:
        return ""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)
    return text[:limit]


def inventory(
    roots: list[Path], dropped_rows: list[dict[str, Any]] | None = None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Distinct runs and the manifest. When ``dropped_rows`` is a list, every record that did not become a row is
    appended to it with its ``reason`` (``no_transcript`` or ``duplicate_transcript``, with ``duplicate_of``)."""
    rows: dict[str, dict[str, Any]] = {}
    dropped = collections.Counter()
    test_ids = webarena_test_ids(roots)
    for root in roots:
        for base, row in records(root):
            suite_path = os.path.relpath(base, root / "runs")
            log = agent_log_for(base, row)
            stub = {
                "root": root.name,
                "suite": suite_path,
                "platform": platform_of(suite_path, row),
                "task_id": str(row.get("task_id") or row.get("task") or ""),
                "agent": str(row.get("agent") or row.get("model") or ""),
                "tool": tool_of(row, suite_path),
                "success": bool(row.get("success")),
            }
            if log is None:
                dropped["no_transcript"] += 1
                if dropped_rows is not None:
                    dropped_rows.append({**stub, "reason": "no_transcript"})
                continue
            key = digest(log)
            if key in rows:
                dropped["duplicate_transcript"] += 1
                if dropped_rows is not None:
                    dropped_rows.append({**stub, "reason": "duplicate_transcript", "duplicate_of": key})
                continue
            tool = tool_of(row, suite_path)
            success = bool(row.get("success"))
            valid = row.get("valid", True) is not False
            rows[key] = {
                "sha256": key,
                "root": root.name,
                "suite": suite_path,
                "platform": platform_of(suite_path, row),
                "task_id": str(row.get("task_id") or row.get("task") or ""),
                "agent": str(row.get("agent") or row.get("model") or ""),
                "tool": tool,
                "tiny_grounder": is_tiny(tool, suite_path),
                "success": success,
                "valid": valid,
                "held_out": held_out(row, suite_path, test_ids),
                "tool_calls": row.get("tool_calls"),
                "tool_errors": row.get("tool_errors"),
                "record_split": str(row.get("split") or ""),
                "record_family": str(row.get("family") or ""),
                "tool_commit": tool_commit_of(row, suite_path),
                "answer": short_answer(row),
                "agent_log": str(log),
            }
    out = list(rows.values())
    usable = [r for r in out if r["tiny_grounder"] and r["success"] and r["valid"] and not r["held_out"]]
    recoveries = [r for r in usable if (r.get("tool_errors") or 0) > 0]

    def count(items: list[dict[str, Any]], key: str) -> dict[str, int]:
        return dict(collections.Counter(str(r[key]) for r in items).most_common())

    manifest = {
        "inventory_version": INVENTORY_VERSION,
        "roots": len(roots),
        "distinct_runs": len(out),
        "dropped": dict(dropped),
        "by_platform": count(out, "platform"),
        "tiny_grounder_runs": sum(r["tiny_grounder"] for r in out),
        "held_out_runs": sum(r["held_out"] for r in out),
        "usable": {
            "runs": len(usable),
            "with_recovery": len(recoveries),
            "distinct_tasks": len({(r["platform"], r["task_id"]) for r in usable}),
            "by_platform": count(usable, "platform"),
            "by_agent": count(usable, "agent"),
            "distinct_tasks_by_platform": {
                platform: len({r["task_id"] for r in usable if r["platform"] == platform})
                for platform in sorted({r["platform"] for r in usable})
            },
        },
        "usable_rule": "tiny-grounder arm, success, valid, not held out (WebArena TEST, WAA, macOSWorld)",
    }
    return out, manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--roots", nargs="*", default=list(DEFAULT_ROOT_GLOBS), help="root directory globs")
    parser.add_argument("--out", required=True, help="output directory (keep it under runs/)")
    args = parser.parse_args(argv)
    dropped: list[dict[str, Any]] = []
    rows, manifest = inventory(roots_from(args.roots), dropped)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with (out / "dropped.jsonl").open("w", encoding="utf-8") as fh:
        for row in dropped:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    with (out / "runs.jsonl").open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
