"""Replay the voice agent's model calls (split, re-plan, pick, read) offline against a llama-server, to compare a
candidate planner model or server setup with the current E4B one on the same inputs.

    python tools/voice_model_replay.py extract OUT.jsonl TRACE_DIR [TRACE_DIR ...]
    python tools/voice_model_replay.py run CASES.jsonl OUT.jsonl [--url http://127.0.0.1:8092]
    python tools/voice_model_replay.py compare REF.jsonl CAND.jsonl

``extract`` reads the ``voice_model`` events of dev traces (never benchmark traces: it refuses a path with
``final-`` in it) and keeps one case per distinct input: a split is rebuilt from its request with today's
split.messages, a re-plan from its recorded turn behind today's recovery prefix, a pick or a read from its recorded
user text with the schema the session builds for it. Cases whose recorded user text was cut at 3000 characters are
replayed as recorded (both sides see the same input). ``run`` sends each case as the session does (greedy, grammar
or JSON schema, thinking off) and records the output and timings. ``compare`` scores a candidate run against a
reference run: parsed-output agreement per kind, validity of the split and re-plan outputs, and for splits the
agreement of the executor steps (split.to_steps) as well. Prints counts and rates only.
"""
from __future__ import annotations

import collections
import json
import re
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "planner" / "src"))
from grounder_planner.assistant import split  # noqa: E402

READ_SYSTEM = "You read answers off the screen; you never guess."
PICK_SYSTEM = "You match a step of a request to one on-screen control."
SPLIT_USER = re.compile(r"^Platform: (macos|windows)\nRequest: (.*)$", re.S)


def _schema(kind: str, user: str) -> dict[str, Any]:
    if kind == "read":
        return {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"],
                "additionalProperties": False}
    block = user.split("Controls on screen:\n", 1)[1].split("\nWhich control", 1)[0]
    labels = [ln[2:] for ln in block.splitlines() if ln.startswith("- ")]
    return {"type": "object", "properties": {"pick": {"type": "string", "enum": labels + ["none"]}},
            "required": ["pick"], "additionalProperties": False}


def extract(out: Path, dirs: list[str]) -> int:
    seen: set[tuple[str, str]] = set()
    cases: list[dict[str, Any]] = []
    for d in dirs:
        if "final-" in d:
            raise SystemExit(f"refusing a benchmark trace directory: {d}")
        for f in sorted(Path(d).rglob("*.jsonl")):
            if "final-" in str(f):
                continue
            for line in f.open(errors="replace"):
                if '"voice_model"' not in line:
                    continue
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if o.get("type") != "voice_model" or not o.get("user"):
                    continue
                sysname, user = o["system"], o["user"]
                if sysname == "split (grammar)":
                    kind = "replan" if "\nDone:\n" in user else "split"
                    if kind == "split" and not SPLIT_USER.match(user):
                        continue
                elif sysname.startswith(READ_SYSTEM[:30]):
                    kind = "read"
                elif sysname.startswith(PICK_SYSTEM[:30]):
                    kind = "pick"
                else:
                    continue
                if (kind, user) in seen:
                    continue
                seen.add((kind, user))
                cases.append({"id": f"{kind}-{len(cases):04d}", "kind": kind, "user": user,
                              "truncated": len(user) >= 3000, "recorded": o.get("content", ""),
                              "recorded_prompt_tokens": o.get("prompt_tokens", 0)})
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cases))
    print(dict(collections.Counter(c["kind"] for c in cases)), "cases,",
          sum(c["truncated"] for c in cases), "truncated")
    return 0


def build(case: dict[str, Any]) -> tuple[list[dict[str, str]], dict[str, Any], int]:
    """(messages, extra request fields, slot) as the session sends them."""
    kind, user = case["kind"], case["user"]
    if kind == "split":
        m = SPLIT_USER.match(user)
        assert m
        return split.messages(m.group(2), m.group(1)), {"grammar": split.GRAMMAR}, 0
    if kind == "replan":
        platform = "windows" if user.startswith("Platform: windows") else "macos"
        prefix = split.recovery_messages(platform, "", [], {}, "", "", [])[:-1]
        return prefix + [{"role": "user", "content": user}], {"grammar": split.GRAMMAR}, 1
    system = READ_SYSTEM if kind == "read" else PICK_SYSTEM
    fmt = {"type": "json_schema", "json_schema": {"name": "decision", "strict": True, "schema": _schema(kind, user)}}
    return ([{"role": "system", "content": system}, {"role": "user", "content": user}],
            {"response_format": fmt, "thinking_budget_tokens": 0}, 2)


def ask(url: str, msgs: list[dict[str, str]], extra: dict[str, Any], slot: int) -> dict[str, Any]:
    # the session's LlamaCppProvider payload (voice-v6 sampling: greedy, top_k 0, top_p 1)
    body = {"messages": msgs, "temperature": 0.0, "top_p": 1.0, "top_k": 0, "seed": 0, "max_tokens": 1024,
            "cache_prompt": True, "stream": False, "chat_template_kwargs": {"enable_thinking": False}, "id_slot": slot,
            **extra}
    req = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=300) as resp:
        out = json.loads(resp.read())
    t = out.get("timings") or {}
    return {"content": out["choices"][0]["message"]["content"] or "", "wall_ms": 1000 * (time.perf_counter() - t0),
            "prefill_ms": t.get("prompt_ms", 0), "decode_ms": t.get("predicted_ms", 0),
            "prompt_n": t.get("prompt_n", 0), "cache_n": t.get("cache_n", 0), "predicted_n": t.get("predicted_n", 0)}


def run(cases_path: Path, out: Path, url: str, slots: int) -> int:
    cases = [json.loads(line) for line in cases_path.read_text().splitlines() if line.strip()]
    res = []
    for c in cases:
        msgs, extra, slot = build(c)
        try:
            r = ask(url, msgs, extra, slot if slots >= 3 else (0 if slots == 1 else min(slot, slots - 1)))
        except (OSError, ValueError, KeyError) as exc:
            r = {"content": "", "error": str(exc)}
        res.append({"id": c["id"], "kind": c["kind"], **r})
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in res))
    walls = collections.defaultdict(list)
    for r in res:
        if "wall_ms" in r:
            walls[r["kind"]].append(r)
    for k, rs in walls.items():
        med = lambda f: sorted(x[f] for x in rs)[len(rs) // 2]
        print(f"{k:7s} n={len(rs):4d} wall med {med('wall_ms'):.0f} ms, prefill med {med('prefill_ms'):.0f} ms, "
              f"decode med {med('decode_ms'):.0f} ms, errors {sum('error' in r for r in res if r['kind'] == k)}")
    return 0


def parsed(kind: str, content: str) -> Any:
    try:
        obj = json.loads(content)
    except ValueError:
        return None
    if kind in ("split", "replan") and split.validate(obj) is not None:
        return None
    return obj


def steps_of(case: dict[str, Any], obj: Any) -> Any:
    m = SPLIT_USER.match(case["user"])
    try:
        return [s.record() for s in split.to_steps(obj["steps"], m.group(2), m.group(1))] if m else None
    except Exception as exc:  # noqa: BLE001 - a refusal is an outcome too
        return f"refused: {type(exc).__name__}"


def compare(ref_path: Path, cand_path: Path, cases_path: Path | None = None) -> int:
    ref = {r["id"]: r for r in map(json.loads, ref_path.read_text().splitlines())}
    cand = {r["id"]: r for r in map(json.loads, cand_path.read_text().splitlines())}
    cases = {}
    if cases_path:
        cases = {c["id"]: c for c in map(json.loads, cases_path.read_text().splitlines())}
    stats: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    diffs = []
    for i, r in ref.items():
        c = cand.get(i)
        if c is None:
            continue
        k = r["kind"]
        a, b = parsed(k, r["content"]), parsed(k, c["content"])
        st = stats[k]
        st["n"] += 1
        st["ref_valid"] += a is not None
        st["cand_valid"] += b is not None
        same = a == b
        if not same and k == "split" and a is not None and b is not None and i in cases:
            same = steps_of(cases[i], a) == steps_of(cases[i], b)
            st["same_steps_only"] += same
        st["agree"] += same
        if k == "read" and i in cases:
            # the finish rule only keeps an answer it finds on screen: count usable (non-empty, on-screen) answers
            screen = cases[i]["user"].split("Screen text:\n", 1)[-1].casefold()
            for side, obj in (("ref_usable", a), ("cand_usable", b)):
                ans = str((obj or {}).get("answer") or "").strip().casefold()
                st[side] += bool(ans) and ans in screen
        if not same:
            diffs.append((i, r["content"][:160], c["content"][:160]))
    print("| kind | n | agree with reference | reference valid | candidate valid | on-screen answers (ref / cand) |")
    print("|---|---|---|---|---|---|")
    tot = collections.Counter()
    for k in ("split", "replan", "pick", "read"):
        st = stats.get(k)
        if not st:
            continue
        tot.update(st)
        print(f"| {k} | {st['n']} | {st['agree']} ({100 * st['agree'] / st['n']:.1f}%) | {st['ref_valid']} | {st['cand_valid']} | "
              f"{str(st['ref_usable']) + ' / ' + str(st['cand_usable']) if k == 'read' else ''} |")
    if tot["n"]:
        print(f"| all | {tot['n']} | {tot['agree']} ({100 * tot['agree'] / tot['n']:.1f}%) | {tot['ref_valid']} | {tot['cand_valid']} | |")
    if "--diffs" in sys.argv:
        for d in diffs:
            print(*d, sep="\n  ")
    return 0


def main(argv: list[str]) -> int:
    cmd = argv[1]
    if cmd == "extract":
        return extract(Path(argv[2]), argv[3:])
    if cmd == "run":
        url = argv[argv.index("--url") + 1] if "--url" in argv else "http://127.0.0.1:8092"
        slots = int(argv[argv.index("--slots") + 1]) if "--slots" in argv else 3
        return run(Path(argv[2]), Path(argv[3]), url, slots)
    if cmd == "compare":
        cases = Path(argv[argv.index("--cases") + 1]) if "--cases" in argv else None
        return compare(Path(argv[2]), Path(argv[3]), cases)
    raise SystemExit(__doc__)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
