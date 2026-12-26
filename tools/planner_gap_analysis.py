"""Planner gap analysis: how Haiku uses tiny-grounder natively, and where small local models fail.

Read-only over existing run directories (gitignored `runs/` trees in other worktrees). Three loaders:

- native Mac/Windows bench runs (`results.jsonl` plus `logs/*.server.jsonl`, the proxy's call log with full
  args and receipts);
- native web runs (`results.jsonl` plus Claude stream-json `*.agent.jsonl`, tool_use paired with tool_result);
- compact planner runs (`results.jsonl` plus `logs/*.planner.jsonl`: model steps, decisions, rejections, calls).

`python -m tools.planner_gap_analysis --manifest M.json --out DIR` writes `summary.json` and `tables.md`.
The manifest lists run directories: [{"dir": ..., "kind": "native"|"web"|"planner", "platform": ..., "label": ...}].
Nothing here writes outside --out, and the output holds counts and short excerpts only.
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

READ_TOOLS = {"snapshot", "find", "read_rows", "screenshot", "ocr", "context"}
OBSERVE_OPS = {"read_text", "snapshot", "find", "screenshot", "ocr"}


def truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return bool(value)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    if not path.exists():
        return rows
    for line in path.read_text(errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def maybe_json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return value
    return value


@dataclass
class Call:
    name: str
    args: dict[str, Any]
    is_error: bool
    result: str

    @property
    def receipt(self) -> Any:
        return maybe_json(self.result)

    def actions(self) -> list[dict[str, Any]]:
        if self.name != "act":
            return []
        if isinstance(self.args.get("actions"), list):
            return [a for a in self.args["actions"] if isinstance(a, dict)]
        if isinstance(self.args.get("action"), dict):
            return [self.args["action"]]
        return []

    def error_code(self) -> str:
        """The first error code in the receipt (top level or a failed batch step); '' when the call worked."""
        if not self.failed():
            return ""
        m = ERROR_CODE_RE.search(self.result or "")
        return (m.group(1) or m.group(2)) if m else "error"

    def failed(self) -> bool:
        """A tool error, a failed/partial act, or an error object in the receipt. Readback notes such as
        value_unavailable are not failures."""
        if self.is_error:
            return True
        rec = self.receipt
        if isinstance(rec, dict):
            if isinstance(rec.get("error"), dict) or rec.get("ok") is False:
                return True
            data = rec.get("data")
            if isinstance(data, dict):
                if data.get("status") in ("failed", "partial", "error") or isinstance(data.get("error"), dict):
                    return True
                steps = data.get("steps")
                if isinstance(steps, list) and any(isinstance(x, dict) and x.get("status") == "failed" for x in steps):
                    return True
            return False
        text = (self.result or "")[:600]
        return bool(ERROR_CODE_RE.search(text)) and text.lstrip().startswith("{") is False


ERROR_CODE_RE = re.compile(r'"error"\s*:\s*\{\s*"code"\s*:\s*"([a-z_]+)"|"code"\s*:\s*"(?:error:)?([a-z_]+)"\s*,\s*"detail"')


@dataclass
class Run:
    label: str
    platform: str
    task_id: str
    success: bool
    valid: bool
    calls: list[Call] = field(default_factory=list)
    answer: str = ""
    checker_message: str = ""
    outcome: str = ""
    planner_rows: list[dict[str, Any]] = field(default_factory=list)
    record: dict[str, Any] = field(default_factory=dict)
    arm: str = ""

    @property
    def family(self) -> str:
        return task_family(self.task_id)


def task_family(task_id: str) -> str:
    """Parameterized task ids end in -<digit>; the family drops it (wpf-count-csv-2 -> wpf-count-csv)."""
    return re.sub(r"-\d+$", "", task_id)


# ---------------------------------------------------------------- loaders

def _log_for(run_dir: Path, record: dict[str, Any], suffix: str) -> Path | None:
    launch = record.get("launch_id") or ""
    if launch:
        p = run_dir / "logs" / f"{launch}.{suffix}"
        if p.exists():
            return p
    rid = record.get("run_id") or ""
    hits = sorted((run_dir / "logs").glob(f"{rid}__*.{suffix}")) if rid else []
    return hits[-1] if hits else None


def load_native(run_dir: Path, platform: str, label: str) -> list[Run]:
    runs = []
    for rec in read_jsonl(run_dir / "results.jsonl"):
        log = _log_for(run_dir, rec, "server.jsonl")
        calls = []
        if log:
            for row in read_jsonl(log):
                if row.get("type") == "call":
                    calls.append(Call(row.get("name", ""), row.get("args") or {}, truthy(row.get("is_error")),
                                      str(row.get("result", ""))))
        runs.append(Run(label, platform, rec.get("task_id", ""), truthy(rec.get("success")), truthy(rec.get("valid", True)),
                        calls, str(rec.get("answer", "")), str(rec.get("checker_message", "")), record=rec))
    return runs


def stream_json_calls(path: Path) -> list[Call]:
    """Pair Claude stream-json tool_use blocks with their tool_result blocks, in order."""
    uses: dict[str, tuple[str, dict[str, Any]]] = {}
    order: list[str] = []
    results: dict[str, tuple[bool, str]] = {}
    for row in read_jsonl(path):
        msg = row.get("message") or {}
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                name = str(block.get("name", "")).split("__")[-1]
                uses[block.get("id", "")] = (name, block.get("input") or {})
                order.append(block.get("id", ""))
            elif block.get("type") == "tool_result":
                body = block.get("content")
                if isinstance(body, list):
                    text = "".join(b.get("text", "") for b in body if isinstance(b, dict) and b.get("type") == "text")
                    if any(isinstance(b, dict) and b.get("type") == "image" for b in body):
                        text = text or "<image>"
                else:
                    text = str(body or "")
                results[block.get("tool_use_id", "")] = (bool(block.get("is_error")), text)
    calls = []
    for uid in order:
        name, args = uses[uid]
        err, text = results.get(uid, (False, ""))
        calls.append(Call(name, args, err, text))
    return calls


def load_web(run_dir: Path, label: str) -> list[Run]:
    runs = []
    for rec in read_jsonl(run_dir / "results.jsonl"):
        log = rec.get("transcript") or rec.get("agent_log") or ""
        path = next((p for p in (run_dir / log, run_dir / "logs" / Path(log).name) if log and p.exists()), None)
        calls = stream_json_calls(path) if path and path.exists() else []
        runs.append(Run(label, "web", rec.get("task_id", ""), truthy(rec.get("success")), True, calls,
                        str(rec.get("final_answer", "")), str(rec.get("outcome", "")), record=rec))
    return runs


def load_planner(run_dir: Path, platform: str, label: str) -> list[Run]:
    runs = []
    for rec in read_jsonl(run_dir / "results.jsonl"):
        log = _log_for(run_dir, rec, "planner.jsonl")
        rows = read_jsonl(log) if log else []
        calls = []
        for row in rows:
            if row.get("type") == "call":
                args = maybe_json(row.get("args"))
                if isinstance(args, str):
                    try:
                        import ast
                        args = ast.literal_eval(args)
                    except (ValueError, SyntaxError):
                        args = {}
                calls.append(Call(str(row.get("name", "")), args if isinstance(args, dict) else {},
                                  not truthy(row.get("ok", True)), str(row.get("receipt", ""))))
        outcome = str(rec.get("planner_outcome", ""))
        runs.append(Run(label, platform, rec.get("task_id", ""), truthy(rec.get("success")), truthy(rec.get("valid", True)),
                        calls, str(rec.get("answer", "")), str(rec.get("checker_message", "")), outcome, rows, rec))
    return runs


def load_results_only(run_dir: Path, platform: str, label: str, arm: str) -> list[Run]:
    """Outcome rows only (no traces): enough for pass rates and call counts."""
    return [Run(label, platform, rec.get("task_id", ""), truthy(rec.get("success")), truthy(rec.get("valid", True)),
                record=rec, arm=arm) for rec in read_jsonl(run_dir / "results.jsonl")]


def load_manifest(manifest: list[dict[str, Any]]) -> list[Run]:
    runs: list[Run] = []
    for entry in manifest:
        d = Path(entry["dir"])
        kind = entry["kind"]
        label = entry.get("label", d.name)
        if kind == "native":
            runs += load_native(d, entry["platform"], label)
        elif kind == "web":
            runs += load_web(d, label)
        elif kind == "planner":
            runs += load_planner(d, entry["platform"], label)
        elif kind == "teacher-compact":
            runs += load_results_only(d, entry["platform"], label, "teacher-compact")
        else:
            raise ValueError(f"unknown kind {kind}")
    return runs


# ---------------------------------------------------------------- native usage (question 1)

def op_token(action: dict[str, Any]) -> str:
    """One act step as a short token: op plus the flags that change its meaning."""
    op = str(action.get("op") or ("wait" if "wait" in action else "?"))
    if op == "key":
        return f"key:{normalize_chord(str(action.get('chord') or action.get('text') or ''))}"
    if op == "type":
        flags = []
        if not action.get("ref"):
            flags.append("noref")
        if action.get("replace") is True:
            flags.append("replace")
        if action.get("replace") is False:
            flags.append("insert")
        if action.get("submit"):
            flags.append("submit")
        return "type" + (f"[{','.join(flags)}]" if flags else "")
    if op in ("menu", "context_menu") and action.get("path"):
        return f"{op}:path"
    return op


def normalize_chord(chord: str) -> str:
    c = chord.upper().replace(" ", "")
    c = c.replace("COMMAND", "CMD").replace("CONTROL", "CTRL").replace("RETURN", "ENTER")
    return c


def usage_stats(runs: list[Run]) -> dict[str, Any]:
    n = len(runs)
    tool_calls = Counter()
    tool_runs = Counter()
    batch_sizes = []
    op_counts = Counter()
    batch_shapes = Counter()
    errors_by_code = Counter()
    recovered = 0
    failed_calls = 0
    for run in runs:
        seen = set()
        for i, call in enumerate(run.calls):
            tool_calls[call.name] += 1
            seen.add(call.name)
            acts = call.actions()
            if acts:
                batch_sizes.append(len(acts))
                for a in acts:
                    op_counts[op_token(a)] += 1
                if len(acts) > 1:
                    batch_shapes[" > ".join(op_token(a) for a in acts)] += 1
            if call.failed():
                failed_calls += 1
                errors_by_code[call.error_code() or "failed"] += 1
        for t in seen:
            tool_runs[t] += 1
    multi = [b for b in batch_sizes if b > 1]
    return {
        "runs": n,
        "calls_per_run": round(sum(len(r.calls) for r in runs) / n, 2) if n else 0,
        "tool_calls": dict(tool_calls.most_common()),
        "tool_calls_per_run": {k: round(v / n, 2) for k, v in tool_calls.most_common()} if n else {},
        "runs_using_tool": dict(tool_runs.most_common()),
        "act_calls": len(batch_sizes),
        "act_steps": sum(batch_sizes),
        "batched_act_calls": len(multi),
        "mean_batch": round(sum(batch_sizes) / len(batch_sizes), 2) if batch_sizes else 0,
        "max_batch": max(batch_sizes) if batch_sizes else 0,
        "op_counts": dict(op_counts.most_common(30)),
        "top_batch_shapes": batch_shapes.most_common(20),
        "failed_calls": failed_calls,
        "errors_by_code": dict(errors_by_code.most_common()),
    }


def hint_call(hint: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """A next_call hint as (tool, args). Done-check receipts give a bare {"actions": [...], "reason": ...}."""
    tool = str(hint.get("tool") or hint.get("name") or "")
    args = hint.get("arguments") or hint.get("args") or {}
    if not tool and isinstance(hint.get("actions"), list):
        tool, args = "act", {"actions": hint["actions"]}
    return tool, args if isinstance(args, dict) else {}


def follows(call: Call, tool: str, args: dict[str, Any]) -> bool:
    """The call does what the hint says: same tool; for act the same op/ref sequence; else equal scalar args."""
    if call.name != tool:
        return False
    if tool == "act":
        want = Call("act", args, False, "").actions()
        got = call.actions()
        key = lambda a: (str(a.get("op", "")).lower(), a.get("ref"), str(a.get("chord", "")).upper())
        return bool(want) and [key(a) for a in got[:len(want)]] == [key(a) for a in want]
    return all(call.args.get(k) == v for k, v in args.items() if not isinstance(v, (dict, list)))


def next_call_usage(runs: list[Run]) -> dict[str, Any]:
    """How often a receipt carried next_call, and whether the next call followed it."""
    offered = followed = same_tool = 0
    by_tool = Counter()
    for run in runs:
        for i, call in enumerate(run.calls[:-1]):
            hint = extract_next_call(call.result)
            if not hint:
                continue
            tool, args = hint_call(hint)
            offered += 1
            by_tool[tool or "?"] += 1
            nxt = run.calls[i + 1]
            if follows(nxt, tool, args):
                followed += 1
            elif nxt.name == tool:
                same_tool += 1
    return {"offered": offered, "followed": followed, "same_tool_other_args": same_tool,
            "offered_by_tool": dict(by_tool.most_common())}


NEXT_CALL_RE = re.compile(r'"next_call"\s*:\s*(\{)')


def extract_next_call(text: str) -> dict[str, Any] | None:
    if not text or "next_call" not in text:
        return None
    m = NEXT_CALL_RE.search(text)
    if not m:
        return None
    start = m.start(1)
    depth = 0
    in_str = False
    esc = False
    for j in range(start, min(len(text), start + 4000)):
        ch = text[j]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    val = json.loads(text[start:j + 1])
                except json.JSONDecodeError:
                    return None
                return val if isinstance(val, dict) else None
    return None


def screenshot_usage(runs: list[Run]) -> dict[str, Any]:
    """Screenshots/OCR: which runs used them and whether an act followed (needed) or only done/reads (a check)."""
    out = {"runs_with_screenshot": 0, "screenshots": 0, "followed_by_act": 0, "only_check": 0,
           "runs_with_ocr": 0, "ocr_calls": 0, "tasks": []}
    for run in runs:
        idx = [i for i, c in enumerate(run.calls) if c.name == "screenshot"]
        ocr = [i for i, c in enumerate(run.calls) if c.name == "ocr" or any(a.get("op") == "ocr" for a in c.actions())]
        if ocr:
            out["runs_with_ocr"] += 1
            out["ocr_calls"] += len(ocr)
        if not idx:
            continue
        out["runs_with_screenshot"] += 1
        out["screenshots"] += len(idx)
        acted = any(c.name in ("act", "open") for c in run.calls[idx[0] + 1:])
        out["followed_by_act" if acted else "only_check"] += 1
        out["tasks"].append({"task": run.task_id, "platform": run.platform, "n": len(idx), "acted_after": acted,
                             "success": run.success})
    return out


def recovery_stats(runs: list[Run]) -> dict[str, Any]:
    """After a failed call: what came next, and did the run still succeed."""
    after = Counter()
    runs_with_error = runs_recovered = 0
    for run in runs:
        had = False
        for i, call in enumerate(run.calls):
            if not call.failed():
                continue
            had = True
            nxt = run.calls[i + 1] if i + 1 < len(run.calls) else None
            if nxt is None:
                after["(end)"] += 1
            elif nxt.name == call.name and nxt.args == call.args:
                after["identical retry"] += 1
            elif nxt.name in READ_TOOLS:
                after[f"re-observe ({nxt.name})"] += 1
            elif nxt.name == "act" and call.name == "act":
                after["different act"] += 1
            else:
                after[nxt.name] += 1
        if had:
            runs_with_error += 1
            runs_recovered += run.success
    return {"runs_with_error": runs_with_error, "succeeded_anyway": runs_recovered, "next_after_error": dict(after.most_common())}


def done_timing(runs: list[Run]) -> dict[str, Any]:
    """Where done falls: calls before it, and what the call right before done was."""
    before = Counter()
    kinds = Counter()
    positions = []
    no_done = 0
    for run in runs:
        idx = [i for i, c in enumerate(run.calls) if c.name == "done"]
        if not idx:
            no_done += 1
            continue
        i = idx[-1]
        positions.append(i)
        prev = run.calls[i - 1] if i else None
        if prev is None:
            before["(first call)"] += 1
        elif prev.name == "act":
            acts = prev.actions()
            before["act ending in read_text" if acts and acts[-1].get("op") in OBSERVE_OPS else "act"] += 1
        else:
            before[prev.name] += 1
        res = run.calls[i].args.get("result") if isinstance(run.calls[i].args, dict) else None
        if isinstance(res, dict) and res:
            kinds[next(iter(res))] += 1
        else:
            kinds["other"] += 1
    return {"runs_with_done": len(positions), "no_done": no_done,
            "median_calls_before_done": sorted(positions)[len(positions) // 2] if positions else 0,
            "call_before_done": dict(before.most_common()), "done_kinds": dict(kinds.most_common())}


def receipt_fields(runs: list[Run]) -> dict[str, int]:
    """Top-level data.* keys of receipts, counted over calls."""
    counts = Counter()
    for run in runs:
        for call in run.calls:
            rec = call.receipt
            if isinstance(rec, dict):
                data = rec.get("data")
                if isinstance(data, dict):
                    for k in data:
                        counts[f"{call.name}.{k}"] += 1
                for k in rec:
                    if k not in ("data",):
                        counts[f"{call.name}.<{k}>"] += 1
            elif isinstance(call.result, str) and "\nresult:" in call.result:
                counts[f"{call.name}.<result line>"] += 1
    return dict(counts.most_common())


# ---------------------------------------------------------------- procedures (question 4)

def step_template(call: Call) -> list[str]:
    """Abstract a native call into parameter-free steps. Refs, texts and names become slots."""
    if call.name == "act":
        return [op_token(a) for a in call.actions()] or ["act"]
    if call.name == "open":
        dest = call.args.get("destination", call.args)
        if isinstance(dest, dict):
            return [f"open:{'/'.join(sorted(dest))}"]
        return ["open:url" if str(dest).startswith("http") else "open:str"]
    if call.name == "done":
        res = call.args.get("result")
        return [f"done:{next(iter(res))}" if isinstance(res, dict) and res else "done"]
    if call.name == "read_rows":
        keys = [k for k in ("sql", "where", "sort", "measures", "scope") if k in call.args]
        return ["read_rows" + (f"[{','.join(keys)}]" if keys else "")]
    return [call.name]


def skeleton(run: Run) -> tuple[str, ...]:
    """The run's successful path as a template: failed calls dropped, observation runs collapsed to one 'observe'."""
    steps: list[str] = []
    for call in run.calls:
        if call.failed():
            continue
        for s in step_template(call):
            if s in ("snapshot", "find", "screenshot", "ocr", "context", "read_text"):
                s = "observe"
            if steps and steps[-1] == s and s in ("observe", "click", "key:DOWN", "key:UP", "scroll"):
                continue
            steps.append(s)
    return tuple(steps)


def procedure_signature(run: Run) -> tuple[str, ...]:
    """Coarser than the skeleton: the ordered set of effectful step kinds, which is what a procedure must emit."""
    sig: list[str] = []
    for s in skeleton(run):
        if s == "observe" or s.startswith("done"):
            continue
        if s.startswith("click"):
            s = "click"
        if not sig or sig[-1] != s:
            sig.append(s)
    res = [s for s in skeleton(run) if s.startswith("done")]
    return tuple(sig) + (res[-1] if res else "done:none",)


def cluster_procedures(runs: list[Run]) -> list[dict[str, Any]]:
    """Group successful runs into procedures: one procedure per (platform, family), merged when their
    signatures match exactly (the same call template with different parameters)."""
    by_family: dict[tuple[str, str], list[Run]] = defaultdict(list)
    for r in runs:
        if r.success:
            by_family[(r.platform, r.family)].append(r)
    groups: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = {}
    for (platform, family), rs in by_family.items():
        sig = Counter(procedure_signature(r) for r in rs).most_common(1)[0][0]
        key = (platform, sig)
        g = groups.setdefault(key, {"platform": platform, "signature": list(sig), "families": [], "runs": 0,
                                    "example": " ".join(skeleton(rs[0]))})
        g["families"].append(family)
        g["runs"] += len(rs)
    return sorted(groups.values(), key=lambda g: (-g["runs"], g["platform"], g["signature"]))


def coverage_at(procs: list[dict[str, Any]], ks: Iterable[int], total: int) -> dict[int, dict[str, Any]]:
    families = sum(len(p["families"]) for p in procs)
    out = {}
    for k in ks:
        covered = sum(p["runs"] for p in procs[:k])
        fams = sum(len(p["families"]) for p in procs[:k])
        out[k] = {"runs": covered, "of": total, "share": round(covered / total, 3) if total else 0,
                  "families": fams, "of_families": families}
    return out


SUBPROCEDURES = {
    "copy/paste across apps (CMD|CTRL+C ... +V)": re.compile(r"key:(CMD|CTRL)\+C\b.*key:(CMD|CTRL)\+V\b"),
    "save (CMD|CTRL+S)": re.compile(r"key:(CMD|CTRL)\+S\b"),
    "file panel path (CMD+SHIFT+G then type submit)": re.compile(r"key:CMD\+SHIFT\+G type\[[^]]*submit"),
    "menu by path": re.compile(r"menu:path"),
    "context menu then pick": re.compile(r"context_menu(:path)?( \S+)*? (click|select_option)"),
    "inline rename (type replace+submit on a ref)": re.compile(r"type\[replace,submit\]"),
    "select all then act (CMD|CTRL+A)": re.compile(r"key:(CMD|CTRL)\+A\b"),
    "find/replace dialog (CTRL+H)": re.compile(r"key:CTRL\+H"),
    "replace_text then save": re.compile(r"replace_text.*key:CTRL\+S"),
    "rows read then answer": re.compile(r"read_rows\S* done:"),
}


def subprocedure_counts(runs: list[Run]) -> dict[str, dict[str, int]]:
    """Successful runs (and families) whose skeleton contains each shared sub-procedure."""
    out = {}
    for name, rx in SUBPROCEDURES.items():
        hits = [r for r in runs if r.success and rx.search(" ".join(skeleton(r)))]
        out[name] = {"runs": len(hits), "families": len({(r.platform, r.family) for r in hits}),
                     "platforms": dict(Counter(r.platform for r in hits))}
    return out


# ---------------------------------------------------------------- compact runs (questions 2 and 3)

def planner_steps(run: Run) -> list[dict[str, Any]]:
    return [r for r in run.planner_rows if r.get("type") in ("model_step", "decision", "rejected", "call", "guard", "nudge")]


def decisions(run: Run) -> list[dict[str, Any]]:
    out = []
    for r in run.planner_rows:
        if r.get("type") == "model_step":
            d = maybe_json(r.get("content"))
            if isinstance(d, dict):
                out.append(d)
    return out


def planner_signals(run: Run) -> dict[str, Any]:
    """Counts the failure classifier keys on."""
    ds = decisions(run)
    rejected = Counter(str(r.get("code", "")) for r in run.planner_rows if r.get("type") == "rejected")
    acts = [c for c in run.calls if c.name == "act"]
    sigs = [json.dumps(c.args, sort_keys=True) for c in acts]
    top_repeat = Counter(sigs).most_common(1)[0][1] if sigs else 0
    failed = [c for c in run.calls if c.failed()]
    first_fail = next((i for i, c in enumerate(run.calls) if c.failed()), None)
    replace_types = sum(1 for c in acts for a in c.actions() if a.get("op") == "type" and a.get("replace") is True)
    ops = Counter(d.get("op") for d in ds)
    actions = Counter(str(d.get("action")) for d in ds if d.get("op") == "act")
    return {"decisions": len(ds), "ops": dict(ops), "actions": dict(actions), "rejected": dict(rejected),
            "acts": len(acts), "top_repeat": top_repeat, "failed_calls": len(failed), "first_fail": first_fail,
            "replace_types": replace_types, "calls": len(run.calls),
            "screens": sum(1 for c in run.calls if c.name in ("screenshot", "ocr"))}


CAUSES = {
    "a": "missing app procedure knowledge",
    "b": "planner translation or interface trap",
    "c": "compounding or looping after an early error",
    "d": "perception: needed info not in the text state",
    "e": "server instructions ignored",
    "f": "other",
}


def classify(run: Run, labels: dict[str, dict[str, str]]) -> dict[str, str]:
    """Primary cause for a failed compact run. A hand label (keyed label/task) wins; otherwise the rule order is
    b (known translation traps) > c (loops after an error) > a (procedure) > f."""
    key = f"{run.label}/{run.task_id}"
    if key in labels:
        return {"cause": labels[key]["cause"], "why": labels[key].get("why", ""), "fix": labels[key].get("fix", ""),
                "source": "label"}
    s = planner_signals(run)
    if s["replace_types"] and any(a in s["actions"] for a in ("append",)):
        return {"cause": "b", "why": "append sent as replace=true", "source": "rule"}
    if s["first_fail"] is not None and s["top_repeat"] >= 4:
        return {"cause": "c", "why": f"same act repeated {s['top_repeat']}x after a failed call", "source": "rule"}
    if s["top_repeat"] >= 6:
        return {"cause": "c", "why": f"same act repeated {s['top_repeat']}x", "source": "rule"}
    return {"cause": "a", "why": "no rule matched; default procedure gap", "source": "rule"}


def excerpt(run: Run, limit: int = 6, width: int = 140) -> list[str]:
    """Short decision excerpt: model decisions with their outcome, no receipts."""
    lines = []
    for r in run.planner_rows:
        t = r.get("type")
        if t == "model_step":
            d = maybe_json(r.get("content"))
            if isinstance(d, dict):
                bits = [str(d.get("op"))]
                for k in ("target", "action", "text"):
                    if d.get(k) not in (None, ""):
                        bits.append(f"{k}={json.dumps(d.get(k))[:40]}")
                lines.append("decide " + " ".join(bits))
        elif t == "rejected":
            lines.append(f"  rejected {r.get('code')}: {str(r.get('message', ''))[:80]}")
        elif t == "call" and not truthy(r.get("ok", True)):
            lines.append(f"  {r.get('name')} -> {r.get('error_code') or 'error'}")
    return [l[:width] for l in lines[:limit]]


# ---------------------------------------------------------------- the compact interface (question 3)

# What one compact decision can become (decisions.translate and _act_payload). Anything else Haiku sends natively is
# hidden or distorted by the compact arm.
COMPACT_ACT_OPS = {"click", "type", "select_option", "set_checked", "expand", "adjust", "key", "menu", "scroll", "back",
                   "select", "context_menu", "rename", "new_folder", "copy_files", "move_files", "read_text"}


def hidden_capabilities(runs: list[Run]) -> dict[str, dict[str, int]]:
    """Native calls whose shape the compact arm cannot express, counted as calls and as runs that used them."""
    checks = {
        "batched act (2+ steps)": lambda c: c.name == "act" and len(c.actions()) > 1,
        "batch ends in a read (snapshot/find/screenshot/ocr/read_text)": lambda c: c.name == "act" and len(c.actions()) > 1
            and str(c.actions()[-1].get("op") or "") in OBSERVE_OPS,
        "screenshot tool": lambda c: c.name == "screenshot",
        "ocr (tool or act step)": lambda c: c.name == "ocr" or any(a.get("op") == "ocr" for a in c.actions()),
        "click_at / drag (coordinates)": lambda c: any(a.get("op") in ("click_at", "drag") for a in c.actions()),
        "focus step": lambda c: any(a.get("op") == "focus" for a in c.actions()),
        "replace_text step": lambda c: any(a.get("op") == "replace_text" for a in c.actions()),
        "wait step": lambda c: any(a.get("op") == "wait" or ("wait" in a and not a.get("op")) for a in c.actions()),
        "type with replace=false/omitted on a ref (insert at caret)": lambda c: any(
            a.get("op") == "type" and a.get("ref") and a.get("replace") is not True for a in c.actions()),
        "context_menu with path": lambda c: any(a.get("op") == "context_menu" and a.get("path") for a in c.actions()),
        "key with amount (repeat)": lambda c: any(a.get("op") == "key" and a.get("amount") for a in c.actions()),
        "fill (web form, many fields)": lambda c: any(a.get("op") == "fill" for a in c.actions()),
        "read_rows where/measures/sql/group_by": lambda c: c.name == "read_rows" and any(
            k in c.args for k in ("where", "measures", "sql", "group_by")),
        "snapshot with budget/root/text": lambda c: c.name == "snapshot" and any(k in c.args for k in ("budget", "root", "text")),
        "find with k/subgoal": lambda c: c.name == "find" and any(k in c.args for k in ("k", "subgoal")),
        "open {document: path}": lambda c: c.name == "open" and isinstance(c.args.get("destination"), dict)
            and "document" in c.args["destination"],
        "context tool": lambda c: c.name == "context",
        "done tagged not_found/blocked (compact finish sends only answered/completed)": lambda c: c.name == "done"
            and isinstance(c.args.get("result"), dict) and bool(set(c.args["result"]) & {"not_found", "blocked"}),
    }
    out: dict[str, dict[str, int]] = {}
    for name, fn in checks.items():
        calls = sum(1 for r in runs for c in r.calls if fn(c))
        used = sum(1 for r in runs if any(fn(c) for c in r.calls))
        ok = sum(1 for r in runs if r.success and any(fn(c) for c in r.calls))
        out[name] = {"calls": calls, "runs": used, "successful_runs": ok}
    return out


RECEIPT_MARKERS = {
    "next_call": '"next_call"',
    "no_progress warning": '"no_progress"',
    "omitted / continuation (truncated listing)": '"continuation"',
    "hint": '"hint"',
    "focus / focus_readback": '"focus_readback"',
    "post_state": '"post_state"',
    "ends_with_newline": '"ends_with_newline"',
    "document_edited": '"document_edited"',
    "state_changes": '"state_changes"',
    "readback": '"readback"',
    "recovery": '"recovery"',
    "windows list": '"windows"',
}


def receipt_presence(runs: list[Run]) -> dict[str, int]:
    """Calls whose raw receipt carried each field (what the planner received from the server)."""
    return {name: sum(1 for r in runs for c in r.calls if marker in (c.result or "")) for name, marker in RECEIPT_MARKERS.items()}


def compact_hint_use(runs: list[Run]) -> dict[str, int]:
    """next_call in planner runs: receipts with one, states that showed 'Server suggests', and decisions that took it."""
    offered = shown = taken = 0
    for run in runs:
        offered += sum(1 for c in run.calls if extract_next_call(c.result))
        rows = run.planner_rows
        for i, row in enumerate(rows):
            if row.get("type") != "model_step":
                continue
            m = re.search(r"Server suggests: act target=(e\d+) action=(\w+)", str(row.get("state", "")))
            if not m and "Server suggests:" in str(row.get("state", "")):
                shown += 1
                continue
            if not m:
                continue
            shown += 1
            d = maybe_json(row.get("content"))
            if isinstance(d, dict) and d.get("target") == m.group(1) and d.get("action") == m.group(2):
                taken += 1
    return {"receipts_with_next_call": offered, "states_showing_it": shown, "decisions_following_it": taken}


def compact_effect_loss(runs: list[Run]) -> dict[str, int]:
    """Effect lines that say only 'page content changed' while the receipt held state_changes labels."""
    vague = with_labels = 0
    for run in runs:
        for c in run.calls:
            if c.name != "act":
                continue
            rec = c.receipt
            data = rec.get("data") if isinstance(rec, dict) else None
            if not isinstance(data, dict):
                continue
            ch = data.get("changed")
            if isinstance(ch, list) and ch and all("page content changed" in str(x) for x in ch):
                vague += 1
                sc = data.get("state_changes")
                if isinstance(sc, list) and any(isinstance(x, dict) and x.get("label") for x in sc):
                    with_labels += 1
    return {"acts_with_only_page_content_changed": vague, "of_which_receipt_had_labelled_state_changes": with_labels}


# ---------------------------------------------------------------- native context length (question 5)

def native_context(runs: list[Run], tool_schema_chars: int, prompt_chars: int = 1500) -> dict[str, Any]:
    """Characters a model sees when it is trained on native calls with the full history (tool schemas, prompt,
    every call's args and receipt), and with only the last three receipts kept. Tokens are estimated at 4 chars."""
    full, window, steps, per_receipt = [], [], [], []
    for run in runs:
        if not run.calls:
            continue
        total = tool_schema_chars + prompt_chars
        peak_window = 0
        sizes = []
        for c in run.calls:
            sizes.append(len(json.dumps(c.args)) + len(c.result or ""))
            per_receipt.append(len(c.result or ""))
            total += sizes[-1]
            peak_window = max(peak_window, min(total, tool_schema_chars + prompt_chars + sum(sizes[-3:])
                                                  + 120 * max(0, len(sizes) - 3)))
        full.append(total)
        window.append(peak_window)
        steps.append(len(run.calls))

    def pct(xs: list[int], q: float) -> int:
        xs = sorted(xs)
        return xs[min(len(xs) - 1, int(q * (len(xs) - 1)))] if xs else 0
    return {
        "runs": len(full),
        "full_history_tokens": {"median": pct(full, .5) // 4, "p90": pct(full, .9) // 4, "max": max(full, default=0) // 4},
        "last3_receipts_tokens": {"median": pct(window, .5) // 4, "p90": pct(window, .9) // 4, "max": max(window, default=0) // 4},
        "receipt_tokens": {"median": pct(per_receipt, .5) // 4, "p90": pct(per_receipt, .9) // 4, "max": max(per_receipt, default=0) // 4},
        "calls": {"median": pct(steps, .5), "p90": pct(steps, .9), "max": max(steps, default=0)},
    }


# ---------------------------------------------------------------- same model, two arms (question 3)

def record_calls(run: Run) -> int:
    value = run.record.get("tool_calls")
    try:
        return int(value)
    except (TypeError, ValueError):
        return len(run.calls)


def teacher_arm_comparison(native: list[Run], teacher: list[Run]) -> dict[str, Any]:
    """Haiku native vs Haiku driving the compact planner, on the task families both ran, per platform."""
    out: dict[str, Any] = {}
    for platform in sorted({r.platform for r in teacher}):
        t = [r for r in teacher if r.platform == platform and r.valid]
        n = [r for r in native if r.platform == platform and r.valid]
        common = sorted({r.family for r in t} & {r.family for r in n})
        tc = [r for r in t if r.family in common]
        nc = [r for r in n if r.family in common]

        def arm(rs: list[Run]) -> dict[str, Any]:
            return {"runs": len(rs), "passed": sum(r.success for r in rs),
                    "calls_per_run": round(sum(record_calls(r) for r in rs) / len(rs), 1) if rs else 0}

        worse = []
        for fam in common:
            a = [r for r in tc if r.family == fam]
            b = [r for r in nc if r.family == fam]
            ra, rb = sum(r.success for r in a) / len(a), sum(r.success for r in b) / len(b)
            if ra < rb:
                worse.append({"family": fam, "compact": f"{sum(r.success for r in a)}/{len(a)}",
                              "native": f"{sum(r.success for r in b)}/{len(b)}"})
        out[platform] = {"families": len(common), "compact": arm(tc), "native": arm(nc), "worse": worse}
    return out


def cause_vs_teacher(planner: dict[str, Any], teacher: list[Run]) -> dict[str, dict[str, int]]:
    """Each failed local run's cause, split by how Haiku did on the same family through the same compact arm."""
    by_family: dict[tuple[str, str], list[bool]] = defaultdict(list)
    for r in teacher:
        if r.valid:
            by_family[(r.platform, r.family)].append(r.success)
    out: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for v in planner.values():
        for f in v["failed"]:
            res = by_family.get((v["platform"], task_family(f["task"])))
            state = "no compact-Haiku run" if res is None else (
                "compact-Haiku passed" if any(res) else "compact-Haiku failed every run")
            out[f["cause"]][state] += 1
    return {k: dict(v) for k, v in sorted(out.items())}


# ---------------------------------------------------------------- report

SCHEMA_CHARS = {"macos": 5638, "windows": 6925, "web": 6000}  # tool list as the bench proxy serves it; web estimated


def build_summary(runs: list[Run], labels: dict[str, dict[str, str]]) -> dict[str, Any]:
    teacher = [r for r in runs if r.arm == "teacher-compact"]
    native = [r for r in runs if not r.planner_rows and r.valid and not r.arm]
    planner = [r for r in runs if r.planner_rows and r.valid]
    out: dict[str, Any] = {"native": {}, "planner": {}, "procedures": {}, "fixes": {},
                           "teacher_arms": teacher_arm_comparison(native, teacher)}
    for label in sorted({r.label for r in native}):
        rs = [r for r in native if r.label == label]
        out["native"][label] = {
            "platform": rs[0].platform, "runs": len(rs), "passed": sum(r.success for r in rs),
            "usage": usage_stats(rs), "next_call": next_call_usage(rs), "screenshots": screenshot_usage(rs),
            "recovery": recovery_stats(rs), "done": done_timing(rs), "hidden": hidden_capabilities(rs),
            "context": native_context(rs, SCHEMA_CHARS.get(rs[0].platform, 6000)),
        }
    for label in sorted({r.label for r in planner}):
        rs = [r for r in planner if r.label == label]
        failed = [r for r in rs if not r.success]
        classes = []
        for r in failed:
            c = classify(r, labels)
            classes.append({"task": r.task_id, **c, "outcome": r.outcome, "checker": r.checker_message[:100],
                            "excerpt": excerpt(r)})
        out["planner"][label] = {"platform": rs[0].platform, "runs": len(rs), "passed": sum(r.success for r in rs),
                                 "causes": dict(Counter(c["cause"] for c in classes)),
                                 "fixes": dict(Counter(c.get("fix", "") for c in classes)), "failed": classes,
                                 "receipts": receipt_presence(rs), "hints": compact_hint_use(rs),
                                 "effects": compact_effect_loss(rs)}
    fixes: Counter = Counter()
    for v in out["planner"].values():
        fixes.update(v["fixes"])
    out["fixes"] = dict(fixes.most_common())
    out["cause_vs_teacher"] = cause_vs_teacher(out["planner"], teacher)
    ok = [r for r in native if r.success]
    procs = cluster_procedures(ok)
    out["procedures"] = {"successful_runs": len(ok), "families": len({(r.platform, r.family) for r in ok}),
                         "procedures": len(procs), "coverage": coverage_at(procs, (10, 15, 25), len(ok)),
                         "by_platform": {}, "subprocedures": subprocedure_counts(ok), "list": procs}
    for platform in sorted({r.platform for r in ok}):
        sub = [r for r in ok if r.platform == platform]
        pp = cluster_procedures(sub)
        out["procedures"]["by_platform"][platform] = {
            "successful_runs": len(sub), "families": len({r.family for r in sub}), "procedures": len(pp),
            "coverage": coverage_at(pp, (10, 15, 25), len(sub))}
    return out


def md_table(head: list[str], rows: list[list[Any]]) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
    out += ["| " + " | ".join(str(x) for x in r) + " |" for r in rows]
    return "\n".join(out)


def render_tables(summary: dict[str, Any]) -> str:
    """The report's tables, regenerated from summary.json."""
    parts = ["# Planner gap analysis: generated tables", ""]
    nat = summary["native"]
    tools = ["snapshot", "find", "read_rows", "act", "screenshot", "ocr", "open", "done"]
    parts += ["## Haiku native: calls per run", "", md_table(
        ["run set", "runs", "passed", "calls/run", *tools],
        [[k, v["runs"], v["passed"], v["usage"]["calls_per_run"], *[v["usage"]["tool_calls_per_run"].get(t, 0) for t in tools]]
         for k, v in nat.items()]), ""]
    parts += ["## Haiku native: act batching", "", md_table(
        ["run set", "act calls", "steps", "batched calls", "mean steps", "max"],
        [[k, v["usage"]["act_calls"], v["usage"]["act_steps"], v["usage"]["batched_act_calls"], v["usage"]["mean_batch"],
          v["usage"]["max_batch"]] for k, v in nat.items()]), ""]
    parts += ["## Haiku native: next_call, screenshots, errors, done", "", md_table(
        ["run set", "next_call offered", "followed", "runs w/ screenshot", "shots", "acted after", "check only",
         "runs w/ error", "still passed", "done kinds"],
        [[k, v["next_call"]["offered"], v["next_call"]["followed"], v["screenshots"]["runs_with_screenshot"],
          v["screenshots"]["screenshots"], v["screenshots"]["followed_by_act"], v["screenshots"]["only_check"],
          v["recovery"]["runs_with_error"], v["recovery"]["succeeded_anyway"],
          ", ".join(f"{a} {b}" for a, b in v["done"]["done_kinds"].items())] for k, v in nat.items()]), ""]
    ta = summary.get("teacher_arms") or {}
    if ta:
        parts += ["## Same model (Haiku), two arms: native tools vs compact planner", "", md_table(
            ["platform", "shared families", "compact passed/runs", "compact calls/run", "native passed/runs",
             "native calls/run", "families worse under compact"],
            [[p, v["families"], f'{v["compact"]["passed"]}/{v["compact"]["runs"]}', v["compact"]["calls_per_run"],
              f'{v["native"]["passed"]}/{v["native"]["runs"]}', v["native"]["calls_per_run"], len(v["worse"])]
             for p, v in ta.items()]), ""]
    pl = summary["planner"]
    causes = list(CAUSES)
    parts += ["## Local compact runs: primary cause of each failure", "", md_table(
        ["model", "runs", "passed", *causes],
        [[k, v["runs"], v["passed"], *[v["causes"].get(c, 0) for c in causes]] for k, v in pl.items()]), ""]
    cvt = summary.get("cause_vs_teacher") or {}
    states = ["compact-Haiku passed", "compact-Haiku failed every run", "no compact-Haiku run"]
    if cvt:
        parts += ["## Failed local runs by cause and by Haiku's result on the same family through the compact arm", "",
                  md_table(["cause", *states], [[c, *[cvt[c].get(s, 0) for s in states]] for c in cvt]), ""]
    parts += ["## Fix each failed run points at", "", md_table(["fix", "failed runs"], [[k, v] for k, v in summary["fixes"].items()]), ""]
    pr = summary["procedures"]
    parts += ["## Procedure coverage", "", md_table(
        ["scope", "successful runs", "families", "procedures", "top 10", "top 15", "top 25"],
        [["all", pr["successful_runs"], pr["families"], pr["procedures"],
          *[f'{pr["coverage"][k]["runs"]} runs / {pr["coverage"][k]["families"]} fam' for k in ("10", "15", "25")]]]
        + [[p, v["successful_runs"], v["families"], v["procedures"],
            *[f'{v["coverage"][k]["runs"]} runs / {v["coverage"][k]["families"]} fam' for k in ("10", "15", "25")]]
           for p, v in pr["by_platform"].items()]), ""]
    parts += ["## Procedure templates (largest first)", "", md_table(
        ["#", "platform", "runs", "families", "template"],
        [[i + 1, g["platform"], g["runs"], len(g["families"]), " > ".join(g["signature"])] for i, g in enumerate(pr["list"][:25])]), ""]
    parts += ["## Native context length (tokens at 4 chars)", "", md_table(
        ["run set", "calls median/p90/max", "full history median/p90/max", "last 3 receipts median/p90/max"],
        [[k, "/".join(str(v["context"]["calls"][q]) for q in ("median", "p90", "max")),
          "/".join(str(v["context"]["full_history_tokens"][q]) for q in ("median", "p90", "max")),
          "/".join(str(v["context"]["last3_receipts_tokens"][q]) for q in ("median", "p90", "max"))] for k, v in nat.items()]), ""]
    return "\n".join(parts) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--labels", default=str(Path(__file__).with_name("planner_gap_labels.json")))
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    manifest = json.loads(Path(args.manifest).read_text())
    labels = json.loads(Path(args.labels).read_text()) if Path(args.labels).exists() else {}
    runs = load_manifest(manifest)
    summary = build_summary(runs, labels)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=1, default=str))
    (out / "tables.md").write_text(render_tables(json.loads(json.dumps(summary, default=str))))
    print(json.dumps({k: {l: {"runs": v["runs"], "passed": v["passed"]} for l, v in summary[k].items()}
                      for k in ("native", "planner")}, indent=1))
    print(json.dumps({p: {"compact": v["compact"], "native": v["native"]} for p, v in summary["teacher_arms"].items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
