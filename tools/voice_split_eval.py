"""The voice splitter (planner/src/grounder_planner/assistant/split.py: its prompt, few-shot and GBNF) on the step-split
pilot's eval sets, scored with the pilot's own comparison, next to the pilot's E4B zero-shot result.

    planner/.venv/bin/python tools/voice_split_eval.py PILOT_WORKTREE [--url http://127.0.0.1:8091] [--sets A,C,C_haiku]

PILOT_WORKTREE is a checkout of t3/step-split-pilot with its gitignored data (runs/step-split-pilot/data and
results); nothing there is written. The new ``location`` slot is not in the pilot's gold, so it is dropped before the
comparison (every other slot compares as in the pilot); it is scored on its own over the gold file steps whose
request says a user folder that is not where the item goes. Predictions go to runs/voice/split-eval/ (gitignored). Prints counts and rates only.
"""
from __future__ import annotations

import importlib.util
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

FILE_KINDS = ("open_item", "find_file", "rename", "move", "copy", "duplicate")
FOLDER = re.compile(r"\b(?:in|from|on|inside|under)\s+(?:the\s+|my\s+)?(desktop|documents|downloads|pictures|music|movies|videos)\b",
                    re.I)


def pilot_schema(pilot: Path) -> Any:
    spec = importlib.util.spec_from_file_location("pilot_step_schema", pilot / "tools" / "step_split" / "schema.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


TIMINGS: list[dict[str, float]] = []


FORMAT = "json"  # --format kv: the v6 line form (split.messages_kv / GRAMMAR_KV / parse_kv)


def ask(url: str, msgs: list[dict[str, str]]) -> tuple[str, float]:
    body = {"messages": msgs, "temperature": 0.0, "top_k": 1, "seed": 0, "max_tokens": 300, "cache_prompt": True,
            "chat_template_kwargs": {"enable_thinking": False},
            "grammar": split.GRAMMAR_KV if FORMAT == "kv" else split.GRAMMAR}
    req = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=120) as resp:
        out = json.loads(resp.read())
    dt = time.perf_counter() - t0
    t = out.get("timings") or {}
    TIMINGS.append({"wall": dt, "prefill_ms": float(t.get("prompt_ms") or 0), "decode_ms": float(t.get("predicted_ms") or 0),
                    "tokens": float(t.get("predicted_n") or 0), "draft_n": float(t.get("draft_n") or 0),
                    "draft_accepted": float(t.get("draft_n_accepted") or 0)})
    return out["choices"][0]["message"]["content"] or "", dt


def without_location(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"type": s["type"], "args": {k: v for k, v in s["args"].items() if k != "location"}} for s in steps]


def rate(xs: list[bool]) -> float:
    return round(100 * sum(xs) / len(xs), 1) if xs else 0.0


def main(argv: list[str]) -> int:
    pilot = Path(argv[1]).resolve()
    url = argv[argv.index("--url") + 1] if "--url" in argv else "http://127.0.0.1:8091"
    sets = (argv[argv.index("--sets") + 1] if "--sets" in argv else "A,C,C_haiku").split(",")
    global FORMAT
    FORMAT = argv[argv.index("--format") + 1] if "--format" in argv else "json"
    sch = pilot_schema(pilot)
    data, base = pilot / "runs/step-split-pilot/data", pilot / "runs/step-split-pilot/results"
    out_dir = ROOT / (argv[argv.index("--out") + 1] if "--out" in argv else "runs/voice/split-eval")
    out_dir.mkdir(parents=True, exist_ok=True)
    print("| set | n | exact % (pilot E4B zs) | exact % (voice splitter) | confident-wrong % (pilot) | confident-wrong % (voice) "
          "| abstain/invalid % (voice) | location right / said |")
    print("|---|---|---|---|---|---|---|---|")
    for s in sets:
        rows = [json.loads(l) for l in (data / f"eval{s}.jsonl").read_text().splitlines() if l.strip()]
        pilot_rows = [json.loads(l) for l in (base / f"e4b-zs_{s}.jsonl").read_text().splitlines() if l.strip()]
        res, loc_ok, loc_n = [], 0, 0
        for r in rows:
            try:
                raw, dt = ask(url, (split.messages_kv if FORMAT == "kv" else split.messages)(r["request"], r["platform"]))
                obj = split.parse_kv(raw) if FORMAT == "kv" else json.loads(raw)
                ok = split.validate(obj) is None
                pred = obj["steps"] if ok else None
            except (OSError, ValueError, KeyError) as exc:
                raw, dt, ok, pred = f"error: {exc}", float("nan"), False, None
            c = sch.compare(r["gold"], without_location(pred) if pred else None) if ok else {"exact": False}
            abstain = ok and not pred
            res.append({"id": r["id"], "pred": pred, "valid": ok, "abstain": abstain, "exact": bool(c["exact"] and ok),
                        "confident_wrong": bool(ok and not abstain and not c["exact"]), "latency_s": dt})
            m = FOLDER.search(r["request"])
            # where the item is now: a said folder that is not where it goes (a destination or a new folder's place)
            goes = {str(g["args"].get("destination") or g["args"].get("place") or g["args"].get("folder") or "").casefold()
                    for g in r["gold"]}
            if m and m.group(1).casefold() not in goes and any(g["type"] in FILE_KINDS for g in r["gold"]):
                loc_n += 1
                said = m.group(1).casefold()
                loc_ok += int(any(p["type"] in FILE_KINDS and str(p["args"].get("location") or "").casefold() == said
                                  for p in (pred or [])))
        (out_dir / f"voice-e4b_{s}.jsonl").write_text("".join(json.dumps(o) + "\n" for o in res))
        n = len(res)
        print(f"| {s} | {n} | {rate([o['exact'] for o in pilot_rows])} | {rate([o['exact'] for o in res])} | "
              f"{rate([o['confident_wrong'] for o in pilot_rows])} | {rate([o['confident_wrong'] for o in res])} | "
              f"{rate([o['abstain'] or not o['valid'] for o in res])} | {loc_ok} / {loc_n} |", flush=True)
    if TIMINGS:
        med = lambda k: sorted(t[k] for t in TIMINGS)[len(TIMINGS) // 2]
        p90 = lambda k: sorted(t[k] for t in TIMINGS)[min(len(TIMINGS) - 1, int(0.9 * len(TIMINGS)))]
        drafted = sum(t["draft_n"] for t in TIMINGS)
        acc = (sum(t["draft_accepted"] for t in TIMINGS) / drafted) if drafted else 0.0
        print(f"latency (n={len(TIMINGS)}): wall median {med('wall') * 1000:.0f} ms p90 {p90('wall') * 1000:.0f} ms; "
              f"decode median {med('decode_ms'):.0f} ms; prefill median {med('prefill_ms'):.0f} ms; "
              f"tokens median {med('tokens'):.0f}; draft acceptance {100 * acc:.0f}%", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
