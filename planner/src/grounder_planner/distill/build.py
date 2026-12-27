"""Build the Step 4 fine-tune data: (system, goal + compact state, decision) turns from verified dev trajectories.

    uv run --project planner python -m grounder_planner.distill.build --out runs/planner-sft/v1 \
        --pool runs/planner-data/freeze/pool.jsonl --inventory runs/planner-data/inventory-merged/runs.jsonl \
        --families runs/planner-data/families/families.json --split configs/planner-splits.json \
        --profiles runs/planner-ft/profiles.json --recordings runs/planner-ft/rec

Two sources:

* compact planner traces (Haiku through ``planner:compact-haiku``): each accepted decision is already a training
  turn, with the exact system prompt and state the planner rendered;
* direct MCP traces (Haiku calling tiny-grounder itself): replayed through the compact planner
  (:mod:`grounder_planner.distill.replay`); unmappable steps are dropped and counted.

Only dev-split families with rights ``ours``/``train_ok`` and a verified success (or a passed conversation turn) are
used. A decision whose call the server rejected is dropped; the recovery after it is kept. Near-identical states are
deduplicated, repeats per task are capped, every family is held under ``--max-family-share`` of the examples, and 10%
of the dev families (by hash) are held out as the early-stopping validation file. Writes ``train.jsonl``,
``valid.jsonl`` and ``card.json`` (counts only) to ``--out``; keep it under ``runs/`` (task text, not committed).
"""
from __future__ import annotations

import argparse
import collections
import hashlib
from collections import Counter
import json
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from ..compact import compact_system_prompt
from .replay import replay
from .sources import read_claude, read_compact

PLATFORM_OF = {"web": "web", "mac": "desktop", "windows": "desktop"}
DESKTOP_OS = {"mac": "macos", "windows": "windows", "web": ""}
BRANCH_KEYS = {
    "act": (),  # steps, built above
    "query": ("query",),
    "inspect": ("target", "text"),
    "read": ("text",),
    "ask": ("text",),
    "finish": ("tag", "answer", "evidence"),
    "stop": ("text",),
}
QUERY_ORDER = ("find", "collection", "scope", "sort", "limit")
TEACHERS = {"claude:claude-haiku-5-5", "planner:compact-haiku"}
# Step 0 fixtures and targeted states stay out of training: they are the dev evaluation's least-seen cases.
EVAL_ONLY_TASKS = re.compile(r"^(form-confirm|products-final|reviews-lowest|table-total)")


class Reject(ValueError):
    pass


def canonical(decision: dict[str, Any]) -> str:
    """The decision exactly as the constrained grammar emits it: the op's branch keys in schema order, every key
    present, compact separators. Raises Reject when it would not fit the grammar."""
    op = decision.get("op")
    if op not in BRANCH_KEYS:
        raise Reject("bad_op")
    out: dict[str, Any] = {"op": op}
    if op == "act":
        # the act branch is a list of 1-16 steps; a single-step decision with top-level target/action/text is one
        raw = decision.get("steps") or [{k: decision.get(k) for k in ("target", "action", "text", "amount", "find")}]
        if not isinstance(raw, list) or not 1 <= len(raw) <= 16:
            raise Reject("bad_steps")
        steps = []
        for st in raw:
            if not isinstance(st, dict) or not st.get("action"):
                raise Reject("bad_step")
            item = {"target": st.get("target"), "action": st["action"], "text": st.get("text")}
            if item["text"] is not None and not isinstance(item["text"], str):
                item["text"] = str(item["text"])
            if item["text"] is not None and len(item["text"]) > 400:
                raise Reject("long_text")
            for opt in ("amount", "find"):
                if st.get(opt) not in (None, ""):
                    item[opt] = st[opt]
            steps.append(item)
        out["steps"] = steps
    for key in BRANCH_KEYS[op]:
        value = decision.get(key)
        if key == "query":
            q = value if isinstance(value, dict) else {}
            value = {k: q[k] for k in QUERY_ORDER if q.get(k) not in (None, "")}
            if not value:
                raise Reject("empty_query")
            if "find" in value and len(str(value["find"])) > 80:
                raise Reject("long_find")
            if "limit" in value:
                try:
                    value["limit"] = max(1, min(50, int(value["limit"])))
                except (TypeError, ValueError):
                    raise Reject("bad_limit") from None
        elif key == "tag":
            # the finish tag (answered | completed | not_found | blocked); an untagged finish with a value answers
            value = value or ("answered" if decision.get("answer") not in (None, "") else "completed")
            if value not in ("answered", "completed", "not_found", "blocked"):
                raise Reject("bad_tag")
        elif key == "evidence":
            value = [str(v) for v in (value or [])][:3]
        elif key == "text":
            if value is not None and not isinstance(value, str):
                value = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
            cap = 300 if op in ("ask", "stop") else 400
            if op in ("ask", "stop") and not value:
                raise Reject("empty_text")
            if value is not None and len(value) > cap:
                raise Reject("long_text")
        elif key == "answer":
            if isinstance(value, str) and len(value) > 300:
                raise Reject("long_answer")
            if isinstance(value, list):
                if len(value) > 20 or any(not isinstance(v, str) or len(v) > 120 for v in value):
                    raise Reject("bad_answer_list")
            if isinstance(value, dict):
                raise Reject("dict_answer")
        out[key] = value
    reason = re.sub(r"\s+", " ", str(decision.get("reason") or "")).strip()
    words = reason.split(" ")
    reason = " ".join(words[:20])
    if len(reason) > 120:
        reason = reason[:120].rsplit(" ", 1)[0]
    out["reason"] = reason
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


def task_hash(platform: str, task_id: str) -> str:
    return hashlib.sha256(f"{platform}:{task_id}".encode()).hexdigest()[:16]


@dataclass
class Index:
    """Task metadata: goal, family, split and scope by (platform, task_id)."""
    goal: dict[tuple[str, str], str] = field(default_factory=dict)
    family: dict[tuple[str, str], str] = field(default_factory=dict)
    scope: dict[str, str] = field(default_factory=dict)
    split_of_family: dict[str, str] = field(default_factory=dict)
    family_of_hash: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, families_path: Path, split_path: Path) -> "Index":
        idx = cls()
        fam = json.loads(families_path.read_text(encoding="utf-8"))["per_family"]
        for fid, f in fam.items():
            idx.scope[fid] = str(f.get("scope") or "")
            for tid, goal in zip(f.get("tasks") or [], f.get("goals") or []):
                idx.goal[(f["platform"], tid)] = goal
                idx.family[(f["platform"], tid)] = fid
        split = json.loads(split_path.read_text(encoding="utf-8"))
        for fid, f in split["families"].items():
            idx.split_of_family[fid] = f["split"]
            for h in f.get("task_hashes") or []:
                idx.family_of_hash[h] = fid
        return idx

    def family_split(self, platform: str, task_id: str) -> tuple[str, str]:
        fid = self.family_of_hash.get(task_hash(platform, task_id)) or self.family.get((platform, task_id), "")
        return fid, self.split_of_family.get(fid, "unknown")


@dataclass
class Episode:
    source: str  # compact | replay
    platform: str  # web | mac | windows
    task_id: str
    family: str
    path: str
    agent: str


def _bool(v: Any) -> bool:
    return v is True or str(v) in ("True", "true", "1")


def pool_episodes(pool: Path, inventory: Path, idx: Index, stats: collections.Counter) -> list[Episode]:
    inv = {}
    for line in inventory.open(encoding="utf-8"):
        row = json.loads(line)
        inv[row["sha256"]] = row
    out = []
    for line in pool.open(encoding="utf-8"):
        p = json.loads(line)
        if p.get("rights") not in ("ours", "train_ok") or p.get("split") != "dev":
            stats["pool_not_clear_dev"] += 1
            continue
        if p.get("agent") not in TEACHERS:
            stats[f"pool_not_teacher:{p.get('agent')}"] += 1
            continue
        row = inv.get(p["sha256"]) or {}
        path = row.get("agent_log") or row.get("transcript") or ""
        if not path or not Path(path).is_file():
            stats["pool_missing_transcript"] += 1
            continue
        src = "compact" if path.endswith(".planner.jsonl") else "replay"
        out.append(Episode(src, p["platform"], p["task_id"], p.get("family_id") or "", path, p["agent"]))
    return out


def recorded_episodes(roots: Iterable[Path], idx: Index, stats: collections.Counter) -> list[tuple[Episode, dict]]:
    """New compact-haiku recordings under ``roots`` (bench result rows). Only dev families; success from the record
    (single tasks) or from each turn's own check (conversations, decided per turn later)."""
    out = []
    for root in roots:
        for res in Path(root).rglob("results.jsonl"):
            for line in res.open(encoding="utf-8"):
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                agent = row.get("agent") or row.get("model") or ""
                if agent not in ("planner:compact-haiku",):
                    continue
                plat = _platform_of(res, row)
                tid = str(row.get("task_id") or row.get("session") or "")
                fid, split = idx.family_split(plat, tid)
                if split != "dev":
                    stats[f"rec_not_dev:{split}"] += 1
                    continue
                if EVAL_ONLY_TASKS.match(tid):
                    stats["rec_eval_only_task"] += 1
                    continue
                if row.get("valid") is not None and not _bool(row.get("valid")):
                    stats["rec_invalid"] += 1
                    continue
                trace = _trace_path(res.parent, row)
                if trace is None:
                    stats["rec_no_trace"] += 1
                    continue
                out.append((Episode("compact", plat, tid, fid, str(trace), agent), row))
    return out


def _platform_of(res: Path, row: dict[str, Any]) -> str:
    """Recording folders are named haiku-<platform>-<suite> (haiku-mac-dev, haiku-win-pilot, haiku-web-fx)."""
    head = str(res).split("/rec/")[-1].split("/")[0]
    if "-mac" in head:
        return "mac"
    if "-win" in head:
        return "windows"
    return "web"


def extract_profiles(paths: Iterable[Path]) -> dict[str, Any]:
    """The server context a compact session saw (tool names, the act op enum, server instructions), per platform,
    from compact traces recorded with ``server_ops`` in session_start. The newest trace wins."""
    best: dict[str, tuple[float, dict[str, Any]]] = {}
    for path in paths:
        try:
            lines = Path(path).open(encoding="utf-8")
        except OSError:
            continue
        for line in lines:
            if '"session_start"' not in line or '"server_ops"' not in line:
                continue
            row = json.loads(line)
            plat = "web" if row.get("platform") == "web" else ("windows" if row.get("desktop_os") == "windows" else "mac")
            t = float(row.get("time") or 0)
            if plat not in best or t > best[plat][0]:
                best[plat] = (t, {"server_ops": list(row.get("server_ops") or []), "tools": list(row.get("tools") or []),
                                  "instructions": str(row.get("server_instructions") or ""), "source": str(path)})
            break
    return {k: v for k, (_, v) in best.items()}


def _trace_path(base: Path, row: dict[str, Any]) -> Path | None:
    if row.get("transcript"):
        p = base / str(row["transcript"])
        return p if p.is_file() else None
    launch = row.get("launch_id") or row.get("run_id")
    if launch:
        hits = sorted((base / "logs").glob(f"{launch}*.planner.jsonl"))
        if hits:
            return hits[-1]
    return None


@dataclass
class Item:
    messages: list[dict[str, str]]
    meta: dict[str, Any]


def compact_items(ep: Episode, record: dict[str, Any] | None, stats: collections.Counter, idx: Index) -> list[Item]:
    turns = read_compact(ep.path)
    items: list[Item] = []
    single = len(turns) == 1 and all(t.passed is None for t in turns)
    for t in turns:
        if single:
            ok = record is None or _bool(record.get("success"))  # pool rows are successes already
        else:
            ok = t.passed is True
        if not ok:
            stats["compact_turn_not_verified"] += 1
            continue
        if not t.system:
            stats["compact_no_system"] += 1
            continue
        for i, s in enumerate(t.steps):
            if not s["ok"]:
                stats["drop:dispatch_failed"] += 1
                continue
            try:
                content = canonical(s["decision"] or json.loads(s["content"]))
            except (Reject, json.JSONDecodeError) as exc:
                stats[f"drop:{exc}"] += 1
                continue
            items.append(Item([{"role": "system", "content": t.system}, {"role": "user", "content": s["user"]},
                               {"role": "assistant", "content": content}],
                              {"op": s["op"], "step": i + 1, "turn": t.index, "after_error": s["after_error"],
                               "goal": t.goal, "turn_kind": "followup" if t.index > 0 else "first",
                               "goal_source": t.goal_source}))
    return items


def replay_items(ep: Episode, idx: Index, profiles: dict[str, Any], stats: collections.Counter) -> list[Item]:
    goal = idx.goal.get((ep.platform, ep.task_id))
    if not goal:
        stats["replay_no_goal"] += 1
        return []
    prof = profiles.get(ep.platform)
    if not prof:
        stats["replay_no_profile"] += 1
        return []
    tr = read_claude(ep.path)
    if not tr.calls:
        stats["replay_no_calls"] += 1
        return []
    session = replay(tr.calls, goal, PLATFORM_OF[ep.platform], server_ops=prof["server_ops"],
                     tool_names=tr.tools or prof["tools"], instructions=prof["instructions"],
                     desktop_os=DESKTOP_OS[ep.platform])
    st = session.stats
    stats["replay_calls"] += st.recorded_calls
    stats["replay_calls_kept"] += st.kept
    for reason, n in st.drop_reasons.items():
        stats[f"replay_drop:{reason}"] += n
    stats["replay_episodes"] += 1
    stats["replay_complete"] += int(not st.stopped_at)
    if tr.later_calls:
        stats["replay_later_turn_calls_dropped"] += tr.later_calls
    items = []
    for ex in session.examples:
        try:
            content = canonical(ex.decision)
        except Reject as exc:
            stats[f"drop:{exc}"] += 1
            continue
        items.append(Item([{"role": "system", "content": ex.system}, {"role": "user", "content": ex.user},
                           {"role": "assistant", "content": content}],
                          {"op": ex.op, "step": ex.step, "turn": 0, "after_error": ex.after_error, "goal": goal,
                           "turn_kind": "first", "auto_snapshot_missing": ex.auto_snapshot_missing}))
    return items


def state_key(item: Item) -> str:
    """Near-duplicate key: the state with revision numbers and ports masked, plus the decision."""
    user = re.sub(r"\br\d+\b", "r#", item.messages[1]["content"])
    user = re.sub(r":\d{4,5}/", ":#/", user)
    user = re.sub(r"\(step \d+\)", "(step #)", user)
    return hashlib.sha256((user + "\x00" + item.messages[2]["content"]).encode()).hexdigest()


def family_bucket(family: str) -> float:
    return int(hashlib.sha256(f"planner-ft-valid:{family}".encode()).hexdigest()[:8], 16) / 16 ** 8


def valid_families(counts: dict[str, int], frac: float) -> set[str]:
    """Hold out about ``frac`` of each platform's examples as whole families: families in hash order, skipping one
    that would push the platform past ``frac``; at least one family per platform."""
    out: set[str] = set()
    for plat in sorted({f.split(":", 1)[0] for f in counts}):
        fams = sorted((f for f in counts if f.split(":", 1)[0] == plat), key=family_bucket)
        budget, taken = frac * sum(counts[f] for f in fams), 0
        for f in fams:
            if taken + counts[f] <= budget or not taken:
                out.add(f)
                taken += counts[f]
    return out


def balance(items: list[Item], max_share: float, max_episodes_per_task: int, seed: int,
            stats: collections.Counter) -> list[Item]:
    rng = random.Random(seed)
    # cap episodes per task
    by_task: dict[str, list[str]] = collections.defaultdict(list)
    for it in items:
        ep = it.meta["episode"]
        if ep not in by_task[it.meta["task_id"]]:
            by_task[it.meta["task_id"]].append(ep)
    keep_eps: set[str] = set()
    for tid, eps in by_task.items():
        eps = sorted(eps)
        rng.shuffle(eps)
        # native compact episodes first: they carry whole trajectories
        eps.sort(key=lambda e: 0 if e.startswith("compact") else 1)
        keep_eps.update(eps[:max_episodes_per_task])
        stats["cap_episodes_dropped"] += max(0, len(eps) - max_episodes_per_task)
    items = [it for it in items if it.meta["episode"] in keep_eps]
    # family share cap (iterate: removing from big families shrinks the total)
    for _ in range(20):
        total = len(items)
        counts = collections.Counter(it.meta["family"] for it in items)
        cap = max(1, int(max_share * total))
        over = {f: n for f, n in counts.items() if n > cap}
        if not over:
            break
        kept: list[Item] = []
        seen: collections.Counter = collections.Counter()
        order = list(items)
        rng.shuffle(order)
        # finishing and abstaining turns are rarer: keep them first when cutting a family
        order.sort(key=lambda it: 0 if it.meta["op"] in ("finish", "ask", "stop") else 1)
        drop = set()
        for it in order:
            f = it.meta["family"]
            if f in over:
                if seen[f] >= cap:
                    drop.add(id(it))
                    continue
                seen[f] += 1
        stats["family_cap_dropped"] += len(drop)
        items = [it for it in items if id(it) not in drop]
    return items


def build(args: argparse.Namespace) -> dict[str, Any]:
    stats: collections.Counter = collections.Counter()
    idx = Index.load(Path(args.families), Path(args.split))
    profiles = json.loads(Path(args.profiles).read_text(encoding="utf-8")) if args.profiles else {}
    items: list[Item] = []
    episodes: list[tuple[Episode, dict | None]] = [(e, None) for e in pool_episodes(Path(args.pool), Path(args.inventory), idx, stats)]
    episodes += recorded_episodes([Path(r) for r in args.recordings], idx, stats)
    for ep, record in episodes:
        if EVAL_ONLY_TASKS.match(ep.task_id):
            stats["eval_only_task"] += 1
            continue
        fid, split = idx.family_split(ep.platform, ep.task_id)
        if split != "dev":
            stats[f"not_dev:{split}"] += 1
            continue
        ep.family = ep.family or fid
        if ep.source == "compact":
            got = compact_items(ep, record, stats, idx)
        elif args.no_replay:
            continue
        else:
            got = replay_items(ep, idx, profiles, stats)
        tag = f"{ep.source}:{hashlib.sha256(ep.path.encode()).hexdigest()[:12]}"
        for it in got:
            it.meta.update(platform=ep.platform, task_id=ep.task_id, family=ep.family, source=ep.source,
                           episode=tag, scope=idx.scope.get(ep.family, ""))
        stats[f"episodes:{ep.source}"] += 1
        stats[f"episodes_with_examples:{ep.source}"] += int(bool(got))
        items += got
    stats["examples_before_dedup"] = len(items)
    seen: set[str] = set()
    unique = []
    for it in items:
        k = state_key(it)
        if k in seen:
            stats["dedup_dropped"] += 1
            continue
        seen.add(k)
        unique.append(it)
    items = balance(unique, args.max_family_share, args.max_episodes_per_task, args.seed, stats)
    valid_fams = valid_families(Counter(it.meta["family"] for it in items), args.valid_frac)
    train = [it for it in items if it.meta["family"] not in valid_fams]
    valid = [it for it in items if it.meta["family"] in valid_fams]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, rows in (("train", train), ("valid", valid)):
        with (out / f"{name}.jsonl").open("w", encoding="utf-8") as fh:
            for it in rows:
                meta = {k: v for k, v in it.meta.items() if k != "episode"}
                fh.write(json.dumps({"messages": it.messages, **meta}, ensure_ascii=False) + "\n")
    card = data_card(train, valid, stats, valid_fams)
    (out / "card.json").write_text(json.dumps(card, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return card


def data_card(train: list[Item], valid: list[Item], stats: collections.Counter, valid_fams: set[str]) -> dict[str, Any]:
    def counts(rows: list[Item], key: str) -> dict[str, int]:
        return dict(collections.Counter(str(it.meta.get(key)) for it in rows).most_common())

    def special(rows: list[Item]) -> dict[str, int]:
        c = collections.Counter()
        for it in rows:
            m = it.meta
            c["recovery_after_error"] += int(bool(m.get("after_error")))
            c["followup_turn"] += int(m.get("turn_kind") == "followup")
            dec = json.loads(it.messages[2]["content"])
            c["finish_with_evidence"] += int(dec["op"] == "finish" and bool(dec.get("evidence")))
            c["finish_with_answer"] += int(dec["op"] == "finish" and dec.get("answer") not in (None, "", []))
            c["documents_read_state"] += int("Documents read" in it.messages[1]["content"])
            c["read_op"] += int(dec["op"] == "read")
        return dict(c)

    fam_train = collections.Counter(it.meta["family"] for it in train)
    return {
        "train_examples": len(train), "valid_examples": len(valid),
        "train_families": len(fam_train), "valid_families": sorted(valid_fams),
        "largest_family_share": round(max(fam_train.values()) / len(train), 3) if train else 0,
        "by_platform": {"train": counts(train, "platform"), "valid": counts(valid, "platform")},
        "by_op": {"train": counts(train, "op"), "valid": counts(valid, "op")},
        "by_source": {"train": counts(train, "source"), "valid": counts(valid, "source")},
        "special": {"train": special(train), "valid": special(valid)},
        "by_family": {"train": dict(fam_train.most_common()), "valid": counts(valid, "family")},
        "pipeline": dict(sorted(stats.items())),
    }


def main(argv: list[str] | None = None) -> int:
    import sys

    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["profiles"]:
        p = argparse.ArgumentParser(description="extract server profiles from compact traces")
        p.add_argument("--out", required=True)
        p.add_argument("roots", nargs="+")
        a = p.parse_args(argv[1:])
        traces = [t for r in a.roots for t in Path(r).rglob("*.planner.jsonl")]
        prof = extract_profiles(traces)
        Path(a.out).write_text(json.dumps(prof, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print({k: (len(v["server_ops"]), len(v["instructions"])) for k, v in prof.items()})
        return 0
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", required=True)
    parser.add_argument("--pool", default="runs/planner-data/freeze/pool.jsonl")
    parser.add_argument("--inventory", default="runs/planner-data/inventory-merged/runs.jsonl")
    parser.add_argument("--families", default="runs/planner-data/families/families.json")
    parser.add_argument("--split", default="configs/planner-splits.json")
    parser.add_argument("--profiles", default="runs/planner-ft/profiles.json")
    parser.add_argument("--recordings", nargs="*", default=[])
    parser.add_argument("--max-family-share", type=float, default=0.10)
    parser.add_argument("--max-episodes-per-task", type=int, default=8)
    parser.add_argument("--valid-frac", type=float, default=0.10)
    parser.add_argument("--no-replay", action="store_true", help="compact traces only")
    parser.add_argument("--seed", type=int, default=17)
    args = parser.parse_args(argv)
    card = build(args)
    print(json.dumps({k: card[k] for k in ("train_examples", "valid_examples", "train_families", "largest_family_share",
                                           "by_platform", "by_op", "by_source")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
