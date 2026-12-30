"""Score a computer-use model on the single-step items from `cua.dataset`, in its native format (and grounded).

    python -m grounder_planner.cua.offline_eval --items runs/cua-models/offline/items.jsonl \
        --family mage --base-url http://127.0.0.1:8095 --mode native --out runs/cua-models/offline/mage-4bit-native.jsonl

Resumable: items already in --out are skipped. Scoring:

- click: the first action is a click (left/double/triple/right) whose point lies in the gold box; grounded mode also
  accepts the gold ref.
- type: the first action types the gold text (case and whitespace folded). `type_lenient` also accepts a click in the
  gold field or its ref (the model focusing the field first, which these models do before typing).
- key: the first key action's chord equals the gold chord; CMD and CTRL count as the same key (the adapter maps the
  model's CTRL to CMD on macOS, as tiny-grounder's MOD does).
"""

from __future__ import annotations

import argparse
import base64
import json
import statistics
import time
from collections import defaultdict
from pathlib import Path

import httpx

from grounder_planner.cua.dataset import norm_chord, norm_text
from grounder_planner.cua.models import Action, build_messages, parse_canvas, parse_on_frame, prepare_image

CLICKS = {"click", "double_click", "triple_click", "right_click"}


def _inside(box: list[float], x: float | None, y: float | None) -> bool:
    if x is None or y is None:
        return False
    bx, by, bw, bh = box
    return bx <= x <= bx + bw and by <= y <= by + bh


def _chord(keys: list[str]) -> str:
    return norm_chord("+".join(keys)).replace("cmd", "ctrl")


def score(item: dict, actions: list[Action]) -> dict:
    gold = item["gold"]
    first = actions[0] if actions else Action("invalid")
    out = {"correct": False, "lenient": False}
    if gold["kind"] == "click":
        ok = first.kind in CLICKS and (_inside(gold["box"], first.x, first.y) or
                                       (first.ref is not None and first.ref == gold.get("ref")))
        out["correct"] = out["lenient"] = ok
    elif gold["kind"] == "type":
        typed = next((a for a in actions if a.kind == "type"), None)
        ok = first.kind == "type" and norm_text(first.text or "") == norm_text(gold["text"])
        out["correct"] = ok
        focus = first.kind in CLICKS and ((gold.get("field_box") and _inside(gold["field_box"], first.x, first.y)) or
                                          (first.ref is not None and first.ref == gold.get("ref")))
        later = typed is not None and norm_text(typed.text or "") == norm_text(gold["text"])
        out["lenient"] = ok or bool(focus) or (first.kind in CLICKS and later)
    elif gold["kind"] == "key":
        k = next((a for a in actions if a.kind == "key"), None)
        ok = first.kind == "key" and _chord(first.keys) == gold["chord"].replace("cmd", "ctrl")
        out["correct"] = ok
        out["lenient"] = ok or (k is not None and _chord(k.keys) == gold["chord"].replace("cmd", "ctrl"))
    return out


def run(items_path: Path, family: str, base_url: str, mode: str, out: Path, max_tokens: int, timeout: float,
        chat_kwargs: dict, limit: int | None, canvas: tuple[int, int] | None = None,
        think_budget: int | None = None) -> list[dict]:
    root = items_path.parent
    items = [json.loads(line) for line in items_path.open()]
    if limit:
        items = items[:limit]
    done = {}
    if out.exists():
        for line in out.open():
            r = json.loads(line)
            done[r["id"]] = r
    with httpx.Client(timeout=timeout) as client, out.open("a") as fh:
        for it in items:
            if it["id"] in done:
                continue
            img, mime, frame = prepare_image(family, (root / it["image"]).read_bytes(), canvas)
            url = f"data:{mime};base64," + base64.b64encode(img).decode()
            elements = it.get("elements") if mode == "grounded" else None
            messages, tools = build_messages(family, it["goal"], it["history"], url, platform=it["platform"],
                                             elements=elements)
            body = {"messages": messages, "max_tokens": max_tokens, "temperature": 0.0}
            if think_budget is not None:
                body["think_budget"] = think_budget
            if tools:
                body["tools"] = tools
            if chat_kwargs:
                body["chat_template_kwargs"] = chat_kwargs
            t0 = time.time()
            try:
                resp = client.post(base_url.rstrip("/") + "/v1/chat/completions", json=body).json()
                text = resp["choices"][0]["message"]["content"] or ""
                err = None
            except Exception as exc:  # noqa: BLE001 - recorded per item
                resp, text, err = {}, "", f"{type(exc).__name__}: {exc}"
            wall = time.time() - t0
            actions = parse_on_frame(family, text, frame)
            rec = {"id": it["id"], "platform": it["platform"], "kind": it["gold"]["kind"], "size": it["size"],
                   **score(it, actions), "actions": [a.to_dict() for a in actions[:3]], "text": text[-1500:],
                   "wall_s": round(wall, 2), "usage": resp.get("usage"), "timings": resp.get("timings"),
                   "error": err}
            fh.write(json.dumps(rec) + "\n")
            fh.flush()
            done[it["id"]] = rec
    return [done[it["id"]] for it in items if it["id"] in done]


def summarise(recs: list[dict]) -> dict:
    by: dict[str, list[dict]] = defaultdict(list)
    for r in recs:
        by[r["platform"]].append(r)
        by["all"].append(r)
    out = {}
    for k, rs in sorted(by.items()):
        out[k] = {"n": len(rs), "correct": sum(r["correct"] for r in rs), "lenient": sum(r["lenient"] for r in rs),
                  "acc": round(sum(r["correct"] for r in rs) / len(rs), 3)}
    walls = [r["wall_s"] for r in recs if not r.get("error")]
    t1280 = [r["wall_s"] for r in recs if r["size"] == [1280, 800] and not r.get("error")]
    gen = [r["timings"]["generation_tps"] for r in recs if r.get("timings")]
    pre = [r["timings"]["prompt_tps"] for r in recs if r.get("timings")]
    ptok = [r["usage"]["prompt_tokens"] for r in recs if r.get("usage")]
    ctok = [r["usage"]["completion_tokens"] for r in recs if r.get("usage")]
    peak = [r["timings"]["peak_memory_gb"] for r in recs if r.get("timings") and r["timings"].get("peak_memory_gb")]
    out["speed"] = {
        "median_step_s": round(statistics.median(walls), 2) if walls else None,
        "median_step_s_1280x800": round(statistics.median(t1280), 2) if t1280 else None,
        "median_prefill_tps": round(statistics.median(pre), 1) if pre else None,
        "median_decode_tps": round(statistics.median(gen), 1) if gen else None,
        "median_prompt_tokens": statistics.median(ptok) if ptok else None,
        "median_completion_tokens": statistics.median(ctok) if ctok else None,
        "max_peak_mlx_gb": max(peak) if peak else None,
        "parse_failures": sum(1 for r in recs if r["actions"] and r["actions"][0].get("kind") == "invalid"),
        "errors": sum(1 for r in recs if r.get("error")),
    }
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--items", type=Path, required=True)
    ap.add_argument("--family", required=True)
    ap.add_argument("--base-url", default="http://127.0.0.1:8095")
    ap.add_argument("--mode", choices=("native", "grounded"), default="native")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--max-tokens", type=int, default=1024)
    ap.add_argument("--timeout", type=float, default=600.0)
    ap.add_argument("--chat-kwargs", default="{}", help='JSON, e.g. {"enable_thinking": false}')
    ap.add_argument("--limit", type=int)
    ap.add_argument("--canvas", default="", help="override the family canvas, e.g. 1024x640 (same fit mode)")
    ap.add_argument("--think-budget", type=int, help="cap the <think> block at N tokens (Mage)")
    a = ap.parse_args(argv)
    recs = run(a.items, a.family, a.base_url, a.mode, a.out, a.max_tokens, a.timeout, json.loads(a.chat_kwargs),
               a.limit, parse_canvas(a.canvas), a.think_budget)
    print(json.dumps(summarise(recs)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
