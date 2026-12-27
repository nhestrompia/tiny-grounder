"""Next-tool-call accuracy on held-out native examples (plain arm), identical cases for every artifact.

    # a GGUF behind llama-server: the planner's own path (OpenAI tools in, parsed tool_calls out)
    .venv-mlx/bin/python planner/finetune/offline_eval_native.py --data runs/planner-sft/native-v1/valid.jsonl \\
        --server http://127.0.0.1:8091
    # MLX (a base, optionally with an adapter, or a fused model): the reply is parsed from the chat template's
    # tool-call text (Qwen XML or a JSON object)
    .venv-mlx/bin/python planner/finetune/offline_eval_native.py --data ... --mlx BASE [--adapter DIR]

Each case is the windowed plain-arm prompt the planner would send; greedy decoding, thinking off. Scored against the
teacher's call: a tool call at all, the same tool, the same arguments (exact, after JSON normalization), and for act
calls the same refs in the same order.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))

REF = re.compile(r"\b[\w-]+:r\d+:[\w.-]+\b")  # surface refs inside free text (ax-app:r3:n5, web-1:r2:n5)


def refs_of(args: Any, key: str = "") -> list[str]:
    """Every ref an argument set points at, in order: values of ref-valued keys (ref, refs, *_ref, *_refs) whatever
    their shape (short UIA refs like u00:00s have no :r<revision>: part), plus surface refs found in other strings."""
    out: list[str] = []
    refkey = key == "ref" or key == "refs" or key.endswith(("_ref", "_refs"))
    if isinstance(args, dict):
        for k in sorted(args):
            out += refs_of(args[k], k)
    elif isinstance(args, list):
        for v in args:
            out += refs_of(v, key)
    elif isinstance(args, str):
        out += [args] if refkey else REF.findall(args)
    return out


def norm(v: Any) -> Any:
    if isinstance(v, str):
        return re.sub(r"\s+", " ", v).strip()
    if isinstance(v, dict):
        return {k: norm(x) for k, x in sorted(v.items()) if x not in (None, "", [], {})}
    if isinstance(v, list):
        return [norm(x) for x in v]
    return v


GEMMA_STR = re.compile(r'<\|"\|>(.*?)<\|"\|>', re.S)
JSON_STR = re.compile(r'"(?:[^"\\]|\\.)*"')


def parse_gemma_call(text: str) -> tuple[str, dict[str, Any]] | None:
    """Gemma 4: <|tool_call>call:NAME{key:value,...}<tool_call|>, strings quoted as <|"|>...<|"|>, keys bare."""
    m = re.search(r"<\|tool_call>\s*call:([\w.-]+)\s*(\{.*?\})\s*<tool_call\|>", text, re.S)
    if not m:
        return None
    body = GEMMA_STR.sub(lambda g: json.dumps(g.group(1)), m.group(2))
    out, last = [], 0
    for sm in JSON_STR.finditer(body):  # quote bare keys only outside string literals
        out.append(re.sub(r"([{,]\s*)([A-Za-z_][\w-]*)\s*:", r'\1"\2":', body[last:sm.start()]))
        out.append(sm.group(0))
        last = sm.end()
    out.append(re.sub(r"([{,]\s*)([A-Za-z_][\w-]*)\s*:", r'\1"\2":', body[last:]))
    try:
        args = json.loads("".join(out))
    except json.JSONDecodeError:
        return m.group(1), {}
    return m.group(1), args if isinstance(args, dict) else {}


def parse_text_call(text: str) -> tuple[str, dict[str, Any]] | None:
    if "<|tool_call>" in text:
        return parse_gemma_call(text)
    m = re.search(r"<function=([\w.-]+)>(.*?)</function>", text, re.S)
    if m:
        args: dict[str, Any] = {}
        for pm in re.finditer(r"<parameter=([\w.-]+)>\s*(.*?)\s*</parameter>", m.group(2), re.S):
            raw = pm.group(2)
            try:
                args[pm.group(1)] = json.loads(raw)
            except json.JSONDecodeError:
                args[pm.group(1)] = raw
        return m.group(1), args
    start = text.find("{")
    while start != -1:
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError:
            start = text.find("{", start + 1)
            continue
        if isinstance(obj, dict) and isinstance(obj.get("name"), str):
            args = obj.get("arguments") or obj.get("parameters") or {}
            return obj["name"], args if isinstance(args, dict) else {}
        start = text.find("{", start + 1)
    return None


def score(pred: tuple[str, dict[str, Any]] | None, gold: tuple[str, dict[str, Any]]) -> dict[str, bool]:
    if pred is None:
        return {"call": False, "tool": False, "refs": False, "exact": False}
    tool = pred[0] == gold[0]
    refs = tool and refs_of(pred[1]) == refs_of(gold[1])
    return {"call": True, "tool": tool, "refs": refs, "exact": tool and norm(pred[1]) == norm(gold[1])}


def aggregate(rows: list[dict[str, Any]], preds: list[tuple[Any, str]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    totals = {"n": 0, "call": 0, "tool": 0, "refs": 0, "exact": 0}
    by_tool: dict[str, dict[str, int]] = {}
    per = []
    for r, (pred, raw) in zip(rows, preds, strict=True):
        fn = r["messages"][-1]["tool_calls"][0]["function"]
        gold = (fn["name"], json.loads(fn["arguments"]))
        s = score(pred, gold)
        totals["n"] += 1
        for k, v in s.items():
            totals[k] += int(v)
        b = by_tool.setdefault(gold[0], {"n": 0, "tool": 0, "refs": 0, "exact": 0})
        b["n"] += 1
        for k in ("tool", "refs", "exact"):
            b[k] += int(s[k])
        per.append({"family": r.get("family"), "platform": r.get("platform"), "gold": gold[0], **s, "pred": raw})
    return {**totals, "rates": {k: round(totals[k] / max(1, totals["n"]), 3) for k in ("call", "tool", "refs", "exact")},
            "by_tool": by_tool}, per


def rescore(path: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Re-score a saved MLX result from its stored raw replies (after a scoring fix); the model is not rerun."""
    old = json.loads(Path(path).read_text())
    preds = [(parse_text_call(p["pred"]), p["pred"]) for p in old["per"]]
    result, per = aggregate(rows, preds)
    new = {**old, **result, "per": per, "rescored": time.strftime("%Y-%m-%d %H:%M")}
    Path(path).write_text(json.dumps(new, indent=1, ensure_ascii=False))
    return new


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--mlx", default="")
    ap.add_argument("--adapter", default="")
    ap.add_argument("--server", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--max-tokens", type=int, default=400)
    ap.add_argument("--out", default="")
    ap.add_argument("--rescore", nargs="*", default=[], help="saved MLX result files to re-score in place")
    args = ap.parse_args()
    rows = [json.loads(l) for l in Path(args.data).open(encoding="utf-8")]
    if args.limit:
        rows = rows[: args.limit]
    if args.rescore:
        for path in args.rescore:
            r = rescore(path, rows)
            print(path, json.dumps({k: r[k] for k in ("n", "call", "tool", "refs", "exact")}))
        return 0
    if args.mlx:
        from mlx_lm import generate, load
        from mlx_lm.sample_utils import make_sampler

        model, tok = load(args.mlx, adapter_path=args.adapter or None)
        sampler = make_sampler(temp=0.0)

        def predict(messages, tools):
            from train_mlx import template_messages  # needs mlx; only the --mlx path uses it
            prompt = tok.apply_chat_template(template_messages(messages), tools=tools, tokenize=False,
                                             add_generation_prompt=True, enable_thinking=False)
            text = generate(model, tok, prompt, max_tokens=args.max_tokens, sampler=sampler)
            return parse_text_call(text), text
    elif args.server:
        def predict(messages, tools):
            body = {"messages": messages, "tools": tools, "temperature": 0, "top_k": 0, "top_p": 1, "seed": 0,
                    "max_tokens": args.max_tokens, "chat_template_kwargs": {"enable_thinking": False}}
            req = urllib.request.Request(args.server.rstrip("/") + "/v1/chat/completions", json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=300) as fh:
                msg = json.load(fh)["choices"][0]["message"]
            calls = msg.get("tool_calls") or []
            if calls:
                fn = calls[0]["function"]
                try:
                    a = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    a = {}
                return (fn["name"], a if isinstance(a, dict) else {}), json.dumps(calls)
            text = msg.get("content") or ""
            return parse_text_call(text), text
    else:
        raise SystemExit("--mlx or --server")
    started = time.time()
    preds = [predict(r["messages"][:-1], r["tools"]) for r in rows]
    result, per = aggregate(rows, preds)
    result = {"artifact": (args.mlx + (f" + {args.adapter}" if args.adapter else "")) or args.server, "data": args.data,
              **result, "wall_seconds": round(time.time() - started, 1)}
    print(json.dumps(result, indent=1))
    if args.out:
        Path(args.out).write_text(json.dumps({**result, "per": per}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
