"""Scripted explore128 harness/scorer dry run for the snapshot-first five-tool surface.

This is not a solver benchmark and launches no coding-agent CLI. It uses pilot-exposed wa-23 only, then proves the
correct/wrong terminal answers are scored 1/0 by the official evaluator. Run it only when the WebArena containers are free.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from demo.browser import Task
from demo.cli_bench import GROUNDER_MCP_CONFIG, server_argv
from tools.webarena_smoke16 import (
    EXPECTED_REVIEWERS,
    REVIEW_PHRASE,
    audit_run,
    call,
    check_pw_arm,
    ensure_state_clean,
    load_review_task,
    mcp_session,
    read_server_log,
    run_process,
    state_clean,
)

EXPECTED_TOOLS = {"snapshot", "open", "act", "read_rows", "done"}
CORRECT_RID = "dryrun__grounder__wa-23-correct__0"
WRONG_RID = "dryrun__grounder__wa-23-wrong__0"


async def drive_review_task(task: Task, out: Path, rid: str, correct: bool) -> dict[str, Any]:
    """Drive wa-23 through snapshot/open/read_rows/done and write the cli_bench-shaped record."""
    logs = out / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    server_log = (logs / f"{rid}.server.jsonl").resolve()
    for suffix in (".json", ".server.jsonl", ".net.jsonl", ".har"):
        (logs / f"{rid}{suffix}").unlink(missing_ok=True)
    argv = server_argv(task, GROUNDER_MCP_CONFIG, "", Path("unused"), server_log, 80, True, edge_ranker="rules")
    async with mcp_session(argv) as session:
        listed = await session.list_tools()
        names = {tool.name for tool in listed.tools}
        if names != EXPECTED_TOOLS:
            raise RuntimeError(f"grounder tool inventory mismatch: expected {sorted(EXPECTED_TOOLS)}, got {sorted(names)}")

        initial = await call(session, "snapshot", {"budget": 500})
        if "error" in initial:
            raise RuntimeError(f"initial snapshot failed: {initial['error']}")
        opened = await call(session, "open", {"destination": {"place": {"path": ["Reviews"], "kind": "tab"}}})
        if "error" in opened:
            raise RuntimeError(f"open Reviews failed: {opened['error']}")
        data = opened.get("data") or {}
        if data.get("status") != "arrived":
            raise RuntimeError(f"open Reviews did not arrive: {data}")
        # Magento labels the tab with its count ("Reviews 12"), so verify the label, not the exact text.
        if not str(data.get("selected_tab") or "").startswith("Reviews"):
            raise RuntimeError(f"Reviews selection was not verified: {data}")

        queried = await call(session, "read_rows", {
            "collection": "reviews",
            "columns": ["title", "rating", "author", "date", "content"],
            "where": [["content", "mentions", REVIEW_PHRASE]],
            "scope": "traverse",
        })
        if "error" in queried:
            raise RuntimeError(f"read_rows failed: {queried['error']}")
        rows = (queried.get("data") or {}).get("rows") or []
        names = [str(row[2]) for row in rows if len(row) >= 3 and str(row[2]).strip()]
        missing = [name for name in EXPECTED_REVIEWERS if name not in names]
        if missing:
            raise RuntimeError(f"scripted traversal missed oracle reviewers {missing}; got {names}")

        # This validates harness/scorer plumbing rather than solving: use the pilot task's oracle answer after
        # proving extraction reached both rows. The negative control uses an impossible reviewer.
        retrieved = EXPECTED_REVIEWERS if correct else ["definitely-not-a-reviewer"]
        answer = {
            "task_type": "RETRIEVE",
            "status": "SUCCESS",
            "retrieved_data": retrieved,
            "error_details": None,
        }
        done = await call(session, "done", {"answer": answer})
        if "error" in done:
            raise RuntimeError(f"done failed schema validation: {done['error']}")

    summary, _calls = read_server_log(server_log)
    if not summary.get("done_called"):
        raise RuntimeError("server did not record done")
    record = {
        "agent": "scripted-mcp-client",
        "agent_kind": "script",
        "model": "none",
        "config": GROUNDER_MCP_CONFIG,
        "arm": "grounder",
        "task_id": task.id,
        "task": task.id,
        "site": task.site,
        "family": task.family,
        "tags": list(task.tags),
        "repeat": 0,
        "success": bool(summary.get("success")),
        "check_ok": bool(summary.get("check_ok")),
        "answer_ok": bool(summary.get("answer_ok", True)),
        "done_called": bool(summary.get("done_called")),
        "answer": summary.get("answer", ""),
        "final_url": summary.get("final_url", ""),
        "input_tokens": 0,
        "uncached_input_tokens": 0,
        "cache_read_tokens": 0,
        "cache_creation_tokens": 0,
        "output_tokens": 0,
        "wall_seconds": 0.0,
        "tool_calls": summary.get("calls", 0),
        "steps": summary.get("steps", 0),
        "tool_errors": summary.get("errors", 0),
        "tool_chars": summary.get("tool_chars", 0),
        "agent_tools": [],
        "foreign_tools": [],
    }
    (logs / f"{rid}.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    defects = audit_run(out, rid)
    if defects:
        raise RuntimeError(f"harness defects in {rid}: {defects}")
    return record


async def dry_run(out: Path) -> None:
    ensure_state_clean()
    task = load_review_task()
    correct = await drive_review_task(task, out, CORRECT_RID, correct=True)
    await drive_review_task(task, out, WRONG_RID, correct=False)
    score = run_process([sys.executable, "-m", "tools.webarena", "score", str(out)], timeout=300)
    if score.returncode:
        raise RuntimeError(f"official scoring failed:\n{score.stdout}\n{score.stderr}")
    rows = {}
    for line in (out / "scores.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        rows[row["run"]] = row
    correct_row = rows[CORRECT_RID]
    wrong_row = rows[WRONG_RID]
    print(json.dumps({"correct": correct_row, "wrong": wrong_row}, indent=1))
    if correct_row.get("score") != 1.0:
        raise RuntimeError(f"correct scripted answer scored {correct_row.get('score')}, expected 1.0")
    if wrong_row.get("score") != 0.0:
        raise RuntimeError(f"wrong scripted answer scored {wrong_row.get('score')}, expected 0.0")
    if not state_clean():
        print("state differs after dry run; restoring before exit")
        ensure_state_clean()
    print(f"explore128 dry-run scorer validation passed; answer used {json.loads(correct['answer'])['retrieved_data']}")


def cmd_dry_run(args: argparse.Namespace) -> None:
    asyncio.run(dry_run(Path(args.out)))


def cmd_check_pw(args: argparse.Namespace) -> None:
    asyncio.run(check_pw_arm(Path(args.out)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    dry = sub.add_parser("dry-run", help="run the scripted correct/wrong scorer validation on pilot wa-23")
    dry.add_argument("--out", default="runs/webarena/explore128/dry-run")
    pw = sub.add_parser("check-pw", help="start the pinned pw-mcp arm and validate its exposed inventory")
    pw.add_argument("--out", default="runs/webarena/explore128/dry-run")
    args = parser.parse_args(argv)
    {"dry-run": cmd_dry_run, "check-pw": cmd_check_pw}[args.cmd](args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
