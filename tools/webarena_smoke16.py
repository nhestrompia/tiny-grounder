"""Validation helpers for the 16-attempt WebArena smoke harness.

No coding-agent CLI is invoked here. The dry run is a scripted MCP client: it proves the transport,
extraction/query path, completion schema, network trace and official scorer before any model quota is spent.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from demo.browser import Task, load_tasks
from demo.cli_bench import GROUNDER_MCP_CONFIG, server_argv
from demo.cli_report import write_results
from demo.scoreboard import join_official_scores, load_attempt_records, read_scores

REPO = Path(__file__).resolve().parent.parent
TASKS_FILE = REPO / "runs/webarena/smoke16/tasks.yaml"
# The scripted dry run validates plumbing on a pilot-exposed task; the benchmark tasks are unseen siblings.
DRY_RUN_TASKS_FILE = REPO / "runs/webarena/smoke16/tasks-exposed.yaml"
SMOKE_OUT = REPO / "runs/webarena/smoke16/dry-run"
REVIEW_TASK = "wa-23"
REVIEW_PHRASE = "fingerprint resistant"
EXPECTED_REVIEWERS = ["Rachel", "T. Gannon"]
EXPECTED_TOOLS = {"surfaces", "open", "observe", "find", "act", "wait_for", "query", "done"}


def run_process(cmd: list[str], *, input_text: str | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, input=input_text, capture_output=True, text=True, timeout=timeout, cwd=REPO)


def state_status() -> tuple[str, str]:
    """clean | dirty | unavailable; check-state prints fingerprint differences on stdout, database errors on stderr."""
    out = run_process([sys.executable, "-m", "tools.webarena", "check-state"], timeout=180)
    if out.returncode == 0:
        return "clean", out.stdout
    if out.stdout.startswith("state differs:"):
        return "dirty", out.stdout
    return "unavailable", out.stderr or out.stdout


def state_clean() -> bool:
    return state_status()[0] == "clean"


def ensure_state_clean() -> None:
    """Restore the benchmark baseline, escalating from the cheap admin bookmark restore to container reset."""
    deadline = time.monotonic() + 90  # MySQL can still be initialising after the HTTP port answers
    while True:
        status, detail = state_status()
        if status == "clean":
            print("state clean before validation")
            return
        if status == "dirty" or time.monotonic() >= deadline:
            break
        time.sleep(2)
    if status == "unavailable":
        raise RuntimeError(f"WebArena state check unavailable after startup wait:\n{detail}")
    print("state differs; trying restore-light for shopping_admin")
    run_process([sys.executable, "-m", "tools.webarena", "restore-light", "--site", "shopping_admin"], timeout=180)
    if state_clean():
        print("state restored with restore-light")
        return
    print("state still differs; recreating both WebArena containers")
    out = run_process([sys.executable, "-m", "tools.webarena", "reset", "--site", "all"], timeout=1800)
    if out.returncode:
        raise RuntimeError(f"state reset failed:\n{out.stdout}\n{out.stderr}")
    if not state_clean():
        raise RuntimeError("state is still dirty after container reset")


def read_server_log(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    summary = None
    calls = []
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "summary":
            summary = event
        elif event.get("type") == "call":
            calls.append(event)
    return summary or {}, calls


BENIGN_FOREIGN_TOOLS = frozenset({"mcp:codex.list_mcp_resources", "mcp:codex.list_mcp_resource_templates"})


def audit_run(out: Path, rid: str) -> list[str]:
    """Harness defects that must stop the smoke suite (agent mistakes are not defects)."""
    logs = out / "logs"
    record_path = logs / f"{rid}.json"
    server_path = logs / f"{rid}.server.jsonl"
    net_path = logs / f"{rid}.net.jsonl"
    defects = []
    if not record_path.exists():
        defects.append("missing merged run record")
        record = {}
    else:
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            defects.append("malformed merged run record")
            record = {}
    summary, calls = read_server_log(server_path)
    if not summary:
        defects.append("missing server summary")
    if record.get("arm") == "grounder":
        allowed = {"snapshot", "open", "act", "read_rows", "done"}
        unexpected = sorted({str(call.get("name")) for call in calls} - allowed)
        if unexpected:
            defects.append(f"grounder attempt used tools outside the frozen five-tool surface: {unexpected}")
    # Codex's built-in resource listing only enumerates MCP resources (ours expose none); it can't observe or
    # drive the browser, so it isn't an outside capability. Any other foreign tool is still a defect.
    foreign = [tool for tool in record.get("foreign_tools") or [] if tool not in BENIGN_FOREIGN_TOOLS]
    if foreign:
        defects.append(f"foreign tools used: {foreign}")
    if record.get("agent_kind") != "script":
        if not (logs / f"{rid}.agent.jsonl").exists():
            defects.append("missing agent transcript")
        if not isinstance(record.get("input_tokens"), (int, float)) or record.get("input_tokens", 0) <= 0:
            defects.append("missing positive model input-token accounting")
        if not isinstance(record.get("wall_seconds"), (int, float)) or record.get("wall_seconds", 0) <= 0:
            defects.append("missing positive attempt wall-time accounting")
    if not net_path.exists() or not net_path.read_text(encoding="utf-8").strip():
        defects.append("missing or empty network trace")
    return defects


def payload(result) -> dict[str, Any]:
    texts = [part.text for part in result.content if getattr(part, "type", "") == "text"]
    if len(texts) != 1:
        raise RuntimeError(f"expected one text result, got {len(texts)}")
    return json.loads(texts[0])


async def call(session: ClientSession, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    result = await session.call_tool(name, arguments or {})
    return payload(result)


@asynccontextmanager
async def mcp_session(argv: list[str]):
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    params = StdioServerParameters(command=argv[0], args=argv[1:], cwd=str(REPO), env=env)
    async with stdio_client(params) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            yield session


def review_collection_id(observed: dict[str, Any]) -> str | None:
    collections = (observed.get("data") or {}).get("collections") or []
    candidates = []
    for collection in collections:
        columns = {column.get("id") for column in collection.get("columns", [])}
        if collection.get("kind") == "cards" and {"author", "content"} <= columns and collection.get("row_count", 0) >= 1:
            candidates.append(collection)
    if not candidates:
        return None
    return str(max(candidates, key=lambda item: item.get("row_count", 0))["id"])


async def open_review_collection(session: ClientSession, start_url: str) -> tuple[str, str]:
    opened = await call(session, "open", {"target": start_url})
    if "error" in opened:
        raise RuntimeError(f"open failed: {opened['error']}")
    surface = opened["surface"]

    clicked = None
    for _ in range(5):
        found = await call(session, "find", {"surface": surface, "subgoal": "customer reviews link", "k": 8})
        if "error" in found:
            raise RuntimeError(f"find failed: {found['error']}")
        results = (found.get("data") or {}).get("results") or []
        target = next(
            (item for item in results if item.get("role") == "link" and re.fullmatch(r"\d+\s+Reviews", item.get("label", ""))),
            None,
        ) or next((item for item in results if "review" in item.get("label", "").casefold()), None)
        if target is None:
            raise RuntimeError(f"no review link in find results: {results}")
        clicked = await call(session, "act", {
            "surface": surface,
            "revision": found["revision"],
            "action": {"click": target["ref"]},
        })
        if "error" not in clicked:
            break
    if clicked is None or "error" in clicked:
        raise RuntimeError(f"review click failed: {(clicked or {}).get('error')}")

    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        observed = await call(session, "observe", {
            "surface": surface,
            "goal": "customer reviews",
            "view": "compact",
            "budget": 700,
        })
        if "error" in observed:
            raise RuntimeError(f"observe failed: {observed['error']}")
        collection_id = review_collection_id(observed)
        if collection_id:
            return surface, collection_id
        await asyncio.sleep(0.4)
    raise RuntimeError("review collection did not appear")


async def drive_review_task(task: Task, out: Path, rid: str, correct: bool) -> dict[str, Any]:
    """Drive wa-23 through open/find/query/done and write the cli_bench-shaped run record."""
    logs = out / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    server_log = (logs / f"{rid}.server.jsonl").resolve()
    for suffix in (".json", ".server.jsonl", ".net.jsonl", ".har"):
        (logs / f"{rid}{suffix}").unlink(missing_ok=True)
    argv = server_argv(task, GROUNDER_MCP_CONFIG, "", Path("unused"), server_log, 80, True)
    async with mcp_session(argv) as session:
        listed = await session.list_tools()
        names = {tool.name for tool in listed.tools}
        missing = EXPECTED_TOOLS - names
        if missing:
            raise RuntimeError(f"grounder-mcp missing tools: {sorted(missing)}")
        surface, collection_id = await open_review_collection(session, task.start_url)
        queried = await call(session, "query", {
            "surface": surface,
            "collection": collection_id,
            "columns": ["title", "rating", "author", "date", "content"],
            "where": [["content", "mentions", REVIEW_PHRASE]],
            "scope": "traverse",
        })
        if "error" in queried:
            raise RuntimeError(f"query failed: {queried['error']}")
        rows = (queried.get("data") or {}).get("rows") or []
        names = [str(row[2]) for row in rows if len(row) >= 3 and str(row[2]).strip()]
        missing = [name for name in EXPECTED_REVIEWERS if name not in names]
        if missing:
            raise RuntimeError(f"scripted traversal missed oracle reviewers {missing}; got {names}")
        # This is a harness/scorer validation, not a solver benchmark: use the dev-task oracle answer after
        # proving that the server traversed and extracted both rows. The negative control uses an impossible name.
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
        "arm": GROUNDER_MCP_CONFIG,
        "task_id": task.id,
        "site": task.site,
        "tags": list(task.tags),
        "repeat": 0,
        "success": bool(summary.get("success")),
        "check_ok": bool(summary.get("check_ok")),
        "answer_ok": bool(summary.get("answer_ok", True)),
        "done_called": bool(summary.get("done_called")),
        "answer": summary.get("answer", ""),
        "final_url": summary.get("final_url", ""),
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


def load_review_task() -> Task:
    return next(task for task in load_tasks(DRY_RUN_TASKS_FILE) if task.id == REVIEW_TASK)


async def dry_run(out: Path) -> None:
    ensure_state_clean()
    task = load_review_task()
    correct = await drive_review_task(task, out, "dryrun__grounder-mcp__wa-23-correct__0", correct=True)
    wrong = await drive_review_task(task, out, "dryrun__grounder-mcp__wa-23-wrong__0", correct=False)
    score = run_process([sys.executable, "-m", "tools.webarena", "score", str(out)], timeout=300)
    if score.returncode:
        raise RuntimeError(f"official scoring failed:\n{score.stdout}\n{score.stderr}")
    rows = {}
    for line in (out / "scores.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        rows[row["run"]] = row
    correct_row = rows["dryrun__grounder-mcp__wa-23-correct__0"]
    wrong_row = rows["dryrun__grounder-mcp__wa-23-wrong__0"]
    print(json.dumps({"correct": correct_row, "wrong": wrong_row}, indent=1))
    if correct_row.get("score") != 1.0:
        raise RuntimeError(f"correct scripted answer scored {correct_row.get('score')}, expected 1.0")
    if wrong_row.get("score") != 0.0:
        raise RuntimeError(f"wrong scripted answer scored {wrong_row.get('score')}, expected 0.0")
    if not state_clean():
        print("state differs after dry run; restoring before exit")
        ensure_state_clean()
    print(f"dry-run scorer validation passed; answer used {json.loads(correct['answer'])['retrieved_data']}")


async def check_pw_arm(out: Path) -> None:
    """Start the existing pw-mcp arm through its benchmark proxy and verify its tool inventory."""
    logs = out / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    task = load_review_task()
    server_log = (logs / "pw-arm-startup.server.jsonl").resolve()
    server_log.unlink(missing_ok=True)
    (logs / "pw-arm-startup.net.jsonl").unlink(missing_ok=True)
    argv = server_argv(task, "pw-mcp", "", Path("unused"), server_log, 80, True)
    async with mcp_session(argv) as session:
        listed = await session.list_tools()
        names = {tool.name for tool in listed.tools}
    required = {"browser_snapshot", "browser_navigate", "browser_click", "done"}
    missing = required - names
    if missing:
        raise RuntimeError(f"pw-mcp missing tools {sorted(missing)}; got {sorted(names)}")
    print(f"pw-mcp startup/list-tools passed ({len(names)} tools)")


EXPECTED_SMOKE16 = {
    "grounder-mcp": {"wins": 6, "attempts": 8, "calls": 195, "errors": 34},
    "pw-mcp": {"wins": 8, "attempts": 8, "calls": 153, "errors": 5},
}


def smoke16_arm_totals(out: Path) -> dict[str, dict[str, int]]:
    """Officially joined arm totals used as a regression oracle for the frozen 16-attempt suite."""
    records = join_official_scores(load_attempt_records(out), read_scores(out / "scores.jsonl"))
    totals: dict[str, dict[str, int]] = {}
    for record in records:
        arm = str(record.get("arm") or record.get("config"))
        row = totals.setdefault(arm, {"wins": 0, "attempts": 0, "calls": 0, "errors": 0})
        row["wins"] += int(bool(record["success"]))
        row["attempts"] += 1
        row["calls"] += int(record.get("tool_calls") or 0)
        row["errors"] += int(record.get("tool_errors") or 0)
    return totals


def verify_smoke16_scoreboard(out: Path) -> None:
    totals = smoke16_arm_totals(out)
    if totals != EXPECTED_SMOKE16:
        raise RuntimeError(f"smoke16 official totals differ: expected {EXPECTED_SMOKE16}, got {totals}")


def cmd_report(args: argparse.Namespace) -> None:
    out = Path(args.out)
    if not (out / "scores.jsonl").exists():
        raise RuntimeError(f"missing official score file: {out / 'scores.jsonl'}")
    table = write_results(out)
    if args.verify_frozen:
        verify_smoke16_scoreboard(out)
    print(table)


def cmd_dry_run(args: argparse.Namespace) -> None:
    out = Path(args.out)
    asyncio.run(dry_run(out))


def cmd_check_pw(args: argparse.Namespace) -> None:
    asyncio.run(check_pw_arm(Path(args.out)))


def cmd_ensure_state(_args: argparse.Namespace) -> None:
    ensure_state_clean()


def cmd_audit(args: argparse.Namespace) -> None:
    defects = audit_run(Path(args.out), args.run_id)
    if defects:
        print(json.dumps({"run": args.run_id, "defects": defects}))
        raise SystemExit(1)
    print(json.dumps({"run": args.run_id, "defects": []}))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    dry = sub.add_parser("dry-run", help="scripted correct/wrong scorer validation; invokes no agent CLI")
    dry.add_argument("--out", default=str(SMOKE_OUT))
    pw = sub.add_parser("check-pw-arm", help="start pw-mcp and list its tools; invokes no agent CLI")
    pw.add_argument("--out", default=str(SMOKE_OUT))
    sub.add_parser("ensure-state", help="restore a clean WebArena baseline if needed")
    audit = sub.add_parser("audit-run", help="fail when one attempt has a harness defect")
    audit.add_argument("out")
    audit.add_argument("run_id")
    report = sub.add_parser("report", help="write results.md with the mandatory official-score join")
    report.add_argument("--out", default=str(REPO / "runs/webarena/smoke16"))
    report.add_argument("--verify-frozen", action="store_true", help="check the frozen smoke16 official/call/error totals")
    args = parser.parse_args(argv)
    {"dry-run": cmd_dry_run, "check-pw-arm": cmd_check_pw, "ensure-state": cmd_ensure_state, "audit-run": cmd_audit, "report": cmd_report}[args.cmd](args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
