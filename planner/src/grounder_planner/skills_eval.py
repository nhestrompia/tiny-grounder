"""Offline skill-decision eval: can a local model pick the skill planner's next decision the way Haiku did?

Three steps, all offline (recorded traces in, a llama-server on this host, no VM, no API):

``build``  Read recorded skills-mode planner traces (``*.planner.jsonl``) of a gold model's runs and keep, from
           tasks whose checker passed, every decision whose skill ran and verified (an act that read back verified,
           a read that returned ok), the accepted final finish and a terminal skill (ask_user, report_blocked,
           report_not_found) that ended a passing run. Each item is the exact (system, user) prompt the planner
           sent at that step, the skill list (for the json_schema) and the gold decision.
``run``    Send every item to a llama-server with the same json_schema grammar the planner uses
           (``decision_schema(flat=False)``) and greedy decoding; resumable (one jsonl row per item).
``score``  Skill exact match, argument match (normalised; targets match when they resolve to the same element in
           the prompt's state), full decision (skill and args), finish kind (completed/answered/blocked/ask), per
           platform and per skill, dev and validation separately; latency percentiles and tokens/s.

Gold steps also drop: a decision the planner refused (invalid, repeat, finish refused), an act that ran but did not
verify, and a verified act that the same run later redid on the same target with other arguments (it turned out
wrong), and a terminal skill whose reason says the run gave up (call budget used up, task not finished) even
though the checker passed. Splits come from ``configs/planner-splits.json``; tasks whose data rights are ``research_only`` are skipped.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
import re
import statistics
import sys
import time
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator

from .skills.registry import FINISH, decision_schema, load, response_format

TERMINAL_KIND = {"ask_user": "ask", "report_blocked": "blocked", "report_not_found": "blocked"}
# Keys naming an on-screen element, window, app or collection: they match when they resolve to the same element.
TARGET_KEYS = {"target", "item", "app", "window", "collection", "destination", "target_app", "target_window",
               "source", "command", "labels", "linked"}
# Free prose the planner passes through to the user (not compared word for word).
PROSE_KEYS = {("ask_user", "question"), ("report_blocked", "reason"), ("report_not_found", "reason")}
# An omitted optional argument means its default; a model that spells the default out made the same decision.
DEFAULTS = {("read_rows", "mode"): "contains", ("shortcut", "times"): 1, ("type_into", "replace"): True,
            ("type_into", "submit"): False, ("find_and_select", "search"): False, ("replace_text", "every"): False,
            ("append_text", "new_line"): True, ("copy_text", "new_item"): True, ("toggle", "checked"): True}
STATE_LINE = re.compile(r'^\s*-\s+(?P<role>[\w ]+?)\s+"(?P<label>(?:[^"\\]|\\.)*)"')
GAVE_UP = re.compile(r"\bcall budget\b|\b(?:not|un)\s*finished\b|ran out", re.I)
QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')


# ---------------------------------------------------------------- trace reading


def _val(raw: Any) -> Any:
    """Trace payloads are stringified python reprs (``Trace.write(default=str)``): parse them back when they are."""
    if not isinstance(raw, str):
        return raw
    s = raw.strip()
    if s in ("True", "False", "None"):
        return {"True": True, "False": False, "None": None}[s]
    if s[:1] in "[{(":
        try:
            return ast.literal_eval(s)
        except (ValueError, SyntaxError):
            return raw
    return raw


def sessions(path: Path) -> Iterator[list[dict[str, Any]]]:
    """Events of each planner session in a trace file (a conversation trace holds one per utterance)."""
    cur: list[dict[str, Any]] | None = None
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("type") == "session_start":
                if cur:
                    yield cur
                cur = [ev]
            elif cur is not None:
                cur.append(ev)
                if ev.get("type") == "session_end":
                    yield cur
                    cur = None
    if cur:
        yield cur


def parse_content(text: str) -> tuple[str, dict[str, Any]] | None:
    from .skills_session import parse_decision
    parsed = parse_decision(text)
    if isinstance(parsed, str):
        return None
    name, args = parsed
    skill = load().get(name)
    if skill is not None:
        args = skill.clean(args)
    return name, {k: v for k, v in args.items() if v is not None}


def primary_key(name: str) -> str:
    skill = load().get(name)
    if skill is None:
        return ""
    keys = [k for k in skill.properties if k in TARGET_KEYS]
    return keys[0] if keys else ""


@dataclass
class Step:
    turn: int
    system: str
    user: str
    skills: list[str]
    content: str
    name: str
    args: dict[str, Any]
    outcome: str  # verified | read_ok | finish | terminal | unverified | failed | refused | invalid | other
    wall_ms: float = 0.0


def session_steps(events: list[dict[str, Any]]) -> list[Step]:
    start = events[0]
    system = str(start.get("system_prompt") or "")
    skills = _val(start.get("skills")) or []
    steps: list[Step] = []
    i = 0
    while i < len(events):
        ev = events[i]
        if ev.get("type") != "model_step":
            i += 1
            continue
        j = i + 1
        follow: list[dict[str, Any]] = []
        while j < len(events) and events[j].get("type") != "model_step":
            follow.append(events[j])
            j += 1
        parsed = parse_content(str(ev.get("content") or ""))
        name, args = parsed if parsed else ("", {})
        types = [f.get("type") for f in follow]
        outcome = "other"
        if parsed is None or "invalid_decision" in types:
            outcome = "invalid"
        elif "repeat" in types or "finish_refused" in types:
            outcome = "refused"
        elif name == FINISH:
            outcome = "finish" if "done" in types else "other"
        else:
            sk = next((f for f in follow if f.get("type") == "skill"), None)
            reg = load().get(name)
            if sk is not None:
                ok, verified = _val(sk.get("ok")), _val(sk.get("verified"))
                kind = reg.kind if reg is not None else ""
                if kind == "terminal":
                    outcome = "terminal" if "done" in types else "other"
                elif not ok:
                    outcome = "failed"
                elif kind == "read":
                    outcome = "read_ok"
                elif verified is True:
                    outcome = "verified"
                else:
                    outcome = "unverified"
        steps.append(Step(turn=int(_val(ev.get("turn")) or 0), system=system, user=str(ev.get("state") or ""),
                          skills=list(skills), content=str(ev.get("content") or ""), name=name, args=args,
                          outcome=outcome, wall_ms=float(_val(ev.get("wall_ms")) or 0.0)))
        i = j
    return steps


def gold_steps(steps: list[Step]) -> list[Step]:
    """The steps of one passing session that count as gold (see the module doc)."""
    keep: list[Step] = []
    for idx, st in enumerate(steps):
        if st.outcome not in ("verified", "read_ok", "finish", "terminal"):
            continue
        if st.outcome == "terminal" and GAVE_UP.search(str(st.args.get("reason") or "")):
            continue  # the checker passed on state the run left, but the gold model gave up: not a gold decision
        if st.outcome == "verified":
            key = primary_key(st.name)
            if key and key in st.args:
                redone = any(o.name == st.name and o.outcome not in ("invalid", "refused")
                             and _norm(o.args.get(key)) == _norm(st.args.get(key)) and o.args != st.args
                             for o in steps[idx + 1:])
                if redone:
                    continue
        keep.append(st)
    return keep


# ---------------------------------------------------------------- splits and rights


class Splits:
    def __init__(self, path: Path) -> None:
        data = json.loads(path.read_text())
        self.by_hash: dict[tuple[str, str], tuple[str, str]] = {}
        for fid, fam in data["families"].items():
            for h in fam.get("task_hashes", []):
                self.by_hash[(fam["platform"], h)] = (fam["split"], fid)

    def lookup(self, platform: str, task_id: str) -> tuple[str, str]:
        h = hashlib.sha256(f"{platform}:{task_id}".encode()).hexdigest()[:16]
        for p in ([platform] if platform != "web" else ["web", "wa"]):
            if (p, h) in self.by_hash:
                return self.by_hash[(p, h)]
        return ("unknown", "")


def _rights_rules() -> tuple[Any, dict[str, str]] | None:
    """``rights_of`` and ``PUBLIC_DATASET_RIGHTS`` from the repo's ``tools/planner_data_freeze.py``.

    The module lives outside the planner package, so resolve it from the source tree first (never from the cwd);
    when it cannot be imported, return None and let ``task_rights`` fail closed."""
    repo = Path(__file__).resolve().parents[3]
    if (repo / "tools" / "planner_data_freeze.py").is_file() and str(repo) not in sys.path:
        sys.path.insert(0, str(repo))
    try:
        from tools.planner_data_freeze import PUBLIC_DATASET_RIGHTS, rights_of  # type: ignore
    except ImportError:
        return None
    return rights_of, PUBLIC_DATASET_RIGHTS


def task_rights(platform: str, family_id: str) -> str:
    """Data rights of a task family (``<platform>:<scope>:<stem>``, ``wa:<sites>:<template>`` or a public family
    ``pub:<source>:<scope>``), using the data-freeze rules. Missing rules return ``unclear``, never ``ours``."""
    rules = _rights_rules()
    if rules is None:
        return "unclear"
    rights_of, public_dataset_rights = rules
    plat = {"wa": "web", "win": "windows"}.get(platform, platform)
    parts = family_id.split(":")
    if parts[0] in ("pub", "public"):
        source = parts[1] if len(parts) > 1 else ""
        scope = ":".join(parts[2:])
        rights = public_dataset_rights.get(source, "unclear")
        if rights == "train_ok" and plat == "web" and rights_of(plat, scope) == "eval_only":
            return "eval_only"
        return rights
    if len(parts) < 3:
        return "unclear"
    if parts[0] == "wa":
        scope = f"webarena:{parts[1]}"
    else:
        scope = ":".join(parts[1:-1])  # a scope may hold colons (webarena:shopping_admin)
    return rights_of(plat, scope)


# ---------------------------------------------------------------- build


@dataclass
class Item:
    id: str
    platform: str  # mac | win | web
    split: str  # dev | validation | confirmation | held_out | unknown
    task_id: str
    run: str
    turn: int
    system_id: str
    user: str
    skills: list[str]
    gold_skill: str
    gold_args: dict[str, Any]
    gold_kind: str  # act | read | completed | answered | blocked | ask
    gold_content: str
    gold_wall_ms: float = 0.0


def finish_kind(name: str, args: dict[str, Any]) -> str:
    if name == FINISH:
        return str(args.get("status") or "")
    if name in TERMINAL_KIND:
        return TERMINAL_KIND[name]
    reg = load().get(name)
    return reg.kind if reg is not None else ""


def task_results(run_dir: Path) -> dict[str, bool]:
    """task_id -> success for every results.jsonl under a run folder (valid runs only, when the field exists)."""
    out: dict[str, bool] = {}
    for res in run_dir.rglob("results.jsonl"):
        for line in res.read_text().splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            ok = bool(r.get("success")) and r.get("valid", True) is not False
            out[str(r["task_id"])] = out.get(str(r["task_id"]), False) or ok
    return out


def trace_task(path: Path, known: Iterable[str]) -> str:
    name = path.name
    for tid in sorted(known, key=len, reverse=True):
        if f"__{tid}__" in name:
            return tid
    return ""


def build(run_specs: list[tuple[str, str, Path]], splits: Splits) -> tuple[list[Item], dict[str, str], dict[str, Any]]:
    """run_specs: (run label, platform, folder). Returns items, system prompts by id and build stats."""
    items: list[Item] = []
    systems: dict[str, str] = {}
    seen: set[str] = set()
    stats: dict[str, Any] = defaultdict(int)
    for label, platform, folder in run_specs:
        results = task_results(folder)
        for trace in sorted(folder.rglob("*.planner.jsonl")):
            tid = trace_task(trace, results)
            if not tid:
                stats["trace_without_result"] += 1
                continue
            if not results.get(tid):
                stats["failed_task_traces"] += 1
                continue
            split_platform = {"mac": "mac", "win": "windows", "web": "web"}[platform]
            split, fid = splits.lookup(split_platform, tid)
            rights = task_rights(split_platform, fid) if fid else "unclear"
            if rights == "research_only":
                stats["research_only_skipped"] += 1
                continue
            for events in sessions(trace):
                steps = session_steps(events)
                for st in gold_steps(steps):
                    sid = hashlib.sha256(st.system.encode()).hexdigest()[:12]
                    systems[sid] = st.system
                    key = hashlib.sha256(json.dumps([sid, st.user, st.name, st.args], sort_keys=True,
                                                    default=str).encode()).hexdigest()[:16]
                    if key in seen:
                        stats["duplicates"] += 1
                        continue
                    seen.add(key)
                    items.append(Item(id=key, platform=platform, split=split, task_id=tid, run=label, turn=st.turn,
                                      system_id=sid, user=st.user, skills=st.skills, gold_skill=st.name,
                                      gold_args=st.args, gold_kind=finish_kind(st.name, st.args),
                                      gold_content=st.content, gold_wall_ms=st.wall_ms))
                stats["dropped_steps"] += len(steps) - len(gold_steps(steps))
            stats["passing_traces"] += 1
    return items, systems, dict(stats)


# ---------------------------------------------------------------- scoring


def _norm(v: Any) -> Any:
    if isinstance(v, str):
        return " ".join(v.split()).casefold()
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    return v


def _label(v: str) -> str:
    """A target the model wrote as ``role "label"`` or with a trailing colon is that label."""
    s = " ".join(str(v).split())
    m = QUOTED.search(s)
    if m and s.endswith('"'):
        s = m.group(1)
    return s.strip().strip('"').rstrip(":").strip().casefold()


def state_elements(user: str) -> list[str]:
    """The labels of the elements and windows the prompt's state lists, in order (duplicates kept)."""
    out: list[str] = []
    for line in user.splitlines():
        m = STATE_LINE.match(line)
        if m:
            out.append(_label(m.group("label")))
        elif line.startswith("Front window:"):
            out += [_label(x) for x in QUOTED.findall(line)]
        elif line.startswith("Lists:") or line.startswith("Windows:") or line.startswith("Open windows:"):
            out += [_label(x) for x in QUOTED.findall(line)]
    return out


def resolve(value: str, elements: list[str]) -> str | None:
    """The state element a target names: exact label, else the one label it is a unique part of (or contains)."""
    lab = _label(value)
    if not lab:
        return None
    if lab in elements:
        return lab
    cands = {e for e in elements if e and (lab in e or e in lab) and min(len(e), len(lab)) >= 3}
    return next(iter(cands)) if len(cands) == 1 else None


def target_match(gold: Any, pred: Any, elements: list[str]) -> bool:
    if isinstance(gold, list) or isinstance(pred, list):
        if not (isinstance(gold, list) and isinstance(pred, list)) or len(gold) != len(pred):
            return False
        return all(target_match(g, p, elements) for g, p in zip(gold, pred))
    if gold is None or pred is None:
        return gold is None and pred is None
    if not isinstance(gold, str) or not isinstance(pred, str):
        return gold == pred
    if _label(gold) == _label(pred):
        return True
    rg, rp = resolve(gold, elements), resolve(pred, elements)
    return rg is not None and rg == rp


def answer_match(gold: Any, pred: Any) -> bool:
    """The same answer after normalisation, or the planner's ``answer_core`` would cut the gold value out of a
    sentence around it ("The port is 8561." -> "8561")."""
    from .skills_session import answer_core
    g, p = _norm(str(gold if gold is not None else "")), _norm(str(pred if pred is not None else ""))
    if not g or not p:
        return g == p
    return g == p or bool(answer_core(str(pred), lambda c: _norm(c) == g))


def finish_status(gold: dict[str, Any], pred: dict[str, Any]) -> Any:
    """The status the planner would act on: a completion carrying the read value of a question becomes an answer
    (``SkillsSession._finish``, completed_as_answer)."""
    if (pred.get("status") == "completed" and gold.get("status") == "answered"
            and answer_match(gold.get("answer"), pred.get("answer"))):
        return "answered"
    return pred.get("status")


def with_defaults(name: str, args: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in args.items() if v is not None and v != "" and v != []}
    for (skill, key), default in DEFAULTS.items():
        if skill == name and out.get(key) is None:
            out[key] = default
    return out


def args_match(name: str, gold: dict[str, Any], pred: dict[str, Any], user: str) -> tuple[bool, list[str]]:
    """Whether the predicted arguments make the same decision; the keys that differ."""
    g, p = with_defaults(name, gold), with_defaults(name, pred)
    if name == FINISH:
        bad = []
        p = {**p, "status": finish_status(g, p)}
        if g.get("status") != p.get("status"):
            bad.append("status")
        elif g.get("status") == "answered" and not answer_match(g.get("answer"), p.get("answer")):
            bad.append("answer")
        return not bad, bad
    elements = state_elements(user)
    bad = []
    for key in sorted(set(g) | set(p)):
        if (name, key) in PROSE_KEYS:
            continue
        gv, pv = g.get(key), p.get(key)
        if key in TARGET_KEYS or (name == "menu_path" and key == "path"):
            ok = target_match(gv, pv, elements)
        else:
            ok = _norm(gv) == _norm(pv)
        if not ok:
            bad.append(key)
    return not bad, bad


def score_one(item: dict[str, Any], content: str) -> dict[str, Any]:
    parsed = parse_content(content)
    if parsed is None:
        return {"parsed": False, "skill_ok": False, "args_ok": False, "full_ok": False, "full_lenient_ok": False,
                "kind_ok": False,
                "pred_skill": "", "pred_args": {}, "bad_keys": ["unparsed"]}
    name, args = parsed
    skill_ok = name == item["gold_skill"]
    a_ok, bad = args_match(name, item["gold_args"], args, item["user"]) if skill_ok else (False, ["skill"])
    gk = item["gold_kind"]
    pk = finish_kind(name, {**args, "status": finish_status(item["gold_args"], args)} if name == FINISH else args)
    read = (load().get(item["gold_skill"]) is not None and load().get(item["gold_skill"]).kind == "read")
    return {"parsed": True, "skill_ok": skill_ok, "args_ok": a_ok, "full_ok": skill_ok and a_ok,
            "full_lenient_ok": skill_ok and (a_ok or read),
            "kind_ok": pk == gk, "pred_skill": name, "pred_args": args, "pred_kind": pk, "bad_keys": bad}


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    vs = sorted(values)
    k = (len(vs) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return vs[lo] + (vs[hi] - vs[lo]) * (k - lo)


def summarise(items: list[dict[str, Any]], preds: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Per split: per-platform rates, their macro-average, per-skill full accuracy, finish-kind accuracy."""
    out: dict[str, Any] = {}
    by_split: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for it in items:
        if it["id"] in preds:
            by_split[it["split"]].append(it)
    for split, its in sorted(by_split.items()):
        plat: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
        per_skill: dict[str, list[int]] = defaultdict(list)
        for it in its:
            s = preds[it["id"]]["score"]
            row = plat[it["platform"]]
            for k in ("skill_ok", "args_ok", "full_ok", "full_lenient_ok"):
                row[k].append(int(s[k]))
            if it["gold_kind"] in ("completed", "answered", "blocked", "ask"):
                row["kind_ok"].append(int(s["kind_ok"]))
            per_skill[it["gold_skill"]].append(int(s["full_ok"]))
        rates = {p: {k: (round(sum(v) / len(v), 4) if v else None) for k, v in row.items()} | {"n": len(row["full_ok"]),
                 "n_finish": len(row["kind_ok"])} for p, row in sorted(plat.items())}
        macro = {k: round(statistics.mean([r[k] for r in rates.values() if r.get(k) is not None]), 4)
                 for k in ("skill_ok", "args_ok", "full_ok", "full_lenient_ok", "kind_ok")
                 if any(r.get(k) is not None for r in rates.values())}
        # every gold step of one passing run right: a rough upper bound on the task passing live
        runs: dict[tuple[str, str, str], list[int]] = defaultdict(list)
        for it in its:
            runs[(it["platform"], it["run"], it["task_id"])].append(int(preds[it["id"]]["score"]["full_ok"]))
        for (p, _, _), v in runs.items():
            rates[p].setdefault("_traj", []).append(int(all(v)))
        for p in rates:
            t = rates[p].pop("_traj", [])
            rates[p]["trajectory_ok"] = round(sum(t) / len(t), 4) if t else None
            rates[p]["n_trajectories"] = len(t)
        out[split] = {"n": len(its), "platforms": rates, "macro": macro,
                      "per_skill": {k: {"n": len(v), "full_ok": round(sum(v) / len(v), 4)}
                                    for k, v in sorted(per_skill.items())}}
    lat = [p["wall_ms"] for p in preds.values() if p.get("wall_ms")]
    tps = [p["generated_tokens"] / (p["decode_ms"] / 1000) for p in preds.values()
           if p.get("decode_ms") and p.get("generated_tokens")]
    pps = [p["prefill_tokens"] / (p["prefill_ms"] / 1000) for p in preds.values()
           if p.get("prefill_ms") and p.get("prefill_tokens")]
    out["latency"] = {"n": len(lat), "median_ms": round(pct(lat, 0.5), 1), "p90_ms": round(pct(lat, 0.9), 1),
                      "decode_tok_s_median": round(pct(tps, 0.5), 1), "prefill_tok_s_median": round(pct(pps, 0.5), 1),
                      "generated_tokens_median": pct([p.get("generated_tokens", 0) for p in preds.values()], 0.5),
                      "errors": sum(1 for p in preds.values() if p.get("error"))}
    return out


# ---------------------------------------------------------------- run


def run_items(items: list[dict[str, Any]], systems: dict[str, str], out: Path, base_url: str, *, thinking: bool,
              thinking_budget: int | None, max_tokens: int, limit_s: float, extra: dict[str, Any] | None = None, client: Any = None) -> int:
    """Query the server for every item not already in ``out``; stops after ``limit_s`` seconds (resumable)."""
    import httpx

    done: set[str] = set()
    if out.exists():
        for line in out.read_text().splitlines():
            if line.strip():
                done.add(json.loads(line)["id"])
    started = time.monotonic()
    client = client or httpx.Client(timeout=600)
    n = 0
    with out.open("a", encoding="utf-8") as fh:
        for it in items:
            if it["id"] in done:
                continue
            if time.monotonic() - started > limit_s:
                break
            reg = load()
            skills = [reg.get(s) for s in it["skills"] if reg.get(s) is not None]
            schema = decision_schema(skills, flat=False)
            body: dict[str, Any] = {
                "messages": [{"role": "system", "content": systems[it["system_id"]]},
                             {"role": "user", "content": it["user"]}],
                "temperature": 0.0, "top_p": 1.0, "top_k": 0, "seed": 0, "max_tokens": max_tokens,
                "cache_prompt": True, "stream": False, "chat_template_kwargs": {"enable_thinking": thinking},
                "response_format": response_format(schema),
            }
            if not thinking:
                body["thinking_budget_tokens"] = 0
            elif thinking_budget is not None:
                body["thinking_budget_tokens"] = thinking_budget
            body.update(extra or {})
            t0 = time.perf_counter()
            row: dict[str, Any] = {"id": it["id"]}
            try:
                r = client.post(f"{base_url.rstrip('/')}/v1/chat/completions", json=body)
                row["wall_ms"] = round((time.perf_counter() - t0) * 1000, 1)
                if r.status_code != 200:
                    row["error"] = f"HTTP {r.status_code}: {r.text[:300]}"
                    row["content"] = ""
                else:
                    data = r.json()
                    msg = data["choices"][0]["message"]
                    tm = data.get("timings") or {}
                    row.update(content=msg.get("content") or "", reasoning=(msg.get("reasoning_content") or "")[:4000],
                               finish_reason=data["choices"][0].get("finish_reason"),
                               prefill_tokens=int(tm.get("prompt_n") or 0), cached_tokens=int(tm.get("cache_n") or 0),
                               prefill_ms=float(tm.get("prompt_ms") or 0.0),
                               generated_tokens=int(tm.get("predicted_n") or 0),
                               decode_ms=float(tm.get("predicted_ms") or 0.0))
            except httpx.HTTPError as exc:
                row.update(error=f"{type(exc).__name__}: {exc}", content="",
                           wall_ms=round((time.perf_counter() - t0) * 1000, 1))
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
            n += 1
    return n


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def scored(items: list[dict[str, Any]], pred_path: Path) -> dict[str, dict[str, Any]]:
    by_id = {it["id"]: it for it in items}
    preds: dict[str, dict[str, Any]] = {}
    for row in load_jsonl(pred_path):
        it = by_id.get(row["id"])
        if it is None:
            continue
        row["score"] = score_one(it, row.get("content") or "")
        preds[row["id"]] = row
    return preds


# ---------------------------------------------------------------- cli


def _f(v: Any) -> str:
    return "-" if v is None else f"{100 * v:.1f}"


def report(items: list[dict[str, Any]], specs: list[str]) -> str:
    """Model x split: full / lenient / skill / args / finish-kind (macro over platforms), then per platform."""
    head = ["| model | split | n | full | full (lenient reads) | skill | args | finish kind | trajectories all-right |",
            "|---|---|---|---|---|---|---|---|---|"]
    plat = ["| model | split | platform | n | full | skill | args | finish kind (n) | trajectories all-right (n) |",
            "|---|---|---|---|---|---|---|---|---|"]
    lat = ["| model | decisions | median ms | p90 ms | decode tok/s | prefill tok/s | generated tokens (median) | "
           "peak RSS MB | errors |", "|---|---|---|---|---|---|---|---|---|"]
    skills: dict[str, dict[str, Any]] = {}
    for spec in specs:
        name, _, paths = spec.partition("=")
        pred_path, _, mem_path = paths.partition(",")
        summ = summarise(items, scored(items, Path(pred_path)))
        for split in ("dev", "validation"):
            if split not in summ:
                continue
            sp = summ[split]
            m = sp["macro"]
            trajs = [r["trajectory_ok"] for r in sp["platforms"].values() if r.get("trajectory_ok") is not None]
            head.append(f"| {name} | {split} | {sp['n']} | {_f(m.get('full_ok'))} | {_f(m.get('full_lenient_ok'))} | "
                        f"{_f(m.get('skill_ok'))} | {_f(m.get('args_ok'))} | {_f(m.get('kind_ok'))} | "
                        f"{_f(statistics.mean(trajs)) if trajs else '-'} |")
            for p, r in sp["platforms"].items():
                plat.append(f"| {name} | {split} | {p} | {r['n']} | {_f(r.get('full_ok'))} | {_f(r.get('skill_ok'))} | "
                            f"{_f(r.get('args_ok'))} | {_f(r.get('kind_ok'))} ({r['n_finish']}) | "
                            f"{_f(r.get('trajectory_ok'))} ({r['n_trajectories']}) |")
            if split == "dev":
                skills[name] = sp["per_skill"]
        la = summ["latency"]
        rss = "-"
        if mem_path and Path(mem_path).exists():
            mem = json.loads(Path(mem_path).read_text())
            rss = str(mem.get("max_rss_mb") or mem.get("peak_rss_mb_sampled") or "-")
        lat.append(f"| {name} | {la['n']} | {la['median_ms']:.0f} | {la['p90_ms']:.0f} | {la['decode_tok_s_median']} | "
                   f"{la['prefill_tok_s_median']} | {la['generated_tokens_median']:.0f} | {rss} | {la['errors']} |")
    names = list(skills)
    all_sk = sorted({k for v in skills.values() for k in v})
    sk = ["| skill (dev) | n | " + " | ".join(names) + " |", "|---|---|" + "---|" * len(names)]
    for k in all_sk:
        n = next((v[k]["n"] for v in skills.values() if k in v), 0)
        sk.append(f"| {k} | {n} | " + " | ".join(_f(skills[m].get(k, {}).get("full_ok")) for m in names) + " |")
    return "\n".join(["### Accuracy (macro over platforms, %)", *head, "", "### Per platform (%)", *plat, "",
                      "### Latency and memory", *lat, "", "### Full-decision accuracy per gold skill (dev, %)", *sk])


def error_class(item: dict[str, Any], score: dict[str, Any]) -> str:
    """premature_finish | missed_finish | wrong_skill | wrong_target | wrong_text | wrong_finish | ok."""
    if score["full_ok"]:
        return "ok"
    if not score["parsed"]:
        return "unparsed"
    terminal = {FINISH, *TERMINAL_KIND}
    gold, pred = item["gold_skill"], score["pred_skill"]
    if pred in terminal and gold not in terminal:
        return "premature_finish"
    if gold in terminal and pred not in terminal:
        return "missed_finish"
    if not score["skill_ok"]:
        return "wrong_skill"
    if gold == FINISH or gold in TERMINAL_KIND:
        return "wrong_finish"
    if any(k in TARGET_KEYS or (gold == "menu_path" and k == "path") for k in score["bad_keys"]):
        return "wrong_target"
    return "wrong_text"


def taxonomy(items: list[dict[str, Any]], preds: dict[str, dict[str, Any]], split: str = "dev",
             examples: int = 5) -> str:
    by_id = {it["id"]: it for it in items}
    counts: dict[str, int] = defaultdict(int)
    picked: dict[str, list[str]] = defaultdict(list)
    rows = [(by_id[i], p) for i, p in preds.items() if by_id[i]["split"] == split]
    for it, p in rows:
        c = error_class(it, p["score"])
        counts[c] += 1
        if c != "ok" and len(picked[c]) < examples:
            goal = it["user"].split("\n", 1)[0][:140]
            picked[c].append(f"- [{it['platform']}] {goal}\n  - gold: `{it['gold_skill']} {json.dumps(it['gold_args'])[:160]}`"
                             f"\n  - model: `{p['score']['pred_skill']} {json.dumps(p['score']['pred_args'])[:160]}`")
    total = len(rows) or 1
    out = [f"| class ({split}) | n | share |", "|---|---|---|"]
    out += [f"| {k} | {v} | {100 * v / total:.1f}% |" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])]
    for k, ex in picked.items():
        out += ["", f"**{k}**", *ex]
    return "\n".join(out)


def parse_run_spec(spec: str) -> tuple[str, str, Path]:
    """``label:platform:folder``."""
    label, platform, folder = spec.split(":", 2)
    if platform not in ("mac", "win", "web"):
        raise argparse.ArgumentTypeError(f"platform must be mac, win or web: {spec}")
    return label, platform, Path(folder)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m grounder_planner.skills_eval", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build the decision eval set from recorded traces")
    b.add_argument("--run", action="append", type=parse_run_spec, required=True, help="label:mac|win|web:folder")
    b.add_argument("--splits", type=Path, default=Path(__file__).resolve().parents[3] / "configs/planner-splits.json")
    b.add_argument("--out", type=Path, required=True, help="folder for items.jsonl, systems.json, build.json")
    r = sub.add_parser("run", help="query a llama-server for every item (resumable)")
    r.add_argument("--set", type=Path, required=True, help="folder written by build")
    r.add_argument("--out", type=Path, required=True, help="predictions jsonl (appended)")
    r.add_argument("--base-url", default="http://127.0.0.1:8095")
    r.add_argument("--thinking", action="store_true")
    r.add_argument("--thinking-budget", type=int, default=None)
    r.add_argument("--max-tokens", type=int, default=1024)
    r.add_argument("--limit-seconds", type=float, default=5400)
    r.add_argument("--splits", default="dev,validation", help="comma list of splits to run")
    s = sub.add_parser("score", help="score predictions")
    s.add_argument("--set", type=Path, required=True)
    s.add_argument("--pred", type=Path, required=True)
    s.add_argument("--out", type=Path, default=None, help="write the summary json here")
    rp = sub.add_parser("report", help="markdown tables over several models' predictions")
    rp.add_argument("--set", type=Path, required=True)
    rp.add_argument("--model", action="append", required=True,
                    help="name=predictions.jsonl[,memory.json] (memory from grounder-planner serve --memory-out)")
    er = sub.add_parser("errors", help="error taxonomy with examples")
    er.add_argument("--set", type=Path, required=True)
    er.add_argument("--pred", type=Path, required=True)
    er.add_argument("--split", default="dev")
    er.add_argument("--examples", type=int, default=5)
    args = ap.parse_args(argv)

    if args.cmd == "build":
        items, systems, stats = build(args.run, Splits(args.splits))
        args.out.mkdir(parents=True, exist_ok=True)
        with (args.out / "items.jsonl").open("w", encoding="utf-8") as fh:
            for it in items:
                fh.write(json.dumps(asdict(it), ensure_ascii=False) + "\n")
        (args.out / "systems.json").write_text(json.dumps(systems, ensure_ascii=False, indent=1))
        counts: dict[str, int] = defaultdict(int)
        for it in items:
            counts[f"{it.split}/{it.platform}"] += 1
        stats["items"] = dict(sorted(counts.items()))
        (args.out / "build.json").write_text(json.dumps(stats, indent=1))
        print(json.dumps(stats, indent=1))
        return 0
    items = load_jsonl(args.set / "items.jsonl")
    if args.cmd == "run":
        systems = json.loads((args.set / "systems.json").read_text())
        wanted = set(args.splits.split(","))
        todo = [it for it in items if it["split"] in wanted]
        n = run_items(todo, systems, args.out, args.base_url, thinking=args.thinking,
                      thinking_budget=args.thinking_budget, max_tokens=args.max_tokens, limit_s=args.limit_seconds)
        have = len(load_jsonl(args.out)) if args.out.exists() else 0
        print(f"ran {n} item(s); {have}/{len(todo)} done", flush=True)
        return 0 if have >= len(todo) else 3
    if args.cmd == "errors":
        print(taxonomy(items, scored(items, args.pred), args.split, args.examples))
        return 0
    if args.cmd == "report":
        print(report(items, args.model))
        return 0
    preds = scored(items, args.pred)
    summary = summarise(items, preds)
    text = json.dumps(summary, indent=1)
    if args.out:
        args.out.write_text(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
