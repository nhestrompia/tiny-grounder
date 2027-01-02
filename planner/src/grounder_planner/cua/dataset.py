"""Build single-step next-action items from recorded Haiku transcripts (offline; no VM, no screen).

A recorded Claude CLI transcript (``*.agent.jsonl``) holds every screenshot tiny-grounder returned as a base64 image.
For each passing run, an item is a screenshot plus the next action Haiku took on it:

- ``click``: Haiku clicked an element (by ref, or click_at / click_xy on the image). The gold box is the element's
  text line found by OCR in the screenshot (the ref's label, or the line under Haiku's point), grown by a margin,
  because tiny-grounder receipts carry no element bounds. Icon-only targets are dropped (no text to find).
- ``type``: Haiku typed text (gold = the text; the field's box when its label is on screen).
- ``key``: Haiku pressed a chord (gold = the normalised chord).

Usage (writes images and items.jsonl under --out, which belongs in the gitignored runs/ tree):

    python -m grounder_planner.cua.dataset --runs /path/to/runs --tasks-dir demo --out runs/cua-models/offline
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import random
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterator

OBSERVE_TOOLS = {"screenshot", "ocr", "snapshot", "find", "context", "read_rows", "zoom"}
CLICK_OPS = {"click", "press", "select", "set_checked", "toggle", "double_click", "right_click", "expand"}
MARGIN_FRAC = 0.35  # of the text height, on every side: a text line is smaller than its button/row


def _norm(text: str) -> str:
    text = text.lower().replace("…", "").replace("...", "")
    text = re.sub(r"[^\w\s.@:/+-]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def norm_chord(chord: str) -> str:
    parts = re.split(r"[+\s]+", chord.strip().lower())
    alias = {"cmd": "cmd", "command": "cmd", "meta": "cmd", "super": "cmd", "win": "cmd", "ctrl": "ctrl",
             "control": "ctrl", "alt": "alt", "option": "alt", "opt": "alt", "shift": "shift", "return": "enter",
             "enter": "enter", "esc": "escape", "escape": "escape", "del": "delete", "delete": "delete",
             "backspace": "backspace", "arrowup": "up", "arrowdown": "down", "arrowleft": "left",
             "arrowright": "right", "pagedown": "pagedown", "pageup": "pageup", "page_down": "pagedown",
             "page_up": "pageup", "tab": "tab", "space": "space", "spacebar": "space", " ": "space"}
    mods = {"cmd", "ctrl", "alt", "shift"}
    out = [alias.get(p, p) for p in parts if p]
    return "+".join(sorted([p for p in out if p in mods]) + [p for p in out if p not in mods])


def norm_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\r", "")).strip().casefold()


# ---------------------------------------------------------------- transcript parsing


def _events(path: Path) -> Iterator[dict]:
    """Yield {"kind": "use"|"result", ...} in order."""
    for line in path.open():
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if d.get("type") not in ("user", "assistant"):
            continue
        content = d.get("message", {}).get("content")
        if not isinstance(content, list):
            continue
        for c in content:
            if c.get("type") == "tool_use":
                yield {"kind": "use", "id": c["id"], "name": c["name"].split("__")[-1], "input": c.get("input") or {}}
            elif c.get("type") == "tool_result":
                cc = c.get("content")
                parts = cc if isinstance(cc, list) else [{"type": "text", "text": str(cc or "")}]
                texts = [p.get("text", "") for p in parts if p.get("type") == "text"]
                imgs = [p["source"] for p in parts if p.get("type") == "image" and "source" in p]
                yield {"kind": "result", "id": c.get("tool_use_id"), "texts": texts, "images": imgs}


def _walk(obj: Any) -> Iterator[dict]:
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def ref_label(ref: str, texts: list[str]) -> str | None:
    """The label tiny-grounder gave a ref in an earlier result (newest first)."""
    for text in reversed(texts):
        if ref not in text:
            continue
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            obj = None
        if obj is not None:
            for d in _walk(obj):
                if d.get("ref") == ref:
                    for key in ("label", "name", "text", "title"):
                        if isinstance(d.get(key), str) and d[key].strip():
                            return d[key].strip()
        m = re.search(re.escape(ref) + r'[^"\n]{0,40}"([^"\n]{1,80})"', text)
        if m:
            return m.group(1).strip()
    return None


def _steps(name: str, inp: dict) -> list[dict]:
    if name == "act":
        if isinstance(inp.get("actions"), list):
            return inp["actions"]
        if isinstance(inp.get("action"), dict):
            return [inp["action"]]
        if isinstance(inp.get("steps"), list):
            return inp["steps"]
        return [inp] if inp.get("op") else []
    if name in ("click_at", "click_xy"):
        return [{"op": "click_at", "x": inp.get("x"), "y": inp.get("y")}]
    if name in ("type", "type_text"):
        return [{"op": "type", "text": inp.get("text", "")}]
    if name in ("key", "press_key"):
        return [{"op": "key", "chord": inp.get("key") or inp.get("chord", "")}]
    if name in ("click",):
        return [{"op": "click", "ref": inp.get("ref")}]
    return []


def _summarise(name: str, inp: dict, texts: list[str]) -> str:
    steps = _steps(name, inp)
    if not steps:
        arg = inp.get("destination") or inp.get("app") or inp.get("url") or ""
        return f"{name} {arg}".strip()
    out = []
    for s in steps[:4]:
        op = s.get("op", "?")
        label = ref_label(s["ref"], texts) if isinstance(s.get("ref"), str) else None
        tgt = f' "{label}"' if label else ""
        if op == "type":
            out.append(f'type "{str(s.get("text", ""))[:40]}"{" into" + tgt if tgt else ""}')
        elif op == "key":
            out.append(f"key {s.get('chord') or s.get('key')}")
        elif op == "click_at":
            out.append(f"click at ({s.get('x')}, {s.get('y')})")
        else:
            out.append(f"{op}{tgt}")
    return "; ".join(out)


def elements(texts: list[str], limit: int = 80) -> list[dict]:
    """Refs tiny-grounder listed before the screenshot (newest first, one per ref): the grounded mode's text view."""
    seen: dict[str, dict] = {}
    for text in reversed(texts):
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            continue
        for d in _walk(obj):
            ref = d.get("ref")
            label = next((d[k] for k in ("label", "name", "text", "title") if isinstance(d.get(k), str) and d[k].strip()), None)
            if isinstance(ref, str) and label and ref not in seen:
                seen[ref] = {"ref": ref, "role": str(d.get("role") or d.get("kind") or ""), "label": label.strip()[:80]}
        if len(seen) >= limit:
            break
    return list(seen.values())[:limit]


# ---------------------------------------------------------------- gold location


def _contains(box: list[float], x: float, y: float, tol: float = 3.0) -> bool:
    bx, by, bw, bh = box
    return bx - tol <= x <= bx + bw + tol and by - tol <= y <= by + bh + tol


def grow(box: list[float], frac: float = MARGIN_FRAC) -> list[float]:
    x, y, w, h = box
    m = max(3.0, h * frac)
    return [round(x - m, 1), round(y - m, 1), round(w + 2 * m, 1), round(h + 2 * m, 1)]


def _union(boxes: list[list[float]]) -> list[float]:
    x0 = min(b[0] for b in boxes)
    y0 = min(b[1] for b in boxes)
    x1 = max(b[0] + b[2] for b in boxes)
    y1 = max(b[1] + b[3] for b in boxes)
    return [x0, y0, x1 - x0, y1 - y0]


def _span(label_words: list[str], line: dict) -> list[float] | None:
    """Box of the words of `line` that spell `label_words` in order (exact run)."""
    words = line.get("words") or []
    norm = [_norm(w["text"]) for w in words]
    n = len(label_words)
    for i in range(len(norm) - n + 1):
        if norm[i:i + n] == label_words:
            return _union([w["box"] for w in words[i:i + n]])
    return None


def match_label(label: str, lines: list[dict]) -> list[float] | None:
    """Box of the on-screen text that shows `label` (a whole line, or an exact word run inside one).

    None when it is absent or appears more than once (ambiguous gold is dropped)."""
    want = _norm(label)
    if len(want) < 2:
        return None
    exact = [ln for ln in lines if _norm(ln["text"]) == want]
    if len(exact) == 1:
        return exact[0]["box"]
    if len(exact) > 1:
        return None
    label_words = want.split(" ")
    spans = [b for ln in lines if (b := _span(label_words, ln)) is not None]
    if len(spans) == 1:
        return spans[0]
    if not spans:  # a long label (a note's first line) may be cut on screen: accept a line that starts it
        part = [ln for ln in lines if len(_norm(ln["text"])) >= 12 and want.startswith(_norm(ln["text"]))]
        if len(part) == 1:
            return part[0]["box"]
    return None


def line_at(x: float, y: float, lines: list[dict], width: float) -> tuple[list[float], str] | None:
    """The text under a click: its whole line when short (one control), else the word under the point."""
    hits = [ln for ln in lines if _contains(ln["box"], x, y)]
    if len(hits) != 1:
        return None
    ln = hits[0]
    words = ln.get("words") or []
    if len(words) <= 3 and ln["box"][2] <= 0.3 * width:
        return ln["box"], ln["text"]
    near = [w for w in words if _contains(w["box"], x, y, tol=2.0)]
    if len(near) == 1:
        return near[0]["box"], near[0]["text"]
    return None


# ---------------------------------------------------------------- runs


def platform_of(path: str, arm: str) -> str:
    if arm in ("grounder", "vision", "a11y-cap"):
        return "web"
    low = path.lower()
    if "/mac" in low or "macab" in low or "macos" in low:
        return "mac"
    if "/win" in low or "windows" in low or "/native-win" in low:
        return "win"
    return "unknown"


def load_goals(tasks_dir: Path) -> dict[str, str]:
    goals: dict[str, str] = {}
    for f in sorted(tasks_dir.rglob("*.json")):
        try:
            d = json.loads(f.read_text())
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        items = d.get("tasks", d) if isinstance(d, dict) else d
        items = list(items.values()) if isinstance(items, dict) else items
        for t in items if isinstance(items, list) else []:
            if isinstance(t, dict) and isinstance(t.get("id"), str) and isinstance(t.get("goal"), str):
                goals.setdefault(t["id"], t["goal"])
    try:
        import yaml  # type: ignore[import-untyped]

        for f in sorted(tasks_dir.rglob("*.yaml")):
            try:
                d = yaml.safe_load(f.read_text())
            except Exception:  # noqa: BLE001 - foreign YAML files
                continue
            for t in d if isinstance(d, list) else []:
                if isinstance(t, dict) and isinstance(t.get("id"), str) and isinstance(t.get("goal"), str):
                    goals.setdefault(t["id"], t["goal"])
    except ImportError:
        pass
    return goals


def iter_runs(roots: list[Path]) -> Iterator[tuple[Path, dict]]:
    for root in roots:
        for agent in root.rglob("claude-claude-haiku-5-5__*.agent.jsonl"):
            parts = agent.name.split("__")
            if len(parts) < 4 or parts[1] not in ("tiny-grounder", "grounder", "vision"):
                continue
            rid = "__".join(parts[:4]).removesuffix(".agent.jsonl")
            res = agent.with_name(rid + ".json")
            if not res.exists():
                continue
            try:
                r = json.loads(res.read_text())
            except json.JSONDecodeError:
                continue
            if r.get("success") and r.get("valid", True):
                yield agent, r


def candidates(agent: Path, run: dict) -> Iterator[dict]:
    """Every (screenshot, next action) pair of one run."""
    texts: list[str] = []
    history: list[str] = []
    uses: dict[str, tuple[str, dict]] = {}
    pending: dict | None = None
    for ev in _events(agent):
        if ev["kind"] == "use":
            uses[ev["id"]] = (ev["name"], ev["input"])
            name, inp = ev["name"], ev["input"]
            if pending is not None and name not in OBSERVE_TOOLS and name != "done":
                steps = _steps(name, inp)
                if steps:
                    yield {**pending, "steps": steps, "history": list(history), "texts": list(texts)}
                pending = None
            if name not in OBSERVE_TOOLS and name != "context":
                history.append(_summarise(name, inp, texts))
            continue
        texts.extend(ev["texts"])
        if ev["images"]:
            name = uses.get(ev["id"], ("?", {}))[0]
            frame = None
            for t in ev["texts"]:
                try:
                    data = json.loads(t).get("data", {})
                    frame = {"coordinate_frame": data.get("coordinate_frame"), "image": data.get("image")}
                except (json.JSONDecodeError, AttributeError):
                    pass
            pending = {"image": ev["images"][-1], "frame": frame, "via": name}


def build(roots: list[Path], tasks_dir: Path, out: Path, per_platform: int, seed: int) -> list[dict]:
    from grounder_planner.cua.ocr_macos import ocr_lines

    goals = load_goals(tasks_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "images").mkdir(exist_ok=True)
    pool: dict[str, list[tuple[Path, dict, dict]]] = defaultdict(list)
    for agent, run in iter_runs(roots):
        plat = platform_of(str(agent), run.get("arm", ""))
        if plat == "unknown" or run.get("task_id") not in goals:
            continue
        for cand in candidates(agent, run):
            pool[plat].append((agent, run, cand))
    rng = random.Random(seed)
    items: list[dict] = []
    for plat in sorted(pool):
        cands = pool[plat]
        rng.shuffle(cands)
        quota = {"click": round(per_platform * 0.65), "type": round(per_platform * 0.2)}
        quota["key"] = per_platform - quota["click"] - quota["type"]
        per_task: dict[str, int] = defaultdict(int)
        used_runs: set[str] = set()
        got: dict[str, int] = defaultdict(int)
        for agent, run, cand in cands:
            if sum(got.values()) >= per_platform:
                break
            task = run["task_id"]
            if per_task[task] >= 2 or str(agent) in used_runs:
                continue
            item = _make_item(plat, run, cand, goals[task], out, ocr_lines, len(items))
            if item is None or got[item["gold"]["kind"]] >= quota[item["gold"]["kind"]]:
                continue
            got[item["gold"]["kind"]] += 1
            per_task[task] += 1
            used_runs.add(str(agent))
            items.append(item)
    with (out / "items.jsonl").open("w") as fh:
        for it in items:
            fh.write(json.dumps(it) + "\n")
    return items


def _make_item(plat: str, run: dict, cand: dict, goal: str, out: Path, ocr, n: int) -> dict | None:
    step = cand["steps"][0]
    op = step.get("op")
    src = cand["image"]
    ext = ".png" if "png" in src.get("media_type", "") else ".jpg"
    iid = f"{plat}-{n:03d}"
    img_path = out / "images" / (iid + ext)
    img_path.write_bytes(base64.b64decode(src["data"]))
    from PIL import Image

    with Image.open(img_path) as im:
        width, height = im.size
    lines = None
    gold: dict[str, Any] | None = None
    if op == "focus" and len(cand["steps"]) > 1 and cand["steps"][1].get("op") == "type":
        step, op = cand["steps"][1], "type"
    if op in CLICK_OPS and isinstance(step.get("ref"), str):
        label = ref_label(step["ref"], cand["texts"])
        if label:
            lines = ocr(str(img_path))
            box = match_label(label, lines)
            if box:
                gold = {"kind": "click", "box": grow(box), "label": label, "ref": step["ref"]}
    elif op == "click_at" and isinstance(step.get("x"), (int, float)):
        x, y = float(step["x"]), float(step["y"])
        img = (cand.get("frame") or {}).get("image") or {}
        if run.get("arm") == "vision" or img.get("size"):
            lines = ocr(str(img_path))
            hit = line_at(x, y, lines, width)
            if hit and len(re.sub(r"\W", "", hit[1])) >= 2:
                gold = {"kind": "click", "box": grow(hit[0]), "label": hit[1], "point": [x, y]}
    elif op == "type" and isinstance(step.get("text"), str) and step["text"].strip():
        gold = {"kind": "type", "text": step["text"]}
        if isinstance(step.get("ref"), str):
            label = ref_label(step["ref"], cand["texts"])
            if label:
                lines = ocr(str(img_path))
                box = match_label(label, lines)
                if box:
                    gold["field_box"] = grow(box)
                gold["label"] = label
            gold["ref"] = step["ref"]
    elif op == "key" and (step.get("chord") or step.get("key")):
        gold = {"kind": "key", "chord": norm_chord(str(step.get("chord") or step.get("key")))}
    if gold is None:
        img_path.unlink(missing_ok=True)
        return None
    return {"id": iid, "platform": plat, "task_id": run["task_id"], "goal": goal,
            "history": cand["history"][-8:], "image": os.path.relpath(img_path, out), "size": [width, height],
            "gold": gold, "elements": elements(cand["texts"]), "source_run": run.get("launch_id") or run.get("run_id"), "via": cand.get("via")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--runs", action="append", required=True, type=Path)
    ap.add_argument("--tasks-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--per-platform", type=int, default=20)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args(argv)
    items = build(a.runs, a.tasks_dir, a.out, a.per_platform, a.seed)
    counts: dict[tuple[str, str], int] = defaultdict(int)
    for it in items:
        counts[(it["platform"], it["gold"]["kind"])] += 1
    print(json.dumps({f"{p}/{k}": v for (p, k), v in sorted(counts.items())}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
