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

Round 3 data (native-v2) is prompt v2 throughout: ``schemas-v2`` takes the current tool schemas and system prompt
from prompt-v2 plain-arm traces and turns any platform without such a trace (web) to prompt v2 by inserting the
conventions block the way :func:`grounder_planner.session.system_prompt` does. ``build --runs`` adds successful
prompt-v2 recordings (bench results.jsonl plus the planner trace's ``transcript`` event) to the frozen pool's
episodes, and ``--valid-from`` reuses an earlier set's valid examples verbatim (prompt turned to v2; their families
stay out of train) so the two sets are scored on the same examples:

    python -m grounder_planner.distill.native schemas-v2 --base runs/planner-ft/native/schemas.json \\
        --out runs/planner-ft/native/schemas-v2.json runs/planner-ft/rec-v2
    python -m grounder_planner.distill.native build --out runs/planner-sft/native-v2 \\
        --goals runs/planner-ft/native/goals.json --schemas runs/planner-ft/native/schemas-v2.json \\
        --runs runs/planner-ft/rec-v2/mac runs/planner-ft/rec-v2/windows --valid-from runs/planner-sft/native-v1
"""
from __future__ import annotations

import argparse
import collections
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from ..history import window_messages
from ..conventions import conventions_for
from .build import Index, Item, balance, family_bucket, valid_families  # noqa: F401  (family_bucket re-exported)
from .sources import read_claude

TEACHER = "claude:claude-haiku-5-5"
DESKTOP_OS = {"mac": "macos", "windows": "windows"}
LAUNCH_TIME = re.compile(r"__(\d{8})T\d{6}Z")
BASE_URL = re.compile(r"http://127\.0\.0\.1:\d+")


def platform_key(platform: str, desktop_os: str = "") -> str:
    return "web" if platform == "web" else {"macos": "mac", "windows": "windows"}.get(desktop_os, desktop_os or platform)


def extract_schemas(roots: Iterable[Path], prompt_version: str = "") -> dict[str, Any]:
    """Latest plain-arm ``session_start`` per platform: its system prompt and tool schemas (only sessions of
    ``prompt_version`` when given)."""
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
                if prompt_version and row.get("prompt_version") != prompt_version:
                    break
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


def to_prompt_v2(prompt: str, plat: str) -> str:
    """A prompt-v1 system prompt with the platform conventions inserted before the server instructions."""
    conv = conventions_for("web" if plat == "web" else "desktop", DESKTOP_OS.get(plat, ""))
    if not conv or conv in prompt:
        return prompt
    head, sep, tail = prompt.partition("\n\nServer instructions:\n")
    return f"{head}\n\ntiny-grounder conventions:\n{conv}{sep}{tail}"


def schemas_v2(base: dict[str, Any], roots: Iterable[Path]) -> dict[str, Any]:
    got = extract_schemas(roots, prompt_version="v2")
    out = {}
    for plat, prof in base.items():
        if plat in got:
            out[plat] = {**got[plat], "prompt_check": to_prompt_v2(prof["system_prompt"], plat) == got[plat]["system_prompt"]}
        else:
            out[plat] = {**prof, "system_prompt": to_prompt_v2(prof["system_prompt"], plat), "source": "prompt v1 + conventions"}
    return out


@dataclass
class PlannerCall:
    tool: str
    args: dict[str, Any]
    text: str
    is_error: bool = False


def planner_transcript(path: Path) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    """The plain arm's full conversation (``transcript`` event) and its ``session_start``."""
    start, messages = None, None
    for line in path.open(encoding="utf-8"):
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("type") == "session_start":
            start = row
        elif row.get("type") == "transcript":
            messages = row.get("messages")
    return (messages, start) if messages and start else None


def transcript_calls(messages: list[dict[str, Any]]) -> list[PlannerCall] | None:
    """Every tool call with its receipt, in order; None if the run had more than one user turn (a nudge)."""
    results = {m.get("tool_call_id"): m.get("content") or "" for m in messages if m.get("role") == "tool"}
    calls = []
    for m in messages[2:]:
        if m.get("role") == "user":
            return None
        for tc in m.get("tool_calls") or [] if m.get("role") == "assistant" else []:
            fn = tc.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = None
            if not isinstance(args, dict):
                args = {"__unparsed__": fn.get("arguments")}
            calls.append(PlannerCall(fn.get("name", ""), args, results.get(tc.get("id"), "")))
    return calls


def run_families(ledger: Path, pool: Path) -> dict[tuple[str, str], str]:
    """Family of each task a recording may use: every ledger row of the task says split dev, and its rights are
    clear (desktop tasks run our own task files on our VMs, rights "ours"; web needs a rights-clear pool row)."""
    splits: dict[tuple[str, str], set[str]] = collections.defaultdict(set)
    fam: dict[tuple[str, str], str] = {}
    for line in ledger.open(encoding="utf-8"):
        r = json.loads(line)
        key = (r.get("platform", ""), r.get("task_id", ""))
        splits[key].add(r.get("split", ""))
        if r.get("family_id"):
            fam.setdefault(key, r["family_id"])
    web_ok = set()
    for line in pool.open(encoding="utf-8"):
        p = json.loads(line)
        if p.get("rights") in ("ours", "train_ok") and p.get("split") == "dev":
            web_ok.add((p["platform"], p["task_id"]))
    return {k: f for k, f in fam.items() if splits[k] == {"dev"} and (k[0] in DESKTOP_OS or k in web_ok)}


def run_episodes(roots: Iterable[Path], fam: dict[tuple[str, str], str], stats: collections.Counter) -> list[dict[str, Any]]:
    """Successful prompt-v2 plain-arm recordings of rights-clear dev tasks (:func:`run_families`)."""
    out = []
    for root in roots:
        for res in sorted(Path(root).rglob("results.jsonl")):
            for line in res.open(encoding="utf-8"):
                r = json.loads(line)
                if not (r.get("success") and r.get("valid", True) and r.get("done_called")) or r.get("timed_out"):
                    stats["runs_not_success"] += 1
                    continue
                if r.get("planner_nudges"):
                    stats["runs_nudged"] += 1
                    continue
                trace = res.parent / "logs" / f"{r.get('launch_id', '')}.planner.jsonl"
                got = planner_transcript(trace) if trace.is_file() else None
                if got is None:
                    stats["runs_missing_transcript"] += 1
                    continue
                messages, start = got
                plat = platform_key(start.get("platform", ""), start.get("desktop_os", ""))
                if start.get("prompt_version") != "v2":
                    stats["runs_not_prompt_v2"] += 1
                    continue
                family = fam.get((plat, r["task_id"]))
                if family is None:
                    stats["runs_not_clear_dev"] += 1
                    continue
                calls = transcript_calls(messages)
                if calls is None:
                    stats["runs_multi_turn"] += 1
                    continue
                out.append({"platform": plat, "task_id": r["task_id"], "family": family, "transcript": str(trace),
                            "goal": messages[1]["content"], "calls": calls})
    return out


def episode_items(ep: dict[str, Any], goals: dict[str, str], schemas: dict[str, Any], result_chars: int, keep: int,
                  stub_chars: int, validators: dict[str, dict[str, Any]], stats: collections.Counter) -> list[Item]:
    plat = ep["platform"]
    prof = schemas.get(plat)
    if prof is None:
        stats["drop_episode:no_schemas_for_platform"] += 1
        return []
    if "calls" in ep:  # a planner recording: its own goal message and receipts
        calls, goal = ep["calls"], ep["goal"]
    else:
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
                    "tool": call.tool, "op": "finish" if call.tool == "done" else call.tool, "after_error": bool(n and receipt_failed(calls[n - 1])), "source": ep.get("source", "native"),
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
    if args.runs:
        runs = run_episodes([Path(r) for r in args.runs], run_families(Path(args.ledger), Path(args.pool)), stats)
        for ep in runs:
            ep["source"] = "native-v2-recording"
        stats["run_episodes"] = len(runs)
        eps += runs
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
    if args.valid_from:
        valid_fams = {json.loads(line)["family"] for line in (Path(args.valid_from) / "valid.jsonl").open(encoding="utf-8")}
    elif args.valid_families_from:
        valid_fams = set(json.loads(Path(args.valid_families_from).read_text())["valid_families"])
    else:
        valid_fams = valid_families(collections.Counter(it.meta["family"] for it in items), args.valid_frac)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    split = {"train": [it for it in items if it.meta["family"] not in valid_fams],
             "valid": [it for it in items if it.meta["family"] in valid_fams]}
    if args.valid_from:  # the earlier set's valid examples verbatim, only the system prompt turned to prompt v2
        split["valid"] = []
        for line in (Path(args.valid_from) / "valid.jsonl").open(encoding="utf-8"):
            row = json.loads(line)
            meta = {k: v for k, v in row.items() if k not in ("messages", "tools")}
            meta.setdefault("source", "native")
            msgs = [{**row["messages"][0], "content": to_prompt_v2(row["messages"][0]["content"], meta["platform"])},
                    *row["messages"][1:]]
            split["valid"].append(Item(msgs, meta))
        stats["valid_from_examples"] = len(split["valid"])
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
        "by_source": {k: dict(collections.Counter(it.meta["source"] for it in v)) for k, v in split.items()},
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
    s2 = sub.add_parser("schemas-v2")
    s2.add_argument("--base", required=True)
    s2.add_argument("--out", required=True)
    s2.add_argument("roots", nargs="+")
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
    b.add_argument("--runs", nargs="*", default=[], help="prompt-v2 plain-arm recording roots (bench results.jsonl)")
    b.add_argument("--valid-families-from", default="", help="card.json whose valid_families to keep")
    b.add_argument("--ledger", default="runs/planner-data/freeze/ledger.jsonl")
    b.add_argument("--valid-from", default="", help="set directory whose valid.jsonl to reuse (prompt turned to v2)")
    args = ap.parse_args(argv)
    if args.cmd == "schemas":
        got = extract_schemas([Path(r) for r in args.roots])
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(got, indent=1, ensure_ascii=False))
        print({k: (len(v["tools"]), len(v["system_prompt"])) for k, v in got.items()})
        return 0
    if args.cmd == "schemas-v2":
        got = schemas_v2(json.loads(Path(args.base).read_text()), [Path(r) for r in args.roots])
        Path(args.out).write_text(json.dumps(got, indent=1, ensure_ascii=False))
        print({k: (len(v["tools"]), len(v["system_prompt"]), v.get("prompt_check", v.get("source"))) for k, v in got.items()})
        return 0
    card = build(args)
    print(json.dumps({k: v for k, v in card.items() if k != "pipeline"}, indent=1))
    print(json.dumps(card["pipeline"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
