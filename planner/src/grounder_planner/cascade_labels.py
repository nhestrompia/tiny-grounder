"""Labels for the cascade's verifier and router, built from recorded native Haiku runs (no new spend).

One *state* is the goal plus the receipts the run had seen so far. :func:`render_state` turns it into the text the
small classifiers read: the goal first, then the last ``keep`` receipts oldest to newest, the most recent one last and
in full (within the budget). Receipts are compressed first (:func:`compress_receipt`): refs, coordinate frames and
per-row action lists are dropped, because the classifiers judge outcomes, not targets.

Verifier ("is the goal satisfied by the evidence shown?"):

* positive: the state right before a checker-passed ``done`` tagged completed or answered. For completed (action)
  goals every state from the last successful act on is positive: the reads after it only confirmed the outcome.
  For answered goals, when the call before done was a snapshot that only re-read an act whose receipt already
  carried the outcome (the rebalance rule of ``planner/finetune/rebalance.py``), the state right after the act is
  a positive too ("the act was enough");
* negative: every earlier state of the same run, and every state of a run whose checker failed. The state before a
  done in a failed run is a *false-success* negative, kept and counted on its own;
* left out: states after a failed call (the cascade only asks after a successful effect or read), and states before
  a done tagged blocked or not_found (the planner never builds those from a yes).

Router: Haiku's next tool for each state of a passed run, mapped to :data:`ROUTER_LABELS`. A redundant snapshot is
collapsed into the call after it; a target of done, screenshot or context is not a router example.

    uv run python -m grounder_planner.cascade_labels build --ft-root <fine-tune worktree> --out runs/planner-cascade/labels
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

STATE_BUDGET = 2400  # characters of state text; about 750 encoder tokens of compressed JSON
OLD_CHARS = 300  # characters kept of each older receipt
ROUTER_LABELS = ("act", "find", "snapshot", "read_rows", "open", "ocr", "ask")
TEACHER = "claude:claude-haiku-5-5"
CLEAR_RIGHTS = ("ours", "train_ok")
EVIDENCE = re.compile(r'"(readback|state_changes|record_diff|changed|first_rows|rows)"')
READS = {"find", "read_rows", "ocr", "snapshot"}
DROP_KEYS = {"ref", "refs", "target_ref", "coordinate_frame", "coordinate_use", "actions", "operations", "url", "image",
             "window_bounds", "pid", "window_id", "handle", "key", "document"}
LAUNCH_TIME = re.compile(r"__(\d{8})T\d{6}Z")
BASE_URL = re.compile(r"http://127\.0\.0\.1:\d+")


@dataclass
class Call:
    tool: str
    args: dict[str, Any]
    text: str = ""
    is_error: bool = False


@dataclass
class Example:
    text: str
    label: Any  # verifier: 0/1; router: a label from ROUTER_LABELS
    meta: dict[str, Any] = field(default_factory=dict)

    def row(self) -> dict[str, Any]:
        return {"text": self.text, "label": self.label, **self.meta}


# ---------------------------------------------------------------- transcripts


def _rows(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                yield row


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    texts = [str(b.get("text") or "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text"]
    if not texts and any(isinstance(b, dict) and b.get("type") == "image" for b in content or []):
        return "[image]"
    return "\n".join(texts)


def read_transcript(path: str | Path) -> tuple[list[Call], int]:
    """The first user turn's MCP calls of a Claude Code stream-json transcript, in order, and the user-turn count."""
    pending: dict[str, Call] = {}
    order: list[str] = []
    turns = 0
    for row in _rows(Path(path)):
        kind = row.get("type")
        msg = row.get("message") if isinstance(row.get("message"), dict) else {}
        content = msg.get("content")
        if kind == "user":
            blocks = content if isinstance(content, list) else []
            if isinstance(content, str) or (any(isinstance(b, dict) and b.get("type") == "text" for b in blocks)
                                            and not any(isinstance(b, dict) and b.get("type") == "tool_result" for b in blocks)):
                turns += 1
                continue
            for b in blocks:
                if isinstance(b, dict) and b.get("type") == "tool_result" and str(b.get("tool_use_id")) in pending:
                    call = pending[str(b.get("tool_use_id"))]
                    call.text = _result_text(b.get("content"))
                    call.is_error = bool(b.get("is_error"))
        elif kind == "assistant" and turns <= 1:
            for b in content or []:
                if isinstance(b, dict) and b.get("type") == "tool_use" and str(b.get("name") or "").startswith("mcp__"):
                    args = b.get("input") if isinstance(b.get("input"), dict) else {}
                    pending[str(b.get("id"))] = Call(str(b["name"]).split("__")[-1], args)
                    order.append(str(b.get("id")))
    return [pending[i] for i in order], max(turns, 1)


def call_failed(call: Call) -> bool:
    if call.is_error:
        return True
    t = (call.text or "").lstrip()
    if not t.startswith("{"):
        return False
    try:
        rec = json.loads(t)
    except json.JSONDecodeError:
        return '"error"' in t[:400]
    if not isinstance(rec, dict):
        return False
    if rec.get("ok") is False or isinstance(rec.get("error"), dict):
        return True
    data = rec.get("data")
    return isinstance(data, dict) and (data.get("status") in ("failed", "error", "stopped") or isinstance(data.get("error"), dict))


def done_tag(call: Call) -> str:
    res = call.args.get("result") if isinstance(call.args.get("result"), dict) else call.args
    for tag in ("answered", "completed", "blocked", "not_found"):
        if isinstance(res, dict) and tag in res:
            return tag
    return "completed" if not res else "other"


def act_had_evidence(call: Call) -> bool:
    return call.tool == "act" and not call_failed(call) and bool(EVIDENCE.search(call.text or ""))


# ---------------------------------------------------------------- state text


def _prune(node: Any, depth: int = 0) -> Any:
    if isinstance(node, dict):
        return {k: _prune(v, depth + 1) for k, v in node.items() if k not in DROP_KEYS}
    if isinstance(node, list):
        return [_prune(v, depth + 1) for v in node]
    return node


def compress_receipt(text: str) -> str:
    """A receipt without the fields that only matter for targeting (refs, frames, action lists). Non-JSON stays."""
    t = (text or "").strip()
    if not t.startswith("{"):
        return t
    try:
        rec = json.loads(t)
    except json.JSONDecodeError:
        return t
    rec = _prune(rec)
    if isinstance(rec, dict) and not isinstance(rec.get("surface"), dict):
        rec.pop("surface", None)
    return json.dumps(rec, ensure_ascii=False, separators=(",", ":"))


def _drop_refs(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _drop_refs(v) for k, v in node.items() if k not in ("ref", "refs")}
    if isinstance(node, list):
        return [_drop_refs(v) for v in node]
    return node


def _args_brief(args: dict[str, Any], cap: int = 200) -> str:
    s = json.dumps(_drop_refs(args), ensure_ascii=False, separators=(",", ":"))
    return s if len(s) <= cap else s[:cap] + "…"


def _clip(text: str, cap: int) -> str:
    if len(text) <= cap:
        return text
    head = int(cap * 0.7)
    return text[:head] + " … " + text[-(cap - head - 3):]


def goal_core(goal: str) -> str:
    """The task sentence(s) of a bench goal, without the shared boilerplate around it."""
    text = goal or ""
    m = re.search(r"Task Objective:\*{0,2}\s*`?([^\n`]+)", text)
    if m:
        return m.group(1).strip()
    m = re.search(r"(?:^|\n)Task:\s*(.+?)(?:\n\n|$)", text, re.S)
    if m:
        return m.group(1).strip()
    m = re.match(r"\s*Goal:\s*(.+?)(?:\n|$)", text)
    if m:
        return m.group(1).strip()
    return text.strip()


LATEST = "=== latest ==="


def render_state(goal: str, history: list[Call], keep: int = 3, budget: int = STATE_BUDGET, goal_chars: int = 500,
                 old_chars: int = OLD_CHARS) -> str:
    """Three parts: a head (the goal and the latest call with its arguments), the older calls of the window with
    clipped receipts, and the latest call's receipt last, as full as the budget allows::

        GOAL: <goal>
        NOW: [k] <tool> <arguments>
        [k-2] ... / [k-1] ...
        === latest ===
        [k] <tool> <arguments>
        <receipt>
    """
    g = _clip(" ".join(goal_core(goal).split()), goal_chars)
    if not history:
        return f"GOAL: {g}\nNOW: [0] no calls yet\n{LATEST}\n[no calls yet]"
    recent = history[-keep:]
    blocks = []
    for i, c in enumerate(recent):
        head = f"[{len(history) - len(recent) + i + 1}] {c.tool} {_args_brief(c.args)}" + (" FAILED" if call_failed(c) else "")
        blocks.append((head, compress_receipt(c.text)))
    room = budget - len(g) - len(blocks[-1][0]) - 40
    older = []
    for head, body in blocks[:-1]:
        older.append(f"{head}\n{_clip(body, old_chars)}")
        room -= len(older[-1]) + 1
    head, body = blocks[-1]
    latest = f"{head}\n{_clip(body, max(300, room - len(head)))}"
    return "\n".join([f"GOAL: {g}", f"NOW: {head}", *older, LATEST, latest])


def split_state(text: str) -> tuple[str, str, str]:
    """(head, older, latest) of a :func:`render_state` text (head = the GOAL and NOW lines)."""
    lines = text.split("\n", 2)
    head = "\n".join(lines[:2])
    rest = lines[2] if len(lines) > 2 else ""
    older, _, latest = rest.partition(LATEST)
    return head, older.strip("\n"), latest.strip("\n")


def pack_ids(encode, text: str, max_len: int, cls: int, sep: int, head_tokens: int = 160) -> list[int]:
    """Token ids for the encoders: [CLS] head [SEP] older-tail latest-head [SEP]. The head is cut at ``head_tokens``;
    when the rest is too long the older receipts lose their beginning first, then the latest receipt its end, so
    the latest call's outcome (the start of its receipt) is always kept. ``encode`` maps text to ids (no specials)."""
    head, older, latest = split_state(text)
    h = encode(head)[:head_tokens]
    lat = encode(latest)
    old = encode(older) if older else []
    room = max_len - len(h) - 3
    lat = lat[:room]
    old = old[-(room - len(lat)):] if room - len(lat) > 0 else []
    return [cls, *h, sep, *old, *lat, sep]


def classifier_text(platform: str, state_text: str) -> str:
    """What the encoder reads: the platform on the goal line, then the state text."""
    return f"[{platform}] {state_text}"  # the platform tag lands in the head


# ---------------------------------------------------------------- episodes → examples


def episode_examples(goal: str, calls: list[Call], passed: bool, meta: dict[str, Any], keep: int = 3,
                     budget: int = STATE_BUDGET) -> tuple[list[Example], list[Example], collections.Counter]:
    """Verifier and router examples of one run (see the module docstring)."""
    stats: collections.Counter = collections.Counter()
    ver: list[Example] = []
    rou: list[Example] = []
    last = len(calls) - 1
    final_done = last >= 0 and calls[last].tool == "done"
    tag = done_tag(calls[last]) if final_done else ""
    pre_done = last - 1 if final_done else None  # index of the call whose state precedes done
    collapse_pos = None
    if passed and final_done and pre_done is not None and pre_done >= 1 and calls[pre_done].tool == "snapshot" \
            and act_had_evidence(calls[pre_done - 1]):
        collapse_pos = pre_done - 1
    # An action goal (done tagged completed) is met from its last successful effect on: the reads Haiku made after
    # it only confirmed the outcome. Those states are positives too.
    met_from = pre_done
    if passed and final_done and tag == "completed" and pre_done is not None:
        effects = [i for i in range(pre_done + 1) if calls[i].tool == "act" and not call_failed(calls[i])]
        if effects:
            met_from = effects[-1]
    for k in range(-1, last + (0 if final_done else 1)):
        hist = calls[:k + 1]
        text = render_state(goal, hist, keep, budget)
        from .cascade_features import features  # noqa: PLC0415  (cascade_features imports this module)

        m = {**meta, "step": k + 1, "passed": passed, "features": features(goal, hist, meta.get("platform", ""))}
        after_ok = k >= 0 and not call_failed(calls[k]) and calls[k].tool != "done"
        # verifier
        if after_ok:
            if passed and final_done and (k == collapse_pos or (met_from is not None and met_from <= k <= pre_done)):
                if tag in ("completed", "answered"):
                    kind = "pre_done" if k == pre_done else ("act_was_enough" if k == collapse_pos else "after_last_effect")
                    ver.append(Example(text, 1, {**m, "kind": kind, "tag": tag}))
                else:
                    stats[f"verifier_skipped_done_{tag}"] += 1
            elif not passed and final_done and k == pre_done:
                ver.append(Example(text, 0, {**m, "kind": "false_success", "tag": tag}))
            else:
                ver.append(Example(text, 0, {**m, "kind": "earlier" if passed else "failed_run"}))
        elif k >= 0:
            stats["verifier_skipped_after_failed_call"] += 1
        # router (passed runs only; the next call is the label)
        if not passed or k + 1 > last:
            continue
        nxt = k + 1
        if k >= 0 and calls[nxt].tool == "snapshot" and act_had_evidence(calls[k]) and nxt + 1 <= last:
            stats["router_redundant_snapshot_collapsed"] += 1
            nxt += 1
        tool = calls[nxt].tool
        if tool in ("done", "screenshot", "context", "run"):
            stats[f"router_skipped_{tool}"] += 1
            continue
        if tool not in ROUTER_LABELS:
            stats["router_skipped_other"] += 1
            continue
        rou.append(Example(text, tool, {**m, "kind": "next_tool", "after_error": bool(k >= 0 and call_failed(calls[k]))}))
    return ver, rou, stats


# ---------------------------------------------------------------- sources


def goal_text(template: str, transcript: str, calls: list[Call]) -> str | None:
    text = template
    if "@@DATE_LINE@@" in text:
        m = LAUNCH_TIME.search(Path(transcript).name)
        date = datetime.strptime(m.group(1), "%Y%m%d").replace(tzinfo=timezone.utc).strftime("%Y-%m-%d") if m else ""
        text = text.replace("@@DATE_LINE@@", f"The virtual machine's local date is {date}; interpret relative dates "
                                             "using that date.\n" if date else "")
    if "@@BASE@@" in text:
        base = next((m.group(0) for c in calls for m in [BASE_URL.search(c.text or "")] if m), None)
        if base is None:
            return None
        text = text.replace("@@BASE@@", base)
    return text


def load_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    yield from _rows(path)


def select_episodes(pool: Path, ledger: Path, inventory: Path, splits: dict[str, Any],
                    stats: collections.Counter, max_per_task: int = 6, seed: int = 17,
                    max_passed_per_task: int | None = None) -> list[dict[str, Any]]:
    """Haiku runs of rights-clear dev families: passed runs from the freeze pool, failed runs from the ledger."""
    inv = {r["sha256"]: r for r in load_jsonl(inventory)}
    fam_split = {k: v.get("split") for k, v in (splits.get("families") or {}).items()}
    rights: dict[str, str] = {}
    out = []
    for p in load_jsonl(pool):
        if p.get("agent") != TEACHER:
            continue
        rights.setdefault(p.get("family_id") or "", p.get("rights") or "")
        if p.get("rights") not in CLEAR_RIGHTS or p.get("split") != "dev":
            stats["pool_not_clear_dev"] += 1
            continue
        if (p.get("features") or {}).get("extra_user_turns"):
            stats["pool_multi_turn"] += 1
            continue
        r = inv.get(p["sha256"]) or {}
        if not (r.get("success") and r.get("valid", True)):
            continue
        out.append({"platform": p["platform"], "task_id": p["task_id"], "family": p.get("family_id") or "",
                    "transcript": r.get("agent_log") or "", "sha256": p["sha256"], "passed": True})
    for row in load_jsonl(ledger):
        if row.get("reason") != "failed" or row.get("split") != "dev":
            continue
        r = inv.get(row["sha256"]) or {}
        if r.get("agent") != TEACHER or r.get("success") or not r.get("valid", True):
            continue
        fam = row.get("family_id") or ""
        if fam_split.get(fam, "dev") != "dev":
            stats["failed_not_dev_family"] += 1
            continue
        if row["platform"] == "web" and rights.get(fam) not in CLEAR_RIGHTS:
            stats["failed_rights_unclear"] += 1
            continue
        out.append({"platform": row["platform"], "task_id": row["task_id"], "family": fam,
                    "transcript": r.get("agent_log") or "", "sha256": row["sha256"], "passed": False})
    # cap per task and outcome, seeded by hash so reruns pick the same runs
    by: dict[tuple[str, str, bool], list[dict[str, Any]]] = collections.defaultdict(list)
    for ep in out:
        by[(ep["platform"], ep["task_id"], ep["passed"])].append(ep)
    kept = []
    for key, eps in sorted(by.items()):
        eps.sort(key=lambda e: hashlib.sha256(f"{seed}:{e['sha256']}".encode()).hexdigest())
        cap = (max_passed_per_task or max_per_task) if key[2] else max_per_task
        stats["episodes_capped"] += max(0, len(eps) - cap)
        kept += eps[:cap]
    return kept


def family_folds(families: Iterable[str], k: int = 5, salt: str = "cascade-2026-12-27") -> dict[str, int]:
    """Deterministic group folds by family, balanced within each platform."""
    fams = sorted(set(families))
    by_plat: dict[str, list[str]] = collections.defaultdict(list)
    for f in fams:
        by_plat[f.split(":")[0]].append(f)
    out = {}
    for plat, fs in by_plat.items():
        fs.sort(key=lambda f: hashlib.sha256(f"{salt}:{f}".encode()).hexdigest())
        for i, f in enumerate(fs):
            out[f] = i % k
    return out


def build(args: argparse.Namespace) -> dict[str, Any]:
    ft = Path(args.ft_root)
    stats: collections.Counter = collections.Counter()
    splits = json.loads(Path(args.splits).read_text())
    goals = json.loads((ft / "runs/planner-ft/native/goals.json").read_text())
    eps = select_episodes(ft / "runs/planner-data/freeze/pool.jsonl", ft / "runs/planner-data/freeze/ledger.jsonl",
                          ft / "runs/planner-data/inventory-merged/runs.jsonl", splits, stats, args.max_per_task,
                          max_passed_per_task=args.max_passed_per_task)
    ver: list[Example] = []
    rou: list[Example] = []
    for ep in eps:
        path = ep["transcript"]
        if not path or not Path(path).is_file():
            stats["missing_transcript"] += 1
            continue
        template = goals.get(f"{ep['platform']}:{ep['task_id']}")
        if template is None:
            stats["no_goal_text"] += 1
            continue
        calls, turns = read_transcript(path)
        # The cascade is text only and never takes a screenshot: leave screenshots out of the history it learns from.
        shots = sum(c.tool == "screenshot" for c in calls)
        stats["screenshots_removed"] += shots
        calls = [c for c in calls if c.tool != "screenshot"]
        if turns > 1:
            stats["multi_turn"] += 1
            continue
        goal = goal_text(template, path, calls)
        if goal is None:
            stats["no_base_url"] += 1
            continue
        stats["episodes_passed" if ep["passed"] else "episodes_failed"] += 1
        meta = {"platform": ep["platform"], "task_id": ep["task_id"], "family": ep["family"], "episode": ep["sha256"][:16],
                "goal": goal}
        v, r, s = episode_examples(goal, calls, ep["passed"], meta, args.keep, args.budget)
        stats.update(s)
        ver += v
        rou += r
    # dedup identical (task, text) pairs; a conflicting label keeps the negative (precision first) / first router label
    def dedup(rows: list[Example], prefer_neg: bool) -> list[Example]:
        seen: dict[tuple[str, str], Example] = {}
        for ex in rows:
            key = (ex.meta["task_id"], re.sub(r"\br\d+\b", "r#", ex.text))
            if key in seen:
                stats["dedup_dropped"] += 1
                if prefer_neg and ex.label == 0 and seen[key].label == 1:
                    stats["dedup_conflict_to_negative"] += 1
                    seen[key] = ex
                continue
            seen[key] = ex
        return list(seen.values())

    ver, rou = dedup(ver, True), dedup(rou, False)
    folds = family_folds([e.meta["family"] for e in ver + rou], args.folds)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, rows in (("verifier", ver), ("router", rou)):
        with (out / f"{name}.jsonl").open("w", encoding="utf-8") as fh:
            for ex in rows:
                fh.write(json.dumps({**ex.row(), "fold": folds[ex.meta["family"]]}, ensure_ascii=False) + "\n")
    card = {
        "keep": args.keep, "budget_chars": args.budget, "folds": args.folds, "max_per_task": args.max_per_task, "max_passed_per_task": args.max_passed_per_task,
        "families": len(folds),
        "verifier": {"examples": len(ver), "positive": sum(e.label for e in ver),
                     "by_kind": dict(collections.Counter(e.meta["kind"] for e in ver)),
                     "by_platform": {p: [sum(1 for e in ver if e.meta["platform"] == p and e.label == y) for y in (1, 0)]
                                     for p in sorted({e.meta["platform"] for e in ver})}},
        "router": {"examples": len(rou), "by_label": dict(collections.Counter(e.label for e in rou).most_common()),
                   "by_platform": dict(collections.Counter(e.meta["platform"] for e in rou))},
        "pipeline": dict(sorted(stats.items())),
    }
    (out / "card.json").write_text(json.dumps(card, indent=1))
    return card


def guard_input(out: Path) -> Path:
    """One row per distinct (platform, task_id, goal) of the label files, for ``tools.split_guard``."""
    seen: dict[tuple[str, str, str], dict[str, str]] = {}
    for name in ("verifier", "router"):
        for r in load_jsonl(out / f"{name}.jsonl"):
            seen.setdefault((r["platform"], r["task_id"], r["goal"]),
                            {"platform": r["platform"], "task_id": r["task_id"], "goal": r["goal"]})
    path = out / "guard-input.jsonl"
    path.write_text("".join(json.dumps(v, ensure_ascii=False) + "\n" for v in seen.values()), encoding="utf-8")
    return path


def apply_guard(out: Path, report: Path) -> dict[str, Any]:
    """Drop every label whose goal ``tools.split_guard`` flagged (report rows index ``guard-input.jsonl``)."""
    keys = [(r["platform"], r["task_id"], r["goal"]) for r in load_jsonl(out / "guard-input.jsonl")]
    flagged = {keys[int(r["index"])] for r in load_jsonl(report)}
    section: dict[str, Any] = {"flagged_goals": len(flagged),
                               "flagged_tasks": sorted({k[1] for k in flagged})}
    for name in ("verifier", "router"):
        rows = list(load_jsonl(out / f"{name}.jsonl"))
        kept = [r for r in rows if (r["platform"], r["task_id"], r["goal"]) not in flagged]
        (out / f"{name}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept), encoding="utf-8")
        section[name] = {"before": len(rows), "after": len(kept),
                         "positive_after": sum(1 for r in kept if r["label"] == 1) if name == "verifier" else None}
    card = json.loads((out / "card.json").read_text())
    card["split_guard"] = section
    (out / "card.json").write_text(json.dumps(card, indent=1))
    return section


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="cascade verifier/router labels from native Haiku runs")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--ft-root", required=True, help="checkout holding runs/planner-data and runs/planner-ft (read-only)")
    b.add_argument("--splits", default=str(Path(__file__).resolve().parents[3] / "configs/planner-splits.json"))
    b.add_argument("--out", required=True)
    b.add_argument("--keep", type=int, default=3)
    b.add_argument("--budget", type=int, default=STATE_BUDGET)
    b.add_argument("--folds", type=int, default=5)
    b.add_argument("--max-per-task", type=int, default=6, help="failed runs kept per task")
    b.add_argument("--max-passed-per-task", type=int, default=12)
    g = sub.add_parser("guard", help="drop labels flagged by tools.split_guard (run the guard on guard-input.jsonl)")
    g.add_argument("--out", required=True)
    g.add_argument("--report", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "guard":
        print(json.dumps(apply_guard(Path(a.out), Path(a.report)), indent=1))
        return 0
    card = build(a)
    guard_input(Path(a.out))
    print(json.dumps(card, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
