"""Evaluate a step splitter on the pilot's eval sets (A held-out families, B voice-v0 dev, C wild).

    planner/.venv/bin/python -m tools.step_split.evaluate rules
    planner/.venv/bin/python -m tools.step_split.evaluate server --name e4b-zs --url http://127.0.0.1:8097 --prompt zeroshot
    planner/.venv/bin/python -m tools.step_split.evaluate server --name e4b-ft --url http://127.0.0.1:8097 --prompt ft
    planner/.venv/bin/python -m tools.step_split.evaluate sft      # write the chat-format SFT files for train_mlx.py
    planner/.venv/bin/python -m tools.step_split.evaluate table    # the summary table from all result files

A server model answers under a GBNF grammar equivalent to the step schema (schema.gbnf; llama-server's json_schema
path misroutes Gemma 4 output with this build), temperature 0,
one request at a time so latency is per request. Predictions go to runs/step-split-pilot/results/ (gitignored).
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "planner" / "src"))
from tools.step_split.build_data import DATA, OUT, gold_of  # noqa: E402
from tools.step_split.prompts import CONVENTIONS, FEW_SHOT, FT_SYSTEM  # noqa: E402
from tools.step_split.schema import compare, dumps, gbnf, output_schema, validate  # noqa: E402

GRAMMAR = gbnf()

RES = OUT / "results"
SETS = ("A", "B", "C", "C_haiku")  # C: Sonnet-written, Opus-labelled wild set; C_haiku: the first, Haiku-written one


def rows(name: str) -> list[dict[str, Any]]:
    return [json.loads(l) for l in (DATA / f"eval{name}.jsonl").read_text().splitlines() if l.strip()]


def user_turn(r: dict[str, Any]) -> str:
    return f"Platform: {r['platform']}\nRequest: {r['request']}"


def messages(r: dict[str, Any], prompt: str) -> list[dict[str, str]]:
    if prompt == "ft":
        return [{"role": "system", "content": FT_SYSTEM}, {"role": "user", "content": user_turn(r)}]
    if prompt == "conv":  # fine-tune variant: the step conventions as system prompt, no few-shot turns
        return [{"role": "system", "content": CONVENTIONS}, {"role": "user", "content": user_turn(r)}]
    msgs = [{"role": "system", "content": CONVENTIONS}]
    for plat, req, steps in FEW_SHOT:
        msgs += [{"role": "user", "content": user_turn({"platform": plat, "request": req})},
                 {"role": "assistant", "content": dumps(steps)}]
    return msgs + [{"role": "user", "content": user_turn(r)}]


def ask(url: str, msgs: list[dict[str, str]], schema: dict[str, Any]) -> tuple[str, float]:
    body = {"messages": msgs, "temperature": 0.0, "top_k": 1, "seed": 0, "max_tokens": 300, "cache_prompt": True,
            "chat_template_kwargs": {"enable_thinking": False},
            "grammar": GRAMMAR}  # schema.gbnf(): the json_schema path misroutes Gemma 4 output (see schema.gbnf)
    req = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=120) as resp:
        out = json.loads(resp.read())
    return out["choices"][0]["message"]["content"] or "", time.perf_counter() - t0


def score(r: dict[str, Any], pred: list[dict[str, Any]] | None, valid: bool, latency: float, raw: str = "") -> dict[str, Any]:
    abstain = valid and not pred
    c = compare(r["gold"], pred if valid else None)
    return {"id": r["id"], "platform": r["platform"], "request": r["request"], "gold": r["gold"], "pred": pred,
            "raw": raw, "valid": valid, "abstain": abstain, "exact": c["exact"] and valid,
            "confident_wrong": valid and not abstain and not c["exact"], "slot_hits": c["slot_hits"] if valid else 0,
            "slot_total": c["slot_total"], "latency_s": latency}


def run_rules() -> None:
    for s in SETS:
        out = []
        for r in rows(s):
            t0 = time.perf_counter()
            pred = gold_of(r["request"], r["platform"])
            dt = time.perf_counter() - t0
            out.append(score(r, pred, pred is not None, dt))  # None = the grammar declines (an abstention, not output)
            if pred is None:
                out[-1]["valid"] = False
        write("rules", s, out)


def run_server(name: str, url: str, prompt: str, sets: list[str]) -> None:
    schema = output_schema()
    ask(url, messages({"platform": "macos", "request": "open calculator"}, prompt), schema)  # warm the prompt cache
    for s in sets:
        out = []
        for r in rows(s):
            try:
                raw, dt = ask(url, messages(r, prompt), schema)
                obj = json.loads(raw)
                ok = validate(obj) is None
                pred = obj.get("steps") if ok else None
            except (json.JSONDecodeError, OSError, KeyError, AttributeError) as exc:
                raw, dt, ok, pred = f"error: {exc}", float("nan"), False, None
            out.append(score(r, pred, ok, dt, raw))
        write(name, s, out)


def write(name: str, s: str, out: list[dict[str, Any]]) -> None:
    RES.mkdir(parents=True, exist_ok=True)
    (RES / f"{name}_{s}.jsonl").write_text("".join(json.dumps(o) + "\n" for o in out))
    m = metrics(out)
    print(f"{name} {s}: " + json.dumps(m), flush=True)


def metrics(out: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(out)
    lat = [o["latency_s"] for o in out if o["latency_s"] == o["latency_s"]]
    return {"n": n, "exact": round(100 * sum(o["exact"] for o in out) / n, 1),
            "slot_acc": round(100 * sum(o["slot_hits"] for o in out) / max(1, sum(o["slot_total"] for o in out)), 1),
            "valid": round(100 * sum(o["valid"] for o in out) / n, 1),
            "confident_wrong": round(100 * sum(o["confident_wrong"] for o in out) / n, 1),
            "abstain": round(100 * sum(o["abstain"] or not o["valid"] for o in out) / n, 1),
            "median_latency_s": round(statistics.median(lat), 3) if lat else None}


def write_sft(variant: str = "", prompt: str = "ft") -> None:
    """variant: a data/<variant>/ training set; prompt "conv" writes sft-conv (conventions as system prompt)."""
    sft = OUT / ("sft-" + (variant or prompt) if variant or prompt != "ft" else "sft")
    sft.mkdir(parents=True, exist_ok=True)
    for split in ("train", "valid"):
        src = [json.loads(l) for l in (DATA / variant / f"{split}.jsonl").read_text().splitlines() if l.strip()]
        lines = [json.dumps({"messages": messages(r, prompt) + [{"role": "assistant", "content": dumps(r["gold"])}]})
                 for r in src]
        (sft / f"{split}.jsonl").write_text("\n".join(lines) + "\n")
        print(split, len(lines))


def table() -> None:
    names = sorted({p.stem.rsplit("_", 1)[0] for p in RES.glob("*_A.jsonl")})
    print("| model | set | n | exact % | slot acc % | schema-valid % | confident-wrong % | abstain/invalid % | median latency s |")
    print("|---|---|---|---|---|---|---|---|---|")
    for nm in names:
        for s in SETS:
            p = RES / f"{nm}_{s}.jsonl"
            if p.exists():
                m = metrics([json.loads(l) for l in p.read_text().splitlines()])
                print(f"| {nm} | {s} | {m['n']} | {m['exact']} | {m['slot_acc']} | {m['valid']} | {m['confident_wrong']} | "
                      f"{m['abstain']} | {m['median_latency_s']} |")


def short(steps: list[dict[str, Any]] | None) -> str:
    if steps is None:
        return "(none)"
    return "; ".join(st["type"] + "(" + ", ".join(f"{k}={v!r}" for k, v in st["args"].items() if v not in (None, "", []))
                     + ")" for st in steps) or "[] (abstain)"


def misses(n: int = 10) -> None:
    """The first n misses per model on set C (wild), as markdown rows."""
    names = sorted({p.stem.rsplit("_", 1)[0] for p in RES.glob("*_C.jsonl")})
    for nm in names:
        out = [json.loads(l) for l in (RES / f"{nm}_C.jsonl").read_text().splitlines()]
        bad = [o for o in out if not o["exact"]]
        print(f"\n#### {nm} on C: {len(bad)} misses of {len(out)}\n")
        print("| request | gold | predicted | kind |\n|---|---|---|---|")
        for o in bad[:n]:
            kind = "confident-wrong" if o["confident_wrong"] else "abstain" if o["abstain"] else "invalid/declined"
            print(f"| {o['request']} | {short(o['gold'])} | {short(o['pred'])} | {kind} |".replace("\n", " "))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["rules", "server", "sft", "table", "misses"])
    ap.add_argument("--name")
    ap.add_argument("--url", default="http://127.0.0.1:8097")
    ap.add_argument("--prompt", choices=["zeroshot", "ft", "conv"], default="zeroshot")
    ap.add_argument("--sets", default="A,B,C,C_haiku")
    ap.add_argument("--variant", default="")
    a = ap.parse_args()
    if a.what == "rules":
        run_rules()
    elif a.what == "server":
        run_server(a.name, a.url, a.prompt, a.sets.split(","))
    elif a.what == "sft":
        write_sft(a.variant, a.prompt if a.prompt != "zeroshot" else "ft")
    elif a.what == "misses":
        misses()
    else:
        table()
