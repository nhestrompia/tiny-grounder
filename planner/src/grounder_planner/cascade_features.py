"""Hand-written features of a cascade state (goal + calls so far) and a small tree-ensemble scorer over them.

The features name what decides "is the goal met?" on these tasks: which call came last and what it did (a save
chord, a submitted type, a read that matched rows), what the goal asks for (save, rename, create, a value, a page),
and whether the goal's own strings (quoted spans, file names, numbers, names) appear in the latest receipt or in
the typed text. A gradient-boosted tree ensemble trained offline is stored as JSON and evaluated here in pure
Python, so the planner needs no ML library for it.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Sequence

from .cascade_labels import Call, call_failed, goal_core

OPS = ("click", "type", "key", "menu", "select_option", "select", "context_menu", "adjust", "drag", "click_at", "focus",
       "set_checked", "scroll", "read_text", "replace_text", "wait", "snapshot", "back", "hover", "fill")
TOOLS = ("act", "find", "snapshot", "read_rows", "open", "ocr")
GOAL_VERBS = {
    "save": r"\bsav(e|ed|ing)\b", "rename": r"\brenam", "create": r"\b(creat|new|make)\b", "add": r"\b(add|append|insert)\b",
    "delete": r"\b(delet|remov|clear)\b", "copy": r"\b(cop(y|ies)|duplicat|paste)\b", "move": r"\bmov(e|ing)\b",
    "export": r"\bexport", "replace": r"\breplac", "set": r"\b(set|change|enable|disable|turn|switch|move the|adjust)\b",
    "select": r"\bselect", "open": r"\b(open|show|navigate|go to|display|view)\b", "find": r"\b(find|search|look)\b",
    "value": r"\b(report|answer|return|how many|how much|what|which|count|list|name the|total|sum)\b|\?",
    "type_text": r"\b(type|write|enter|exactly|text)\b",
}
QUOTED = re.compile(r"\"([^\"]{2,80})\"|“([^”]{2,80})”|'([^']{2,80})'|`([^`]{2,80})`")
FILE = re.compile(r"\b[\w.-]+\.(?:txt|md|rtf|csv|png|jpg|pdf|odt|docx|xlsx|json|log|ini|zip|dat)\b", re.I)
NUM = re.compile(r"(?<![\w.])\d[\d,.:]*\d|\b\d\b")
TITLE = re.compile(r"\b([A-Z][\w'’-]+(?:\s+[A-Z0-9][\w'’-]*)+)")
EXACT = re.compile(r"\b(?:with exactly|exactly|named|titled|called|to read|containing)\s+(.+?)(?:\s+(?:and|then)\s|[.,;]\s|$)")
SAVE_CHORD = re.compile(r"^(CMD|CTRL)\+(SHIFT\+)?S$", re.I)


def goal_entities(goal: str) -> list[str]:
    g = goal_core(goal)
    out = [next(x for x in m.groups() if x) for m in QUOTED.finditer(g)]
    out += FILE.findall(g)
    out += [m.group(1).strip() for m in EXACT.finditer(g)]
    out += [m.group(1) for m in TITLE.finditer(g) if not m.group(1).startswith(("In ", "The ", "Use ", "Open "))]
    out += [n for n in NUM.findall(g)]
    seen, uniq = set(), []
    for e in out:
        e = e.strip(" .,:;")
        if len(e) >= 1 and e.lower() not in seen:
            seen.add(e.lower())
            uniq.append(e)
    return uniq[:12]


def _ops(args: dict[str, Any]) -> list[dict[str, Any]]:
    acts = args.get("actions") if isinstance(args.get("actions"), list) else [args.get("action")] if isinstance(args.get("action"), dict) else []
    return [a for a in acts if isinstance(a, dict)]


def _data(text: str) -> dict[str, Any]:
    try:
        rec = json.loads(text or "")
    except (json.JSONDecodeError, TypeError):
        return {}
    d = rec.get("data") if isinstance(rec, dict) else None
    return d if isinstance(d, dict) else {}


def _norm(s: str) -> str:
    return " ".join(str(s).lower().split())


def features(goal: str, history: Sequence[Call], platform: str) -> dict[str, float]:
    f: dict[str, float] = {f"plat_{platform}": 1.0}
    g = goal_core(goal)
    gl = g.lower()
    for name, pat in GOAL_VERBS.items():
        if re.search(pat, gl):
            f[f"goal_{name}"] = 1.0
    ents = goal_entities(goal)
    f["goal_entities"] = float(len(ents))
    n = len(history)
    f["calls"] = float(min(n, 30))
    if not history:
        f["no_calls"] = 1.0
        return f
    last = history[-1]
    f[f"last_{last.tool}"] = 1.0
    if call_failed(last):
        f["last_failed"] = 1.0
    acts = [c for c in history if c.tool == "act" and not call_failed(c)]
    f["acts"] = float(min(len(acts), 20))
    f["reads"] = float(sum(c.tool in ("find", "read_rows", "ocr") for c in history))
    f["snapshots"] = float(sum(c.tool == "snapshot" for c in history))
    f["errors"] = float(sum(call_failed(c) for c in history))
    ops = _ops(last.args)
    f["last_steps"] = float(len(ops))
    typed = []
    for o in ops:
        op = str(o.get("op") or "")
        if op in OPS:
            f[f"op_{op}"] = 1.0
        chord = str(o.get("chord") or o.get("key") or "")
        if chord:
            if SAVE_CHORD.match(chord):
                f["op_save_chord"] = 1.0
            elif chord.upper() in ("ENTER", "RETURN"):
                f["op_enter"] = 1.0
            elif chord.upper() in ("ESCAPE", "ESC"):
                f["op_escape"] = 1.0
            else:
                f["op_other_chord"] = 1.0
        if o.get("submit"):
            f["op_submit"] = 1.0
        if isinstance(o.get("text"), str):
            typed.append(o["text"])
        path = o.get("path")
        if isinstance(path, list) and any("save" in _norm(p) for p in path):
            f["op_menu_save"] = 1.0
        if isinstance(o.get("path"), list) and any("export" in _norm(p) for p in path):
            f["op_menu_export"] = 1.0
        values = o.get("values") or ([o.get("value")] if o.get("value") is not None else [])
        typed += [str(v) for v in values if v is not None]
    # did any earlier act save?
    if any(any(SAVE_CHORD.match(str(o.get("chord") or "")) for o in _ops(c.args)) for c in acts[:-1] if c is not last):
        f["saved_before"] = 1.0
    text = last.text or ""
    tl = text.lower()
    data = _data(text)
    status = str(data.get("status") or "")
    if status:
        f[f"status_{status}"] = 1.0
    for key, pat in (("doc_unedited", '"document_edited":false'), ("doc_edited", '"document_edited":true'),
                     ("edited_removed", '"label":"edited"'), ("title_changed", "title changed"), ("url_changed", "url changed"),
                     ("no_change", "no record changes observed"), ("same_revision", "same revision content"),
                     ("dialog", '"dialog"'), ("sheet", "sheet"), ("no_progress", "no_progress"), ("page_replaced", "page_replaced"),
                     ("element_added", "element_added"), ("element_removed", "element_removed"), ("renamed", "document_renamed"),
                     ("readback", '"readback"'), ("first_rows", "first_rows"), ("matched", '"matched"'), ("rows", '"rows"'),
                     ("unsaved", "unsaved"), ("save_prompt", "do you want to save"), ("selected_true", '"selected":true'),
                     ("checked_true", '"checked":true'), ("error_word", '"error"')):
        if pat in tl:
            f[f"r_{key}"] = 1.0
    f["r_len"] = min(len(text), 20000) / 20000
    matches = data.get("matches")
    if isinstance(matches, list):
        f["find_matches"] = float(min(len(matches), 10))
        if matches and isinstance(matches[0], dict):
            f["find_top_score"] = float(matches[0].get("score") or 0) / 100
    rc = data.get("row_count")
    if isinstance(rc, int):
        f["row_count"] = float(min(rc, 50))
        f["row_count_zero"] = float(rc == 0)
    cov = data.get("coverage")
    if isinstance(cov, dict) and cov.get("complete") is True:
        f["coverage_complete"] = 1.0
    rb = data.get("readback") if isinstance(data.get("readback"), dict) else {}
    rbv = _norm(rb.get("value", "")) if rb else ""
    # goal strings in the latest receipt, in typed text, in the readback, and new in this receipt
    if ents:
        lr = _norm(text)
        prev = _norm(" ".join(c.text or "" for c in history[:-1]))
        ty = _norm(" ".join(typed))
        hit = [e for e in ents if _norm(e) in lr]
        f["ent_in_latest"] = len(hit) / len(ents)
        f["ent_new_in_latest"] = sum(1 for e in hit if _norm(e) not in prev) / len(ents)
        f["ent_in_typed"] = sum(1 for e in ents if ty and _norm(e) in ty) / len(ents)
        f["ent_in_readback"] = sum(1 for e in ents if rbv and _norm(e) in rbv) / len(ents)
        title = _norm(str(data.get("title") or ""))
        f["ent_in_title"] = sum(1 for e in ents if title and _norm(e) in title) / len(ents)
    # cross terms the trees would otherwise need depth for
    if f.get("goal_save") and f.get("op_save_chord"):
        f["x_goal_save_and_saved_now"] = 1.0
    if f.get("goal_save") and not (f.get("op_save_chord") or f.get("saved_before") or f.get("op_menu_save")):
        f["x_goal_save_not_saved"] = 1.0
    if f.get("goal_value") and last.tool in ("find", "read_rows", "ocr"):
        f["x_value_goal_after_read"] = 1.0
    if f.get("goal_open") and f.get("r_url_changed"):
        f["x_open_goal_url_changed"] = 1.0
    return f


# ---------------------------------------------------------------- tree ensemble (exported from scikit-learn)


class TreeScorer:
    """Gradient-boosted trees stored as JSON: {"names": [...], "init": float, "lr": float, "trees": [{"f","t","l","r","v"}],
    "labels": ["no","yes"], "kind": "binary"}. ``scores`` takes the state's features."""

    labels: tuple[str, ...] = ("no", "yes")

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        m = json.loads(Path(path).read_text())
        self.names = m["names"]
        self.index = {n: i for i, n in enumerate(self.names)}
        self.init = float(m["init"])
        self.lr = float(m["lr"])
        self.trees = m["trees"]
        self.labels = tuple(m.get("labels", ("no", "yes")))

    def margin(self, feats: dict[str, float]) -> float:
        x = [0.0] * len(self.names)
        for k, v in feats.items():
            i = self.index.get(k)
            if i is not None:
                x[i] = v
        total = self.init
        for t in self.trees:
            node = 0
            while t["l"][node] != -1:
                node = t["l"][node] if x[t["f"][node]] <= t["t"][node] else t["r"][node]
            total += self.lr * t["v"][node]
        return total

    def prob(self, feats: dict[str, float]) -> float:
        return 1.0 / (1.0 + math.exp(-self.margin(feats)))


class FeatureVerifier:
    """The tree verifier over :func:`features`, optionally stacked on an encoder's p(yes) (feature ``encoder_p_yes``).
    ``path`` is a trainer directory (``final/`` and ``fold<k>/`` with ``heldout.json``) or one ``model.json`` file;
    :meth:`bind` picks the fold that held out the goal, for the trees and the encoder alike."""

    labels = ("no", "yes")

    def __init__(self, path: str | Path, encoder: Any = None) -> None:
        self.path = str(path)
        self.encoder = encoder
        root = Path(path).expanduser()
        self._single = root.is_file()
        self._goals: dict[str, str] = {}
        if not self._single:
            for d in sorted(root.glob("fold*")):
                held = d / "heldout.json"
                if (d / "model.json").exists() and held.exists():
                    for g in json.loads(held.read_text()).get("goals", []):
                        self._goals[g] = d.name
        self._models: dict[str, TreeScorer] = {}
        self.active = "final"

    def _model(self) -> TreeScorer:
        key = "single" if self._single else self.active
        if key not in self._models:
            root = Path(self.path).expanduser()
            self._models[key] = TreeScorer(root if self._single else root / self.active / "model.json")
        return self._models[key]

    def bind(self, goal: str) -> str:
        self.active = self._goals.get(goal_core(goal), "final")
        if self.encoder is not None and hasattr(self.encoder, "bind"):
            self.encoder.bind(goal)
        return self.active

    def scores_state(self, platform: str, goal: str, history: Sequence[Call], state_text: str) -> dict[str, float]:
        feats = features(goal, history, platform)
        if self.encoder is not None:
            feats["encoder_p_yes"] = float(self.encoder.scores(platform, state_text).get("yes", 0.0))
        p = self._model().prob(feats)
        return {"no": 1.0 - p, "yes": p}

    def scores(self, platform: str, state_text: str) -> dict[str, float]:  # pragma: no cover - needs the state
        raise TypeError("FeatureVerifier needs the goal and calls: use scores_state")
