"""Round 2 data: native-call SFT for the plain arm, one example per native Haiku tool call.

Each example is the plain-arm turn the planner would build at that point of a successful native run:

* system: :func:`grounder_planner.session.system_prompt` for the platform with the server instructions the planner
  sees (taken from a plain-arm trace's ``session_start``);
* user: the bench's goal text for the task (``tools.planner_goal_texts``);
* the run's earlier calls as assistant tool calls with their receipts as tool messages, windowed like inference:
  the last ``keep`` receipts in full, older ones stubbed (:func:`grounder_planner.history.window_messages`);
* target: the next native call (name and arguments), as one assistant tool call;
* tools: the tool schemas the planner offers on that platform (same trace).

Only successful, valid runs of rights-clear dev families from the data freeze; multi-turn conversations are left out.
A failed call is kept in the history (its error is what the recovery responds to) but is not a target. A run is cut
at its first screenshot (or any call whose result has no text): the plain arm is text only and gets a placeholder
for the image, so neither that call nor
anything decided after it can be learned from text. Targets that the current tool schema rejects are dropped (older
tool versions), and the drop is counted. Nothing is invented: every receipt is the one the run recorded.

    python -m grounder_planner.distill.native schemas --out runs/planner-ft/native/schemas.json TRACE_ROOTS...
    python -m grounder_planner.distill.native build --out runs/planner-sft/native-v1 \\
        --goals runs/planner-ft/native/goals.json --schemas runs/planner-ft/native/schemas.json
"""
from __future__ import annotations

import argparse
import collections
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from ..history import window_messages
from .build import Index, Item, balance, family_bucket, valid_families  # noqa: F401  (family_bucket re-exported)
from .sources import read_claude

TEACHER = "claude:claude-haiku-5-5"
DESKTOP_OS = {"mac": "macos", "windows": "windows"}
LAUNCH_TIME = re.compile(r"__(\d{8})T\d{6}Z")
BASE_URL = re.compile(r"http://127\.0\.0\.1:\d+")


def platform_key(platform: str, desktop_os: str = "") -> str:
    return "web" if platform == "web" else {"macos": "mac", "windows": "windows"}.get(desktop_os, desktop_os or platform)


def extract_schemas(roots: Iterable[Path]) -> dict[str, Any]:
    """Latest plain-arm ``session_start`` per platform: its system prompt and tool schemas."""
    out: dict[str, Any] = {}
    for root in roots:
        for path in sorted(Path(root).rglob("*.planner.jsonl")):
            for line in path.open(encoding="utf-8"):
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if row.get("type") != "session_start" or not row.get("tool_schemas"):
                    continue
                key = platform_key(row.get("platform", ""), row.get("desktop_os", ""))
                out[key] = {"system_prompt": row["system_prompt"], "tools": row["tool_schemas"], "source": str(path)}
                break
    return out


def goal_text(template: str, transcript: str, calls: list[Any]) -> str | None:
    text = template
    if "@@DATE_LINE@@" in text:
        m = LAUNCH_TIME.search(Path(transcript).name)
        date = datetime.strptime(m.group(1), "%Y%m%d").replace(tzinfo=timezone.utc).strftime("%Y-%m-%d") if m else ""
        line = f"The virtual machine's local date is {date}; interpret relative dates using that date.\n" if date else ""
        text = text.replace("@@DATE_LINE@@", line)
    if "@@BASE@@" in text:
        base = next((m.group(0) for c in calls for m in [BASE_URL.search(c.text or "")] if m), None)
        if base is None:
            return None
        text = text.replace("@@BASE@@", base)
    return text


def receipt_failed(call: Any) -> bool:
    if call.is_error:
        return True
    t = (call.text or "").lstrip()
    if t.startswith("{"):
        try:
            rec = json.loads(t)
        except json.JSONDecodeError:
            return False
        if isinstance(rec, dict):
            if rec.get("ok") is False or isinstance(rec.get("error"), dict):
                return True
            data = rec.get("data")
            if isinstance(data, dict) and (data.get("status") in ("failed", "error") or isinstance(data.get("error"), dict)):
                return True
    return False


def schema_ok(validators: dict[str, Any], name: str, args: dict[str, Any]) -> bool:
    v = validators.get(name)
    return v is not None and not any(True for _ in v.iter_errors(args))


def episode_items(ep: dict[str, Any], goals: dict[str, str], schemas: dict[str, Any], result_chars: int, keep: int,
                  stub_chars: int, validators: dict[str, dict[str, Any]], stats: collections.Counter) -> list[Item]:
    plat = ep["platform"]
    prof = schemas.get(plat)
    if prof is None:
        stats["drop_episode:no_schemas_for_platform"] += 1
        return []
    template = goals.get(f"{plat}:{ep['task_id']}")
    if template is None:
        stats["drop_episode:no_goal_text"] += 1
        return []
    trace = read_claude(ep["transcript"], keep_empty=True)
    if trace.user_turns > 1 or trace.later_calls:
        stats["drop_episode:multi_turn"] += 1
        return []
    calls = trace.calls
    goal = goal_text(template, ep["transcript"], calls)
    if goal is None:
        stats["drop_episode:no_base_url"] += 1
        return []
    cut = next((i for i, c in enumerate(calls) if c.tool == "screenshot" or (not c.text and c.tool != "done")), None)
    if cut is not None:
        stats["calls_after_screenshot_cut"] += len(calls) - cut
        stats["episodes_cut_at_screenshot"] += 1
        calls = calls[:cut]
    messages: list[dict[str, Any]] = [{"role": "system", "content": prof["system_prompt"]}, {"role": "user", "content": goal}]
    items = []
    for n, call in enumerate(calls):
        cid = f"call_{n + 1}_0"
        target = {"role": "assistant", "content": "", "tool_calls": [
            {"id": cid, "type": "function", "function": {"name": call.tool, "arguments": json.dumps(call.args, ensure_ascii=False)}}]}
        failed = receipt_failed(call)
        stats["calls_seen"] += 1
        if failed:
            stats["target_skipped:failed_call"] += 1
        elif not schema_ok(validators[plat], call.tool, call.args):
            stats["target_skipped:schema_mismatch"] += 1
        else:
            ctx = window_messages(messages, keep, stub_chars)
            meta = {"platform": plat, "task_id": ep["task_id"], "family": ep["family"], "step": n + 1,
                    "tool": call.tool, "op": "finish" if call.tool == "done" else call.tool, "after_error": bool(n and receipt_failed(calls[n - 1])), "source": "native",
                    "transcript": ep["transcript"]}
            items.append(Item([*ctx, target], meta))
            stats["targets_kept"] += 1
        content = call.text if len(call.text) <= result_chars else (
            call.text[:result_chars] + f"\n[truncated by the planner: {len(call.text) - result_chars} characters omitted]")
        messages += [target, {"role": "tool", "tool_call_id": cid, "name": call.tool, "content": content}]
    return items


def native_episodes(pool: Path, inventory: Path, stats: collections.Counter) -> list[dict[str, Any]]:
    inv = {}
    for line in inventory.open(encoding="utf-8"):
        row = json.loads(line)
        inv[row["sha256"]] = row
    out = []
    for line in pool.open(encoding="utf-8"):
        p = json.loads(line)
        if p.get("agent") != TEACHER:
            continue
        if p.get("rights") not in ("ours", "train_ok") or p.get("split") != "dev":
            stats["pool_not_clear_dev"] += 1
            continue
        row = inv.get(p["sha256"]) or {}
        if not (row.get("success") and row.get("valid", True)):
            stats["pool_not_success"] += 1
            continue
        if (p.get("features") or {}).get("extra_user_turns"):
            stats["pool_multi_turn"] += 1
            continue
        path = row.get("agent_log") or row.get("transcript") or ""
        if not path or not Path(path).is_file() or path.endswith(".planner.jsonl"):
            stats["pool_missing_transcript"] += 1
            continue
        out.append({"platform": p["platform"], "task_id": p["task_id"], "family": p.get("family_id") or "",
                    "transcript": path, "sha256": p["sha256"]})
    return out


def example_row(it: Item, tools: list[dict[str, Any]]) -> dict[str, Any]:
    return {"messages": it.messages, "tools": tools, **it.meta}


def build(args: argparse.Namespace) -> dict[str, Any]:
    from jsonschema import Draft202012Validator

    stats: collections.Counter = collections.Counter()
    goals = json.loads(Path(args.goals).read_text())
    schemas = json.loads(Path(args.schemas).read_text())
    validators = {plat: {t["function"]["name"]: Draft202012Validator(t["function"].get("parameters") or {})
                         for t in prof["tools"]} for plat, prof in schemas.items()}
    eps = native_episodes(Path(args.pool), Path(args.inventory), stats)
    stats["episodes"] = len(eps)
    items: list[Item] = []
    for ep in eps:
        got = episode_items(ep, goals, schemas, args.result_chars, args.keep, args.stub_chars, validators, stats)
        stats["episodes_with_examples"] += bool(got)
        items += got
    seen, unique = set(), []
    for it in items:
        key = json.dumps([it.meta["platform"], it.meta["task_id"], re.sub(r"\br\d+\b", "r#", json.dumps(it.messages[1:]))])
        if key in seen:
            stats["dedup_dropped"] += 1
            continue
        seen.add(key)
        unique.append(it)
    # balance() treats each run as an episode (the transcript) and keeps family shares under the cap
    for it in unique:
        it.meta.setdefault("episode", it.meta["transcript"])
    items = balance(unique, args.max_family_share, args.max_episodes_per_task, args.seed, stats)
    valid_fams = valid_families(collections.Counter(it.meta["family"] for it in items), args.valid_frac)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    split = {"train": [it for it in items if it.meta["family"] not in valid_fams],
             "valid": [it for it in items if it.meta["family"] in valid_fams]}
    for name, rows in split.items():
        with (out / f"{name}.jsonl").open("w", encoding="utf-8") as fh:
            for it in rows:
                fh.write(json.dumps(example_row(it, schemas[it.meta["platform"]]["tools"]), ensure_ascii=False) + "\n")
    card = {
        "format": "plain-arm native tool calls", "keep_receipts": args.keep, "stub_chars": args.stub_chars,
        "result_chars": args.result_chars, "train_examples": len(split["train"]), "valid_examples": len(split["valid"]),
        "train_families": len({it.meta["family"] for it in split["train"]}), "valid_families": sorted(valid_fams),
        "by_platform": {k: dict(collections.Counter(it.meta["platform"] for it in v)) for k, v in split.items()},
        "by_tool": {k: dict(collections.Counter(it.meta["tool"] for it in v).most_common()) for k, v in split.items()},
        "after_error": {k: sum(it.meta["after_error"] for it in v) for k, v in split.items()},
        "episodes": {k: len({it.meta["transcript"] for it in v}) for k, v in split.items()},
        "largest_family_share": round(max(collections.Counter(it.meta["family"] for it in split["train"]).values())
                                      / max(1, len(split["train"])), 3) if split["train"] else 0,
        "pipeline": dict(sorted(stats.items())),
    }
    (out / "card.json").write_text(json.dumps(card, indent=1))
    return card


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="native-call SFT data for the plain arm")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("schemas")
    s.add_argument("--out", required=True)
    s.add_argument("roots", nargs="+")
    b = sub.add_parser("build")
    b.add_argument("--out", required=True)
    b.add_argument("--goals", required=True)
    b.add_argument("--schemas", required=True)
    b.add_argument("--pool", default="runs/planner-data/freeze/pool.jsonl")
    b.add_argument("--inventory", default="runs/planner-data/inventory-merged/runs.jsonl")
    b.add_argument("--keep", type=int, default=3)
    b.add_argument("--stub-chars", type=int, default=120)
    b.add_argument("--result-chars", type=int, default=12000)
    b.add_argument("--max-family-share", type=float, default=0.10)
    b.add_argument("--max-episodes-per-task", type=int, default=8)
    b.add_argument("--valid-frac", type=float, default=0.10)
    b.add_argument("--seed", type=int, default=17)
    args = ap.parse_args(argv)
    if args.cmd == "schemas":
        got = extract_schemas([Path(r) for r in args.roots])
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(got, indent=1, ensure_ascii=False))
        print({k: (len(v["tools"]), len(v["system_prompt"])) for k, v in got.items()})
        return 0
    card = build(args)
    print(json.dumps({k: v for k, v in card.items() if k != "pipeline"}, indent=1))
    print(json.dumps(card["pipeline"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
