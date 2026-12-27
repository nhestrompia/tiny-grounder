"""Offline next-call accuracy of a planner base (optionally with a LoRA adapter) on plain-arm examples, with MLX.

    <mlx venv>/bin/python -m tools.public_grounding_eval --data runs/planner-sft/public-grounding/eval/native-valid-act-ref.jsonl \\
        --mlx runs/planner-ft/base/e2b-q4 [--adapter DIR] --out runs/planner-ft-public/eval/stock-native.json

Each case is the windowed plain-arm prompt the planner sends (the row's messages without the last), rendered with the
model's own chat template and thinking off; greedy decoding. The reply's tool call is parsed from the template's text
form (Gemma 4 ``<|tool_call>call:NAME{...}<tool_call|>``, Qwen ``<function=...>`` XML, or a JSON object) and scored
against the recorded call:

* ``tool``: the same tool;
* ``refs``: for gold act calls that name refs, the same refs in the same order (``act_refs``: structural, so short
  UIA refs such as ``u00:00s`` count), the element-choice metric of this study;
* ``op``: the same first op;
* ``exact``: the same arguments after JSON normalization (whitespace collapsed, empty values dropped).

Host memory pressure is checked every 10 cases; the run stops (with partial results written) at critical.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.public_grounding_convert import act_refs  # noqa: E402

GEMMA_CALL = re.compile(r"<\|tool_call\>\s*call:([\w.-]+)\s*(\{.*?\})\s*<tool_call\|>", re.S)
GEMMA_CALL_OPEN = re.compile(r"<\|tool_call\>\s*call:([\w.-]+)\s*(\{.*)", re.S)
QUOTE = '<|"|>'


class GemmaArgs:
    """Recursive-descent reader for Gemma 4's tool-call argument syntax: bare keys, ``<|"|>``-delimited strings."""

    def __init__(self, text: str) -> None:
        self.s, self.i = text, 0

    def ws(self) -> None:
        while self.i < len(self.s) and self.s[self.i] in " \n\t\r":
            self.i += 1

    def value(self) -> Any:
        self.ws()
        s = self.s
        if s.startswith(QUOTE, self.i):
            end = s.find(QUOTE, self.i + len(QUOTE))
            if end < 0:
                raise ValueError("unterminated string")
            out = s[self.i + len(QUOTE):end]
            self.i = end + len(QUOTE)
            return out
        if s[self.i] == "{":
            self.i += 1
            obj: dict[str, Any] = {}
            self.ws()
            if s[self.i] == "}":
                self.i += 1
                return obj
            while True:
                self.ws()
                m = re.compile(r'"?([\w.-]+)"?\s*:').match(s, self.i)
                if not m:
                    raise ValueError(f"key expected at {self.i}")
                self.i = m.end()
                obj[m.group(1)] = self.value()
                self.ws()
                if s[self.i] == ",":
                    self.i += 1
                    continue
                if s[self.i] == "}":
                    self.i += 1
                    return obj
                raise ValueError(f"',' or '}}' expected at {self.i}")
        if s[self.i] == "[":
            self.i += 1
            arr: list[Any] = []
            self.ws()
            if s[self.i] == "]":
                self.i += 1
                return arr
            while True:
                arr.append(self.value())
                self.ws()
                if s[self.i] == ",":
                    self.i += 1
                    continue
                if s[self.i] == "]":
                    self.i += 1
                    return arr
                raise ValueError(f"',' or ']' expected at {self.i}")
        if s.startswith('"', self.i):  # a JSON string, if the model falls back to it
            obj2, end = json.JSONDecoder().raw_decode(s, self.i)
            self.i = end
            return obj2
        m = re.compile(r"-?\d+(\.\d+)?([eE][-+]?\d+)?|true|false|null").match(s, self.i)
        if not m:
            raise ValueError(f"value expected at {self.i}")
        self.i = m.end()
        return json.loads(m.group(0))


def parse_call(text: str) -> tuple[str, dict[str, Any]] | None:
    """The first tool call in a reply, or None."""
    for rx in (GEMMA_CALL, GEMMA_CALL_OPEN):
        m = rx.search(text)
        if m:
            try:
                args = GemmaArgs(m.group(2)).value()
                return m.group(1), args if isinstance(args, dict) else {}
            except (ValueError, IndexError, json.JSONDecodeError):
                continue
    m = re.search(r"<function=([\w.-]+)>(.*?)</function>", text, re.S)
    if m:
        args: dict[str, Any] = {}
        for pm in re.finditer(r"<parameter=([\w.-]+)>\s*(.*?)\s*</parameter>", m.group(2), re.S):
            try:
                args[pm.group(1)] = json.loads(pm.group(2))
            except json.JSONDecodeError:
                args[pm.group(1)] = pm.group(2)
        return m.group(1), args
    start = text.find("{")
    while start != -1:
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError:
            start = text.find("{", start + 1)
            continue
        if isinstance(obj, dict) and isinstance(obj.get("name"), str):
            a = obj.get("arguments") or obj.get("parameters") or {}
            if isinstance(a, str):
                try:
                    a = json.loads(a)
                except json.JSONDecodeError:
                    a = {}
            return obj["name"], a if isinstance(a, dict) else {}
        start = text.find("{", start + 1)
    return None


def norm(v: Any) -> Any:
    if isinstance(v, str):
        return re.sub(r"\s+", " ", v).strip()
    if isinstance(v, dict):
        return {k: norm(x) for k, x in sorted(v.items()) if x not in (None, "", [], {})}
    if isinstance(v, list):
        return [norm(x) for x in v]
    return v


def first_op(args: dict[str, Any]) -> str:
    steps = args.get("actions") if isinstance(args.get("actions"), list) else [args.get("action")]
    return str((steps[0] or {}).get("op") or "") if steps and isinstance(steps[0], dict) else ""


def score(pred: tuple[str, dict[str, Any]] | None, gold: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    gold_refs = act_refs(gold[1]) if gold[0] == "act" else []
    out: dict[str, Any] = {"call": pred is not None, "tool": False, "op": False, "exact": False,
                           "ref_case": bool(gold_refs), "refs": False}
    if pred is None:
        return out
    out["tool"] = pred[0] == gold[0]
    if out["tool"] and gold[0] == "act":
        out["op"] = first_op(pred[1]) == first_op(gold[1])
        out["refs"] = bool(gold_refs) and act_refs(pred[1]) == gold_refs
    out["exact"] = out["tool"] and norm(pred[1]) == norm(gold[1])
    return out


def pressure_level() -> int:
    try:
        return int(subprocess.run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"], capture_output=True,
                                  text=True, timeout=5).stdout.strip() or 0)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def template_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tool-call arguments as objects (chat templates iterate them); the files store JSON strings."""
    out = []
    for m in messages:
        if m.get("tool_calls"):
            m = {**m, "tool_calls": [{**c, "function": {**c["function"], "arguments": json.loads(c["function"]["arguments"])
                                                        if isinstance(c["function"]["arguments"], str) else c["function"]["arguments"]}}
                                     for c in m["tool_calls"]]}
        out.append(m)
    return out


def summarize(per: list[dict[str, Any]]) -> dict[str, Any]:
    def rates(rows: list[dict[str, Any]]) -> dict[str, Any]:
        ref_rows = [r for r in rows if r["ref_case"]]
        acts = [r for r in rows if r["gold"] == "act"]
        return {"n": len(rows), "tool": round(sum(r["tool"] for r in rows) / max(1, len(rows)), 3),
                "exact": round(sum(r["exact"] for r in rows) / max(1, len(rows)), 3),
                "act_n": len(acts), "op": round(sum(r["op"] for r in acts) / max(1, len(acts)), 3),
                "ref_n": len(ref_rows), "ref_acc": round(sum(r["refs"] for r in ref_rows) / max(1, len(ref_rows)), 3),
                "no_call": sum(not r["call"] for r in rows)}

    groups: dict[str, list[dict[str, Any]]] = {}
    for r in per:
        groups.setdefault(f"platform:{r['platform']}", []).append(r)
        groups.setdefault(f"source:{r['source']}", []).append(r)
    return {"all": rates(per), **{k: rates(v) for k, v in sorted(groups.items())}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", required=True)
    ap.add_argument("--mlx", required=True, help="an MLX model dir (the 4-bit base the adapters were trained on)")
    ap.add_argument("--adapter", default="")
    ap.add_argument("--adapter-file", default="", help="a checkpoint file inside --adapter to load instead of adapters.safetensors")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--max-tokens", type=int, default=200)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    from mlx_lm import generate, load
    from mlx_lm.sample_utils import make_sampler

    rows = [json.loads(line) for line in Path(args.data).open(encoding="utf-8") if line.strip()]
    if args.limit:
        rows = rows[: args.limit]
    adapter = args.adapter or None
    if adapter and args.adapter_file:
        import shutil
        import tempfile

        tmp = Path(tempfile.mkdtemp(prefix="pg-adapter-"))
        shutil.copy(Path(adapter) / "adapter_config.json", tmp / "adapter_config.json")
        shutil.copy(Path(adapter) / args.adapter_file, tmp / "adapters.safetensors")
        adapter = str(tmp)
    model, tok = load(args.mlx, adapter_path=adapter)
    sampler = make_sampler(temp=0.0)
    per: list[dict[str, Any]] = []
    started = time.time()
    stopped = ""
    for i, r in enumerate(rows):
        if i % 10 == 0 and pressure_level() >= 4:
            stopped = f"memory pressure critical at case {i}"
            break
        fn = r["messages"][-1]["tool_calls"][0]["function"]
        gold = (fn["name"], json.loads(fn["arguments"]))
        prompt = tok.apply_chat_template(template_messages(r["messages"][:-1]), tools=r["tools"], tokenize=False,
                                         add_generation_prompt=True, enable_thinking=False)
        text = generate(model, tok, prompt, max_tokens=args.max_tokens, sampler=sampler)
        pred = parse_call(text)
        per.append({"i": i, "platform": r.get("platform"), "source": r.get("source", "native"), "family": r.get("family"),
                    "gold": gold[0], "gold_refs": act_refs(gold[1]) if gold[0] == "act" else [],
                    "pred_tool": pred[0] if pred else None, "pred_refs": act_refs(pred[1]) if pred and pred[0] == "act" else [],
                    **score(pred, gold), "raw": text[:400]})
    result = {"artifact": args.mlx + (f" + {args.adapter}" + (f"/{args.adapter_file}" if args.adapter_file else "") if args.adapter else ""),
              "data": args.data, "cases": len(per), "stopped": stopped, "summary": summarize(per),
              "wall_seconds": round(time.time() - started, 1)}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps({**result, "per": per}, indent=1, ensure_ascii=False))
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
