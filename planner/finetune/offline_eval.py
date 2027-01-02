"""Next-decision accuracy of one artifact on held-out compact turns (identical cases for every artifact).

    # MLX (bf16 base, optionally with a LoRA adapter, or a fused model directory)
    .venv-mlx/bin/python planner/finetune/offline_eval.py --data runs/planner-sft/v1/valid.jsonl --mlx BASE [--adapter DIR]
    # a GGUF behind llama-server (any quantization), same prompts through its chat template
    .venv-mlx/bin/python planner/finetune/offline_eval.py --data ... --server http://127.0.0.1:8091

Each case is the recorded (system, goal + state) prompt; the model decodes greedily, thinking off, without the
planner's grammar (MLX has none; the server is called the same way so the numbers compare). Scored against the
teacher's decision: parses as JSON, same op, same target, and the same decision apart from the reason.
"""
from __future__ import annotations

import argparse
import json
import re
import time
import urllib.request
from pathlib import Path
from typing import Any

KEYS = {"act": ("target", "action", "text"), "query": ("query",), "inspect": ("target", "text"), "read": (),
        "ask": (), "stop": (), "finish": ("answer",)}


def parse(text: str) -> dict[str, Any] | None:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        v = json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            return None
        try:
            v = json.loads(m.group(0))
        except json.JSONDecodeError:
            return None
    return v if isinstance(v, dict) else None


def norm(v: Any) -> Any:
    if isinstance(v, str):
        return re.sub(r"\s+", " ", v).strip().casefold()
    if isinstance(v, dict):
        return {k: norm(x) for k, x in v.items() if x not in (None, "")}
    if isinstance(v, list):
        return [norm(x) for x in v]
    return v


def score(pred: dict[str, Any] | None, gold: dict[str, Any]) -> dict[str, bool]:
    if pred is None:
        return {"json": False, "op": False, "target": False, "exact": False}
    op = pred.get("op") == gold["op"]
    target = op and norm(pred.get("target")) == norm(gold.get("target"))
    exact = op and all(norm(pred.get(k)) == norm(gold.get(k)) for k in KEYS.get(gold["op"], ()))
    return {"json": True, "op": op, "target": target, "exact": exact}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--mlx", default="")
    ap.add_argument("--adapter", default="")
    ap.add_argument("--server", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--max-tokens", type=int, default=200)
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    rows = [json.loads(l) for l in Path(args.data).open(encoding="utf-8")]
    if args.limit:
        rows = rows[: args.limit]
    gen = None
    if args.mlx:
        from mlx_lm import generate, load
        from mlx_lm.sample_utils import make_sampler

        model, tok = load(args.mlx, adapter_path=args.adapter or None)
        sampler = make_sampler(temp=0.0)

        def gen(messages: list[dict[str, str]]) -> str:
            prompt = tok.apply_chat_template(messages, tokenize=False, add_generation_prompt=True, enable_thinking=False)
            return generate(model, tok, prompt, max_tokens=args.max_tokens, sampler=sampler)
    elif args.server:
        def gen(messages: list[dict[str, str]]) -> str:
            body = {"messages": messages, "temperature": 0, "top_k": 0, "top_p": 1, "seed": 0,
                    "max_tokens": args.max_tokens, "chat_template_kwargs": {"enable_thinking": False}}
            req = urllib.request.Request(args.server.rstrip("/") + "/v1/chat/completions", json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=300) as fh:
                return json.load(fh)["choices"][0]["message"].get("content") or ""
    else:
        raise SystemExit("--mlx or --server")
    totals: dict[str, int] = {"n": 0, "json": 0, "op": 0, "target": 0, "exact": 0}
    by_op: dict[str, dict[str, int]] = {}
    per = []
    started = time.time()
    for r in rows:
        gold = json.loads(r["messages"][2]["content"])
        text = gen(r["messages"][:2])
        s = score(parse(text), gold)
        totals["n"] += 1
        b = by_op.setdefault(gold["op"], {"n": 0, "op": 0, "exact": 0})
        b["n"] += 1
        for k, v in s.items():
            totals[k] += int(v)
        b["op"] += int(s["op"])
        b["exact"] += int(s["exact"])
        per.append({"family": r.get("family"), "op": gold["op"], **s, "pred": text[:300]})
    result = {"artifact": args.mlx + (f" + {args.adapter}" if args.adapter else "") or args.server, "data": args.data,
              **totals, "rates": {k: round(totals[k] / max(1, totals["n"]), 3) for k in ("json", "op", "target", "exact")},
              "by_op": by_op, "wall_seconds": round(time.time() - started, 1)}
    print(json.dumps({k: v for k, v in result.items() if k != "per"}, indent=1))
    if args.out:
        Path(args.out).write_text(json.dumps({**result, "per": per}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
