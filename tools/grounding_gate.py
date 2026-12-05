"""Offline grounding gate: shared-control ranking policies, fresh WebArena dev data, metrics and latency."""

from __future__ import annotations

import argparse
import dataclasses
import gzip
import hashlib
import json
import math
import re
import resource
import statistics
import subprocess
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence
from urllib.parse import urlparse

import numpy as np
from rank_bm25 import BM25Okapi

from grounder.baselines import bm25 as bm25_baseline
from grounder.baselines.exact import match_tier
from grounder.baselines.exact import rank_elements as exact_rank_elements
from grounder.data.pages import load_examples, load_page, page_paths, write_page
from grounder.features import content_tokens, query_tokens
from grounder.ranking import Ranked
from grounder.records import Element, Example, Page, clean_text, format_query

REPO = Path(__file__).resolve().parent.parent
ETTIN_DIR = REPO / "runs/ettin/e17"
GROUNDING_DIR = REPO / "runs/grounding"
MODEL_BATCH = 32
RERANK_K = 50
BOOTSTRAP_ROUNDS = 10_000
BOOTSTRAP_SEED = 0

ACTION_CALLS = {"click", "type", "fill", "browser_click", "browser_type", "browser_fill_form", "browser_select_option"}
NAVIGATION_ERROR = "Execution context was destroyed"


@dataclass
class Candidate:
    """The common control representation used for DOM and AX candidates."""

    id: int
    role: str
    label: str
    context: str
    state: str
    action: str
    href: str = ""
    enabled: bool = True
    element: Element | None = field(default=None, repr=False, compare=False)


@dataclass
class GroundingExample:
    id: str
    page_id: str
    query: str
    kind: str = "plain"
    mode: str = "do"
    history: list[str] = field(default_factory=list)
    target_id: int | None = None
    equiv_ids: list[int] = field(default_factory=list)
    remove_ids: list[int] = field(default_factory=list)
    family: str = ""
    platform: str = ""
    agent_written: bool = False
    unmappable: bool = False
    target_label: str = ""
    ambiguous_label: bool | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def formatted_query(self) -> str:
        return format_query(self.mode, self.query, self.history)  # type: ignore[arg-type]

    @property
    def positives(self) -> set[int]:
        if self.kind == "null" or self.unmappable:
            return set()
        return set(self.equiv_ids) | ({self.target_id} if self.target_id is not None else set())


@dataclass
class Dataset:
    name: str
    platform: str
    examples: list[GroundingExample]
    pages: dict[str, Page]
    provenance: str = ""
    unmappable: int = 0
    capture_errors: int = 0


@dataclass
class TargetSpec:
    action: str
    label: str = ""
    role: str = ""
    href: str = ""
    context: str = ""
    element_id: int | None = None
    ref: str = ""
    value: str = ""


@dataclass
class TraceAction:
    run: str
    task_id: str
    site: str
    family: str
    server_n: int
    target_index: int
    action: str
    args: dict[str, Any]
    pre_url: str
    post_url: str
    result: str
    navigation_error: bool
    subgoal: str
    subgoal_source: str
    target: TargetSpec

    @property
    def key(self) -> str:
        raw = f"{self.run}|{self.server_n}|{self.target_index}|{self.target.element_id}|{self.target.ref}"
        return hashlib.sha1(raw.encode()).hexdigest()[:16]


def state_text(el: Element) -> str:
    parts = [] if el.enabled else ["disabled"]
    if el.checked is not None:
        parts.append("mixed" if el.checked == "mixed" else ("checked" if el.checked else "unchecked"))
    if el.selected is not None:
        parts.append("selected" if el.selected else "unselected")
    if el.expanded is not None:
        parts.append("expanded" if el.expanded else "collapsed")
    if el.value:
        parts.append(f"value {clean_text(str(el.value), 40)}")
    return " ".join(parts)


def action_text(el: Element) -> str:
    if el.tag == "select" or el.role == "combobox":
        return "select"
    if el.role in {"textbox", "searchbox"}:
        return "type"
    if el.role in {"checkbox", "radio", "switch"}:
        return "toggle"
    return "click"


def row_contexts(page: Page) -> dict[int, str]:
    out: dict[int, str] = {}
    for collection in page.collections:
        for row in collection.rows:
            cells = []
            columns = {c.get("id", ""): c.get("label", "") for c in collection.columns}
            for cell in row.cells:
                label = columns.get(cell.column, cell.column)
                text = clean_text(cell.text, 80)
                cells.append(f"{label} {text}" if label and label not in text else text)
            row_text = clean_text(" | ".join(x for x in [collection.label, *cells] if x), 240)
            if not row_text:
                continue
            refs = set(row.actions) | {c.ref for c in row.cells if c.ref is not None}
            for ref in refs:
                if ref is not None and row_text not in out.get(ref, ""):
                    out[ref] = clean_text(f"{out.get(ref, '')} {row_text}", 300)
    return out


def candidates_from_page(page: Page) -> list[Candidate]:
    rows = row_contexts(page)
    out = []
    for el in page.elements:
        context = clean_text(f"{el.context} {rows.get(el.id, '')}", 300)
        out.append(Candidate(el.id, el.role, el.text, context, state_text(el), action_text(el), el.href, el.enabled, el))
    return out


def candidate_element(candidate: Candidate) -> Element:
    if candidate.element is not None:
        return dataclasses.replace(candidate.element, text=candidate.label, context=candidate.context,
                                   href=candidate.href, enabled=candidate.enabled)
    return Element(candidate.id, candidate.role, candidate.label, candidate.context, href=candidate.href,
                   enabled=candidate.enabled)


def candidates_elements(candidates: Sequence[Candidate]) -> list[Element]:
    return [candidate_element(c) for c in candidates]


def candidate_passage(candidate: Candidate) -> str:
    return f"{candidate.role} | {candidate.label} | {candidate.context}"


def normalized_label(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").casefold()
    chars = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat in {"So", "Sk", "Co"}:
            chars.append(" ")
        elif ch.isalnum():
            chars.append(ch)
        else:
            chars.append(" ")
    return re.sub(r"\s+", " ", "".join(chars)).strip()


def bm25_scores(query: str, texts: Sequence[str]) -> np.ndarray:
    q_tokens = sorted(query_tokens(query))
    docs = [sorted(content_tokens(t)) for t in texts]
    if not texts or not q_tokens or not any(docs):
        return np.zeros(len(texts))
    return np.asarray(BM25Okapi(docs).get_scores(q_tokens), dtype=float)


def ranked_from_indices(candidates: Sequence[Candidate], indices: Sequence[int], scores: Sequence[float]) -> Ranked:
    return Ranked([candidates[i].id for i in indices], [float(scores[k]) for k in range(len(indices))], 0.0)


def rank_exact(query: str, candidates: Sequence[Candidate]) -> Ranked:
    return exact_rank_elements(query, candidates_elements(candidates))


def rank_bm25(query: str, candidates: Sequence[Candidate]) -> Ranked:
    return bm25_baseline.rank_elements(query, candidates_elements(candidates))


ROLE_WORDS: dict[str, tuple[str, ...]] = {
    "button": ("button",),
    "link": ("link",),
    "checkbox": ("checkbox", "check box"),
    "radio": ("radio", "radio button"),
    "switch": ("switch", "toggle"),
    "combobox": ("combobox", "dropdown", "drop down", "select", "menu"),
    "textbox": ("textbox", "text box", "field", "input", "box"),
    "searchbox": ("searchbox", "search box"),
    "tab": ("tab",),
    "menuitem": ("menu item", "menuitem"),
    "slider": ("slider",),
}


def explicit_roles(query: str) -> set[str]:
    text = f" {normalized_label(query)} "
    roles = set()
    for role, words in ROLE_WORDS.items():
        if any(f" {normalized_label(w)} " in text for w in words):
            roles.add(role)
    if "searchbox" in roles:
        roles.discard("textbox")
    return roles


def role_matches(query: str, candidate: Candidate) -> bool:
    roles = explicit_roles(query)
    if not roles:
        return False
    if candidate.role in roles:
        return True
    return candidate.role == "searchbox" and "textbox" in roles


def rank_rules(query: str, candidates: Sequence[Candidate]) -> Ranked:
    """Exact labels, then explicit-role agreement, then parent/row-context BM25, then label BM25."""
    q_tokens = query_tokens(query)
    tiers = [match_tier(q_tokens, c.label) for c in candidates]
    roles = [role_matches(query, c) for c in candidates]
    context_scores = bm25_scores(query, [c.context for c in candidates])
    label_scores = bm25_scores(query, [c.label for c in candidates])
    order = sorted(
        range(len(candidates)),
        key=lambda i: (-tiers[i], not roles[i], -context_scores[i], -label_scores[i], i),
    )
    scores = [tiers[i] * 10_000 + float(roles[i]) * 1_000 + context_scores[i] * 20 + label_scores[i] for i in order]
    return Ranked([candidates[i].id for i in order], scores, 0.0)


def unique_exact_match(query: str, candidates: Sequence[Candidate]) -> int | None:
    q_tokens = query_tokens(query)
    matches = [i for i, c in enumerate(candidates) if match_tier(q_tokens, c.label) == 2]
    return matches[0] if len(matches) == 1 else None


def bypass_rank(query: str, candidates: Sequence[Candidate], hit_index: int) -> Ranked:
    lexical = rank_exact(query, candidates)
    rest = [eid for eid in lexical.ids if eid != candidates[hit_index].id]
    ids = [candidates[hit_index].id, *rest]
    return Ranked(ids, [float(len(ids) - i) for i in range(len(ids))], 0.0)


class TorchCrossEncoder:
    def __init__(self, model_dir: str | Path, quantized: bool = False, threads: int = 1) -> None:
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        torch.backends.quantized.engine = "qnnpack"
        torch.set_num_threads(threads)
        self.device = torch.device("cpu")
        self.threads = threads
        self.quantized = quantized
        self.tokenizer = AutoTokenizer.from_pretrained(str(model_dir))
        model = AutoModelForSequenceClassification.from_pretrained(str(model_dir), num_labels=1).eval()
        if quantized:
            model = torch.ao.quantization.quantize_dynamic(model, {torch.nn.Linear}, dtype=torch.qint8).eval()
        self.model = model.to(self.device)

    def score_pairs(self, pairs: Sequence[tuple[str, str]], batch_size: int = MODEL_BATCH) -> np.ndarray:
        import torch

        if not pairs:
            return np.array([], dtype=float)
        torch.set_num_threads(self.threads)
        encoded = self.tokenizer(
            [q for q, _ in pairs], [p for _, p in pairs], truncation=True, max_length=128, padding=False
        )
        order = sorted(range(len(pairs)), key=lambda i: len(encoded["input_ids"][i]))
        scores = np.zeros(len(pairs), dtype=float)
        with torch.inference_mode():
            for start in range(0, len(order), batch_size):
                part = order[start : start + batch_size]
                batch = self.tokenizer.pad(
                    {k: [v[i] for i in part] for k, v in encoded.items()}, padding=True, return_tensors="pt"
                ).to(self.device)
                logits = self.model(**batch).logits.squeeze(-1).float().cpu().numpy()
                for pos, original in enumerate(part):
                    scores[original] = float(logits[pos])
        return scores


class OnnxCrossEncoder:
    def __init__(self, onnx_path: str | Path, tokenizer_dir: str | Path, threads: int = 1) -> None:
        import onnxruntime as ort
        from transformers import AutoTokenizer

        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(onnx_path), sess_options=options, providers=["CPUExecutionProvider"])
        self.tokenizer = AutoTokenizer.from_pretrained(str(tokenizer_dir))
        self.threads = threads

    def score_pairs(self, pairs: Sequence[tuple[str, str]], batch_size: int = MODEL_BATCH) -> np.ndarray:
        if not pairs:
            return np.array([], dtype=float)
        encoded = self.tokenizer(
            [q for q, _ in pairs], [p for _, p in pairs], truncation=True, max_length=128, padding=False
        )
        order = sorted(range(len(pairs)), key=lambda i: len(encoded["input_ids"][i]))
        scores = np.zeros(len(pairs), dtype=float)
        for start in range(0, len(order), batch_size):
            part = order[start : start + batch_size]
            batch = self.tokenizer.pad(
                {k: [v[i] for i in part] for k, v in encoded.items()}, padding=True, return_tensors="np"
            )
            logits = self.session.run(
                None, {"input_ids": batch["input_ids"].astype(np.int64), "attention_mask": batch["attention_mask"].astype(np.int64)}
            )[0].reshape(-1)
            for pos, original in enumerate(part):
                scores[original] = float(logits[pos])
        return scores


def model_query(example: GroundingExample) -> str:
    done = f" | done: {'; '.join(example.history)}" if example.history else ""
    return f"{example.query}{done}"


def model_rank(
    example: GroundingExample,
    candidates: Sequence[Candidate],
    scorer,
    prefilter: int | None = None,
    scorer_missing_error: type[Exception] | None = None,
) -> tuple[Ranked, bool]:
    del scorer_missing_error
    hit = unique_exact_match(example.formatted_query, candidates)
    if hit is not None:
        return bypass_rank(example.formatted_query, candidates, hit), True
    if not candidates:
        return Ranked([], [], 0.0), False
    if prefilter is None:
        pre = Ranked([c.id for c in candidates], [0.0 for _ in candidates], 0.0)
        selected_ids = [c.id for c in candidates]
    else:
        pre = rank_bm25(example.formatted_query, candidates)
        selected_ids = list(pre.ids[:prefilter])
    selected_positions = {c.id: i for i, c in enumerate(candidates)}
    selected = [selected_positions[i] for i in selected_ids if i in selected_positions]
    pairs = [(model_query(example), candidate_passage(candidates[i])) for i in selected]
    scores = scorer.score_pairs(pairs) if pairs else np.array([])
    model_order = sorted(range(len(selected)), key=lambda k: (-scores[k], selected[k]))
    ordered_selected = [selected[k] for k in model_order]
    selected_set = set(ordered_selected)
    rest_positions = [selected_positions[i] for i in pre.ids if i in selected_positions and selected_positions[i] not in selected_set]
    order = [*ordered_selected, *rest_positions]
    values = [float(len(order) - i) for i in range(len(order))]
    return Ranked([candidates[i].id for i in order], values, 0.0), False


def examples_candidates(dataset: Dataset, example: GroundingExample) -> list[Candidate]:
    page = dataset.pages.get(example.page_id)
    if page is None:
        return []
    removed = set(example.remove_ids)
    return [c for c in candidates_from_page(page) if c.id not in removed]


def first_hit(ranked: Ranked, positives: set[int]) -> int | None:
    return next((i + 1 for i, eid in enumerate(ranked.ids) if eid in positives), None)


def zero_overlap(query: str, target_label: str) -> bool:
    return not bool(query_tokens(query) & content_tokens(target_label))


def label_ambiguity(candidates: Sequence[Candidate], target_label: str) -> bool | None:
    label = normalized_label(target_label)
    if not label:
        return None
    count = sum(normalized_label(c.label) == label for c in candidates)
    if count == 0:
        return None
    return count > 1


def per_example_rows(dataset: Dataset, rankings: dict[str, list[Ranked]]) -> dict[str, list[dict[str, Any]]]:
    out = {}
    for policy, ranked_list in rankings.items():
        rows = []
        for ex, ranked in zip(dataset.examples, ranked_list, strict=True):
            candidates = examples_candidates(dataset, ex)
            rank = first_hit(ranked, ex.positives)
            target_label = ex.target_label
            if not target_label and ex.target_id is not None:
                target = next((c for c in candidates if c.id == ex.target_id), None)
                target_label = target.label if target else ""
            rows.append({
                "id": ex.id,
                "family": ex.family or ex.page_id,
                "rank": rank,
                "top1": rank == 1,
                "top3": rank is not None and rank <= 3,
                "unmappable": ex.unmappable,
                "absent": ex.kind == "null",
                "zero_overlap": zero_overlap(ex.query, target_label) if target_label else None,
                "ambiguous_label": ex.ambiguous_label
                if ex.ambiguous_label is not None else label_ambiguity(candidates, target_label),
                "false_positive": bool(ranked.ids) if ex.kind == "null" else False,
            })
        out[policy] = rows
    return out


def summarize_rows(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    scored = [r for r in rows if not r["absent"]]
    valid_n = len(scored)
    top1 = sum(bool(r["top1"]) for r in scored) / max(1, valid_n)
    top3 = sum(bool(r["top3"]) for r in scored) / max(1, valid_n)
    result: dict[str, Any] = {
        "n": n,
        "valid_n": valid_n,
        "top1": top1,
        "top3": top3,
        "target_available": 1 - (sum(bool(r["unmappable"]) for r in rows) / max(1, n)),
        "unmappable": sum(bool(r["unmappable"]) for r in rows),
    }
    for key, positive in (("zero_overlap", True), ("shared_overlap", False)):
        part = [r for r in scored if r["zero_overlap"] is positive]
        result[key] = {"n": len(part), "top1": sum(bool(r["top1"]) for r in part) / max(1, len(part)),
                       "top3": sum(bool(r["top3"]) for r in part) / max(1, len(part))}
    for key, positive in (("ambiguous_label", True), ("unique_label", False)):
        part = [r for r in scored if r["ambiguous_label"] is positive]
        result[key] = {"n": len(part), "top1": sum(bool(r["top1"]) for r in part) / max(1, len(part)),
                       "top3": sum(bool(r["top3"]) for r in part) / max(1, len(part))}
    absent = [r for r in rows if r["absent"]]
    result["absent"] = {
        "n": len(absent),
        "top1_false_positive": sum(bool(r["false_positive"]) for r in absent[:]) / max(1, len(absent)),
        "abstention_available": False,
        "abstained": 0,
    }
    return result


def clustered_paired_bootstrap(
    model_rows: Sequence[dict[str, Any]], baseline_rows: Sequence[dict[str, Any]], metric: str = "top3",
    rounds: int = BOOTSTRAP_ROUNDS, seed: int = BOOTSTRAP_SEED,
) -> dict[str, float | int]:
    clusters: dict[str, list[tuple[bool, bool]]] = defaultdict(list)
    for m, b in zip(model_rows, baseline_rows, strict=True):
        if m.get("absent"):
            continue
        clusters[m["family"] or m["id"]].append((bool(m[metric]), bool(b[metric])))
    keys = sorted(clusters)
    if not keys:
        return {"rounds": rounds, "seed": seed, "clusters": 0, "delta": 0.0, "ci_low": 0.0, "ci_high": 0.0}
    rng = np.random.default_rng(seed)
    deltas = np.empty(rounds)
    totals = []
    for key in keys:
        rows = clusters[key]
        totals.append((sum(m for m, _ in rows), sum(b for _, b in rows), len(rows)))
    for round_index in range(rounds):
        picks = rng.integers(0, len(keys), len(keys))
        mh = bh = count = 0
        for pick in picks:
            m, b, n = totals[pick]
            mh += m
            bh += b
            count += n
        deltas[round_index] = mh / count - bh / count
    m_all = sum(m for m, _, _ in totals)
    b_all = sum(b for _, b, _ in totals)
    n_all = sum(n for _, _, n in totals)
    return {
        "rounds": rounds,
        "seed": seed,
        "clusters": len(keys),
        "delta": m_all / n_all - b_all / n_all,
        "ci_low": float(np.percentile(deltas, 2.5)),
        "ci_high": float(np.percentile(deltas, 97.5)),
    }


def evaluate_rankings(dataset: Dataset, rankings: dict[str, list[Ranked]], baseline: str = "rules-strongest") -> dict[str, Any]:
    rows = per_example_rows(dataset, rankings)
    policies = {name: summarize_rows(rs) for name, rs in rows.items()}
    intervals = {}
    if baseline in rows:
        for name, rs in rows.items():
            if name == baseline or not name.startswith("ettin"):
                continue
            intervals[name] = {
                "top3": clustered_paired_bootstrap(rs, rows[baseline], "top3"),
                "top1": clustered_paired_bootstrap(rs, rows[baseline], "top1"),
            }
    return {"dataset": dataset.name, "platform": dataset.platform, "policies": policies,
            "intervals_vs_rules": intervals, "provenance": dataset.provenance,
            "unmappable": dataset.unmappable, "capture_errors": dataset.capture_errors}


def load_selected_pages(dirs: Sequence[str | Path], page_ids: Iterable[str]) -> dict[str, Page]:
    wanted = set(page_ids)
    paths: dict[str, Path] = {}
    for directory in dirs:
        for path in page_paths(directory):
            if path.name.endswith(".json.gz"):
                paths.setdefault(path.name[:-len(".json.gz")], path)
    missing = sorted(wanted - set(paths))
    if missing:
        raise FileNotFoundError(f"missing {len(missing)} page files, first: {missing[:5]}")
    return {pid: load_page(paths[pid]) for pid in sorted(wanted)}


def regression_examples(raw: Sequence[Example], name: str, platform: str) -> list[GroundingExample]:
    out = []
    for i, ex in enumerate(raw):
        family = ex.source or ex.page_id.rsplit("-", 1)[0]
        out.append(GroundingExample(
            id=f"{name}-{i}", page_id=ex.page_id, query=ex.query, kind=ex.kind, mode=ex.mode,
            history=list(ex.history), target_id=ex.target_id, equiv_ids=list(ex.equiv_ids),
            remove_ids=list(ex.equiv_ids) + ([ex.target_id] if ex.target_id is not None else []) if ex.kind == "null" else [],
            family=family, platform=platform,
        ))
    return out


def load_regression_dataset(name: str, root: Path = REPO) -> Dataset:
    specs = {
        "guirilla-regression": (
            ["data/guirilla/pages/test"], "data/guirilla/examples/test_unseen_apps.jsonl", "native",
            "GUIrilla unseen-app regression set (previously inspected)",
        ),
        "heldout-regression": (
            ["data/heldout/pages/test"], "data/heldout/select.jsonl", "web",
            "web held-out regression set (previously inspected)",
        ),
        "mac-regression": (
            ["data/nextstep/pages_mac_test_v2"], "data/nextstep/mac_test_v2.jsonl", "mac",
            "Mac goal regression set (previously inspected)",
        ),
    }
    page_dirs, examples_file, platform, provenance = specs[name]
    raw = load_examples(root / examples_file)
    pages = load_selected_pages([root / d for d in page_dirs], [ex.page_id for ex in raw])
    examples = regression_examples(raw, name, platform)
    for example in examples:
        if example.family == example.page_id.rsplit("-", 1)[0] and example.page_id in pages:
            example.family = pages[example.page_id].site or example.family
    return Dataset(name, platform, examples, pages, provenance)


def canonical_tool_name(name: str) -> str:
    return name.removeprefix("mcp__ui__")


def parse_agent_calls(path: str | Path) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    last_text: tuple[int, str] | None = None
    last_query: tuple[int, str, str] | None = None
    order = 0

    def note_tool_text(name: str, args: dict[str, Any]) -> None:
        nonlocal last_query, order
        if name in {"observe", "find", "read"}:
            text = str(args.get("goal") or args.get("query") or "").strip()
            if text:
                order += 1
                last_query = (order, text, name)

    def add_call(name: str, args: dict[str, Any]) -> None:
        nonlocal order
        order += 1
        candidates = []
        if last_text:
            candidates.append((last_text[0], last_text[1], "reasoning"))
        if last_query:
            candidates.append((last_query[0], last_query[1], f"{last_query[2]}_query"))
        _, subgoal, source = max(candidates, default=(0, "", "none"), key=lambda x: x[0])
        calls.append({"name": name, "args": args, "subgoal": subgoal, "subgoal_source": source})
        note_tool_text(name, args)

    for line in open(path, encoding="utf-8"):
        if not line.strip():
            continue
        event = json.loads(line)
        if event.get("type") == "assistant":
            for content in (event.get("message") or {}).get("content") or []:
                if not isinstance(content, dict):
                    continue
                if content.get("type") in {"text", "thinking"}:
                    text = str(content.get("text") or content.get("thinking") or "").strip()
                    if text:
                        order += 1
                        last_text = (order, text)
                elif content.get("type") == "tool_use" and str(content.get("name", "")).startswith("mcp__ui__"):
                    add_call(canonical_tool_name(str(content.get("name"))), dict(content.get("input") or {}))
        elif event.get("type") == "item.completed":
            item = event.get("item") or {}
            if item.get("type") == "agent_message" and str(item.get("text", "")).strip():
                order += 1
                last_text = (order, str(item["text"]).strip())
        elif event.get("type") == "item.started":
            item = event.get("item") or {}
            if item.get("type") == "mcp_tool_call":
                add_call(str(item.get("tool") or ""), dict(item.get("arguments") or {}))
    return calls


def parse_result_url(result: str) -> str:
    match = re.search(r"^url: (\S+)", result, re.M) or re.search(r"^- Page URL: (\S+)", result, re.M)
    return match.group(1) if match else ""


def parse_digest_elements(result: str) -> dict[int, dict[str, str]]:
    elements = {}
    pattern = re.compile(r"^(\d+)\|([^|]*)\|([^|]*)\|(.*)$")
    for line in result.splitlines():
        match = pattern.match(line.strip())
        if not match:
            continue
        context = re.sub(r"\|score=[^|]+$", "", match.group(4))
        elements[int(match.group(1))] = {"role": match.group(2), "label": match.group(3), "context": context}
    return elements


def parse_snapshot_refs(result: str) -> dict[str, dict[str, str]]:
    refs: dict[str, dict[str, str]] = {}
    lines = result.splitlines()
    control = re.compile(r"^\s*-\s+([a-zA-Z]+)(?:\s+\"([^\"]*)\")?[^\n]*\[ref=([^\]\s]+)\]")
    for index, line in enumerate(lines):
        match = control.search(line)
        if not match:
            continue
        role, label, ref = match.group(1), match.group(2) or "", match.group(3)
        href = ""
        indent = len(line) - len(line.lstrip())
        for follow in lines[index + 1 : index + 5]:
            follow_indent = len(follow) - len(follow.lstrip())
            if follow.strip().startswith("- ") and follow_indent <= indent:
                break
            url = re.search(r"-\s+/url:\s*\"?([^\"\s]+)\"?", follow)
            if url:
                href = url.group(1)
                break
        refs[ref] = {"role": role, "label": label, "href": href, "context": ""}
    return refs


def parse_click_result(result: str) -> tuple[str, str]:
    match = re.match(r"clicked\s+(\S+)\s+'([^']*)'", result)
    if match:
        return match.group(1), match.group(2)
    match = re.match(r"typed into\s+(\S+)\s+'([^']*)'", result)
    if match:
        return match.group(1), match.group(2)
    return "", ""


def document_navigation_urls(har_path: str | Path) -> list[str]:
    try:
        har = json.load(open(har_path, encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    urls = []
    for entry in har.get("log", {}).get("entries", []):
        headers = {h.get("name", "").lower(): h.get("value", "") for h in entry.get("request", {}).get("headers", [])}
        if headers.get("sec-fetch-dest") == "document" and entry.get("response", {}).get("status") != 302:
            url = entry.get("request", {}).get("url", "")
            if url and (not urls or urls[-1] != url):
                urls.append(url)
    return urls


def resolve_clipped_url(url: str, navigations: Sequence[str]) -> str:
    """Recover a full URL when the digest's fixed-width `url:` line ends in the clipping ellipsis."""
    if not url.endswith("…"):
        return url
    prefix = url[:-1]
    matches = [candidate for candidate in navigations if candidate.startswith(prefix)]
    return matches[0] if len(matches) == 1 else url


def target_specs_for_call(call: dict[str, Any], prior_result: str) -> list[TargetSpec]:
    name = call.get("name")
    args = call.get("args") or {}
    result = call.get("result") or ""
    digest = parse_digest_elements(prior_result)
    snapshot = parse_snapshot_refs(prior_result)
    specs: list[TargetSpec] = []

    def custom_element(action: str, element_id: int, value: str = "") -> TargetSpec:
        item = digest.get(element_id, {})
        role, label = parse_click_result(result) if action == "click" else ("", "")
        return TargetSpec(
            action=action, label=item.get("label", "") or label, role=item.get("role", "") or role,
            context=item.get("context", ""), element_id=element_id, value=value,
        )

    if name == "click" and isinstance(args.get("id"), int):
        specs.append(custom_element("click", args["id"]))
    elif name == "type" and isinstance(args.get("id"), int):
        item = digest.get(args["id"], {})
        role, label = parse_click_result(result)
        specs.append(TargetSpec("type", item.get("label", "") or label, item.get("role", "") or role,
                                context=item.get("context", ""), element_id=args["id"], value=str(args.get("text", ""))))
    elif name == "fill":
        for index, field_spec in enumerate(args.get("fields") or []):
            if isinstance(field_spec.get("id"), int):
                spec = custom_element("type", field_spec["id"], str(field_spec.get("text", "")))
                if not spec.label:
                    labels = re.findall(r"'([^']+)'", result)
                    if index < len(labels):
                        spec.label = labels[index]
                specs.append(spec)
        if isinstance(args.get("submit_id"), int):
            spec = custom_element("click", args["submit_id"])
            labels = re.findall(r"clicked\s+\S+\s+'([^']+)'", result)
            if labels and not spec.label:
                spec.label = labels[-1]
            specs.append(spec)
    elif name in {"browser_click", "browser_type", "browser_select_option"}:
        ref = str(args.get("target", ""))
        item = snapshot.get(ref, {})
        role = item.get("role", "")
        label = item.get("label", "") or str(args.get("element", ""))
        generated = re.search(r"getByRole\('([^']+)'", result)
        if generated and not role:
            role = generated.group(1)
        action = {"browser_click": "click", "browser_type": "type", "browser_select_option": "select"}[name]
        specs.append(TargetSpec(action, label, role, item.get("href", ""), item.get("context", ""), ref=ref,
                                value=str(args.get("text") or (args.get("values") or [""])[0] or "")))
    elif name == "browser_fill_form":
        for field_spec in args.get("fields") or []:
            ref = str(field_spec.get("target", ""))
            item = snapshot.get(ref, {})
            specs.append(TargetSpec(
                "select" if field_spec.get("type") == "combobox" else "type",
                item.get("label", "") or str(field_spec.get("name", "")),
                item.get("role", "") or str(field_spec.get("type", "")),
                item.get("href", ""), item.get("context", ""), ref=ref, value=str(field_spec.get("value", "")),
            ))
    return specs


def split_families(root: Path = REPO) -> dict[int, str]:
    split_path = root / "runs/webarena/split/split.json"
    data = json.loads(split_path.read_text())
    return {int(task): str(family) for family, tasks in data.get("families", {}).items() for task in tasks}


def parse_successful_trace_actions(root: Path = REPO) -> tuple[list[TraceAction], dict[str, Any]]:
    import yaml

    split = json.loads((root / "runs/webarena/split/split.json").read_text())
    dev = {int(x) for x in split["dev"]}
    families = split_families(root)
    scores = [json.loads(line) for line in open(root / "runs/webarena/pilot/scores.jsonl", encoding="utf-8")]
    tasks = {t["id"]: t for t in yaml.safe_load((root / "demo/tasks_wa_pilot.yaml").read_text())}
    actions: list[TraceAction] = []
    stats = {"successful_runs": 0, "skipped_test_runs": 0, "unaligned_actions": 0, "action_calls": 0,
             "excluded_errors": 0, "targets": 0}
    for score in scores:
        if score.get("status") != "success":
            continue
        run = score["run"]
        task_id = score["task"]
        number = int(str(task_id).removeprefix("wa-"))
        if number not in dev:
            stats["skipped_test_runs"] += 1
            continue
        base = root / "runs/webarena/pilot/logs" / run
        server_path = Path(f"{base}.server.jsonl")
        agent_path = Path(f"{base}.agent.jsonl")
        if not server_path.exists() or not agent_path.exists():
            continue
        stats["successful_runs"] += 1
        agent_actions = [c for c in parse_agent_calls(agent_path) if c["name"] in ACTION_CALLS]
        server_calls = [json.loads(line) for line in open(server_path, encoding="utf-8")
                        if line.strip() and json.loads(line).get("type") == "call"]
        server_action_indexes = [i for i, c in enumerate(server_calls) if c.get("name") in ACTION_CALLS]
        aligned: dict[int, dict[str, Any]] = {}
        for ordinal, server_index in enumerate(server_action_indexes):
            if ordinal < len(agent_actions):
                aligned[server_index] = agent_actions[ordinal]
            else:
                stats["unaligned_actions"] += 1
        navs = document_navigation_urls(Path(f"{base}.har"))
        nav_pos = 0
        current_url = tasks.get(task_id, {}).get("start_url", "")
        if navs and not current_url:
            current_url = navs[0]
        prior_result = ""
        site = tasks.get(task_id, {}).get("site") or ("shopping_admin" if ":7780" in current_url else "shopping")
        for call_index, call in enumerate(server_calls):
            name = call.get("name")
            result = str(call.get("result") or "")
            is_action = name in ACTION_CALLS
            navigation_error = NAVIGATION_ERROR in result
            if is_action:
                stats["action_calls"] += 1
            if is_action and (not call.get("is_error") or navigation_error):
                agent = aligned.get(call_index, {"subgoal": "", "subgoal_source": "unaligned"})
                specs = target_specs_for_call({"name": name, "args": call.get("args") or {}, "result": result}, prior_result)
                for target_index, target in enumerate(specs):
                    stats["targets"] += 1
                    actions.append(TraceAction(
                        run=run, task_id=task_id, site=site, family=families.get(number, task_id),
                        server_n=int(call.get("n") or 0), target_index=target_index, action=target.action,
                        args=dict(call.get("args") or {}), pre_url=current_url, post_url="", result=result,
                        navigation_error=navigation_error, subgoal=agent.get("subgoal", ""),
                        subgoal_source=agent.get("subgoal_source", "none"), target=target,
                    ))
            elif is_action:
                stats["excluded_errors"] += 1
            post_url = resolve_clipped_url(parse_result_url(result), navs)
            if post_url:
                current_url = post_url
                while nav_pos + 1 < len(navs) and navs[nav_pos + 1] == post_url:
                    nav_pos += 1
            elif is_action and navigation_error and nav_pos + 1 < len(navs):
                nav_pos += 1
                current_url = navs[nav_pos]
            if result and not navigation_error:
                prior_result = result
        for action in actions:
            if action.run == run and not action.post_url:
                action.post_url = current_url
    return actions, stats


def href_path(url: str) -> str:
    if not url or url == "#":
        return ""
    parsed = urlparse(url)
    path = parsed.path or "/"
    return path + (f"?{parsed.query}" if parsed.query else "")


def labels_equal(left: str, right: str) -> bool:
    return bool(normalized_label(left)) and normalized_label(left) == normalized_label(right)


def label_loose(left: str, right: str) -> bool:
    a, b = normalized_label(left), normalized_label(right)
    return bool(a and b) and (a in b or b in a)


def map_target(candidates: Sequence[Candidate], target: TargetSpec) -> tuple[int | None, str, list[int]]:
    if not target.label and not target.ref:
        return None, "no_label", []
    exact = [i for i, c in enumerate(candidates) if labels_equal(c.label, target.label)]
    loose = [i for i, c in enumerate(candidates) if label_loose(c.label, target.label)]
    pool = exact or loose
    method = "label_exact" if exact else "label_loose"
    if target.role and pool:
        role_pool = [i for i in pool if candidates[i].role == target.role]
        if role_pool:
            pool = role_pool
            method += "+role"
    target_href = href_path(target.href)
    if target_href and pool:
        href_pool = [i for i in pool if href_path(candidates[i].href) == target_href]
        if href_pool:
            pool = href_pool
            method += "+href"
    if len(pool) == 1:
        cid = candidates[pool[0]].id
        equivalents = equivalent_candidate_ids(candidates, cid)
        return cid, method, equivalents
    if len(pool) > 1:
        evidence = target.context or target.label
        overlap = [len(query_tokens(evidence) & content_tokens(f"{candidates[i].label} {candidates[i].context}")) for i in pool]
        best = max(overlap, default=0)
        best_pool = [i for i, score in zip(pool, overlap) if score == best]
        if best > 0 and len(best_pool) == 1:
            cid = candidates[best_pool[0]].id
            return cid, method + "+context", equivalent_candidate_ids(candidates, cid)
    if not pool and target.element_id is not None:
        return None, "label_absent", []
    return None, f"ambiguous_{len(pool)}" if pool else "label_absent", []


def equivalent_candidate_ids(candidates: Sequence[Candidate], target_id: int) -> list[int]:
    target = next((c for c in candidates if c.id == target_id), None)
    if target is None:
        return []
    key = (target.role, normalized_label(target.label), href_path(target.href))
    return [c.id for c in candidates if (c.role, normalized_label(c.label), href_path(c.href)) == key]


def capture_key(site: str, url: str) -> str:
    return hashlib.sha1(f"{site}|{url}".encode()).hexdigest()[:14]


def capture_urls(
    actions: Sequence[TraceAction], out_dir: Path, root: Path = REPO, wait_ms: int = 500, concurrency: int = 6,
    use_cache: bool = False,
) -> tuple[dict[tuple[str, str], str], dict[str, Any]]:
    """Recapture URLs read-only in headless Chromium. Admin grids hydrate asynchronously, so extraction waits."""
    import asyncio
    from playwright.async_api import async_playwright
    from grounder.extract.web import extract_page

    groups: dict[tuple[str, str], None] = {}
    for action in actions:
        if action.pre_url:
            groups[(action.site, action.pre_url)] = None
    pages_dir = out_dir / "pages/webarena-dev"
    mapping = {(site, url): f"wa-live-{capture_key(site, url)}" for site, url in groups}
    errors: list[dict[str, Any]] = []

    async def run_capture() -> None:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            semaphore = asyncio.Semaphore(concurrency)
            total = len(groups)

            async def block_static(route):
                await route.abort()

            async def one(index: int, site: str, url: str) -> None:
                async with semaphore:
                    page_id = mapping[(site, url)]
                    if use_cache and (pages_dir / site / f"{page_id}.json.gz").exists():
                        print(f"capture {index}/{total} cached {site} {url}", file=sys.stderr)
                        return
                    state = root / f"data/webarena/state-{site}.json"
                    context = await browser.new_context(
                        storage_state=str(state) if state.exists() else None,
                        viewport={"width": 1280, "height": 800},
                    )
                    page = await context.new_page()
                    navigation_error = ""
                    try:
                        await page.route(re.compile(r"\.(?:png|jpe?g|gif|webp|svg|woff2?|mp4|webm)(?:\?|$)", re.I),
                                         block_static)
                        try:
                            await page.goto(url, wait_until="domcontentloaded", timeout=20_000)
                        except Exception as exc:
                            navigation_error = f"{type(exc).__name__}: {exc}"
                        try:
                            await page.wait_for_load_state("networkidle", timeout=10_000)
                        except Exception:
                            pass
                        await page.wait_for_timeout(wait_ms)
                        extracted = await extract_page(page, page_id=page_id, site=site)
                        write_page(extracted, pages_dir)
                        print(f"capture {index}/{total} ok {site} elements={len(extracted.elements)} {url}", file=sys.stderr)
                        if navigation_error:
                            errors.append({"site": site, "url": url, "error": navigation_error, "partial": True})
                    except Exception as exc:  # capture errors become unmappable examples, never silent drops
                        errors.append({"site": site, "url": url, "error": f"{type(exc).__name__}: {exc}"})
                        print(f"capture {index}/{total} error {site} {url}: {exc}", file=sys.stderr)
                    finally:
                        await context.close()

            try:
                await asyncio.gather(*[one(index, site, url) for index, (site, url) in enumerate(sorted(groups), 1)])
            finally:
                await browser.close()

    asyncio.run(run_capture())
    return mapping, {"urls": len(groups), "errors": errors}


def load_captured_pages(pages_dir: Path) -> dict[str, Page]:
    pages = {}
    if not pages_dir.exists():
        return pages
    for path in pages_dir.glob("**/*.json.gz"):
        page = load_page(path)
        pages[page.page_id] = page
    return pages


def build_fresh_dataset(root: Path = REPO, out_dir: Path = GROUNDING_DIR, capture: bool = True) -> tuple[Dataset, dict[str, Any]]:
    actions, trace_stats = parse_successful_trace_actions(root)
    out_dir.mkdir(parents=True, exist_ok=True)
    state_report: dict[str, Any] = {}
    if capture:
        from tools.webarena import collect_fingerprint, fingerprint_diffs

        before = collect_fingerprint("all")
        page_mapping, capture_report = capture_urls(actions, out_dir, root)
        after = collect_fingerprint("all")
        state_report = {
            "clean": not fingerprint_diffs(before, after),
            "diffs": fingerprint_diffs(before, after),
            "checked": "fingerprint immediately before and after read-only recapture",
        }
    else:
        page_mapping = {(a.site, a.pre_url): f"wa-live-{capture_key(a.site, a.pre_url)}" for a in actions if a.pre_url}
        capture_report = {"urls": len(page_mapping), "errors": []}
        old_summary = out_dir / "webarena-dev-summary.json"
        if old_summary.exists():
            try:
                state_report = json.loads(old_summary.read_text()).get("state", {})
            except json.JSONDecodeError:
                state_report = {}
    captured = load_captured_pages(out_dir / "pages/webarena-dev")
    used_page_ids = set(page_mapping.values())
    pages = {page_id: page for page_id, page in captured.items() if page_id in used_page_ids}
    capture_errors = {(e["site"], e["url"]) for e in capture_report.get("errors", [])}
    examples: list[GroundingExample] = []
    unmappable = 0
    mapping_methods: Counter[str] = Counter()
    missing_subgoals = 0
    for action in actions:
        if not action.subgoal.strip():
            missing_subgoals += 1
            continue
        key = (action.site, action.pre_url)
        page_id = page_mapping.get(key, "")
        candidates = candidates_from_page(pages[page_id]) if page_id in pages else []
        target_id, method, equivalents = map_target(candidates, action.target) if candidates else (None, "capture_error", [])
        mapping_methods[method] += 1
        is_unmappable = target_id is None
        unmappable += int(is_unmappable)
        example_id = f"wa-dev-{action.key}-{action.target_index}"
        examples.append(GroundingExample(
            id=example_id, page_id=page_id, query=action.subgoal,
            kind="plain", mode="do", target_id=target_id, equiv_ids=equivalents,
            family=action.family, platform="web", agent_written=True, unmappable=is_unmappable,
            target_label=action.target.label,
            ambiguous_label=label_ambiguity(candidates, action.target.label),
            metadata={
                "run": action.run, "task_id": action.task_id, "site": action.site, "url": action.pre_url,
                "action": action.action, "value": action.target.value, "server_n": action.server_n,
                "target_role": action.target.role, "target_href": action.target.href,
                "target_element_id": action.target.element_id, "target_ref": action.target.ref,
                "mapping_method": method, "navigation_error": action.navigation_error,
                "subgoal_source": action.subgoal_source,
            },
        ))
    dataset = Dataset(
        "webarena-fresh-dev", "web", examples, pages,
        "WebArena pilot traces, dev ids only, successful official runs; agent-written subgoals; live read-only recapture",
        unmappable=unmappable, capture_errors=len(capture_errors),
    )
    summary = {
        **trace_stats,
        "examples": len(examples),
        "unique_urls": capture_report.get("urls", 0),
        "captured_pages": len(pages),
        "capture_errors": len(capture_errors),
        "unmappable": unmappable,
        "missing_subgoals": missing_subgoals,
        "mapping_methods": dict(sorted(mapping_methods.items())),
        "families": len({e.family for e in examples}),
        "tasks": len({e.metadata["task_id"] for e in examples}),
        "runs": len({e.metadata["run"] for e in examples}),
        "agent_written": True,
        "state": state_report,
    }
    write_jsonl(out_dir / "webarena-dev-examples.jsonl", [grounding_example_dict(e) for e in examples])
    write_json(out_dir / "webarena-dev-summary.json", summary)
    return dataset, summary


def grounding_example_dict(example: GroundingExample) -> dict[str, Any]:
    data = dataclasses.asdict(example)
    return data


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def load_fresh_dataset(root: Path = REPO, out_dir: Path = GROUNDING_DIR) -> Dataset:
    rows = [json.loads(line) for line in open(out_dir / "webarena-dev-examples.jsonl", encoding="utf-8") if line.strip()]
    examples = []
    for row in rows:
        metadata = row.pop("metadata", {})
        examples.append(GroundingExample(metadata=metadata, **row))
    pages = load_captured_pages(out_dir / "pages/webarena-dev")
    summary = json.loads((out_dir / "webarena-dev-summary.json").read_text())
    return Dataset("webarena-fresh-dev", "web", examples, pages,
                   "WebArena pilot traces, dev ids only, successful official runs; agent-written subgoals; live read-only recapture",
                   unmappable=int(summary.get("unmappable", 0)), capture_errors=int(summary.get("capture_errors", 0)))


def ensure_onnx_int8(model_dir: Path = ETTIN_DIR, out_dir: Path = GROUNDING_DIR) -> dict[str, Any]:
    fp32_path = out_dir / "ettin-e17-fp32.onnx"
    int8_path = out_dir / "ettin-e17-int8.onnx"
    report: dict[str, Any] = {"fp32_onnx": str(fp32_path), "int8_onnx": str(int8_path), "feasible": False}
    if int8_path.exists():
        report.update({"feasible": True, "cached": True, "bytes": int8_path.stat().st_size})
        return report
    try:
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        out_dir.mkdir(parents=True, exist_ok=True)
        model = AutoModelForSequenceClassification.from_pretrained(str(model_dir), num_labels=1).eval()
        tokenizer = AutoTokenizer.from_pretrained(str(model_dir))

        class Wrapper(torch.nn.Module):
            def __init__(self, inner):
                super().__init__()
                self.inner = inner

            def forward(self, input_ids, attention_mask):
                return self.inner(input_ids=input_ids, attention_mask=attention_mask).logits

        sample = tokenizer(["open save"], ["button | Save | context"], return_tensors="pt", padding=True)
        start = time.perf_counter()
        torch.onnx.export(
            Wrapper(model), (sample["input_ids"], sample["attention_mask"]), str(fp32_path),
            input_names=["input_ids", "attention_mask"], output_names=["logits"],
            dynamic_axes={"input_ids": {0: "batch", 1: "sequence"},
                          "attention_mask": {0: "batch", 1: "sequence"}, "logits": {0: "batch"}},
            opset_version=17, dynamo=False,
        )
        export_seconds = time.perf_counter() - start
        from onnxruntime.quantization import QuantType, quantize_dynamic

        start = time.perf_counter()
        quantize_dynamic(str(fp32_path), str(int8_path), weight_type=QuantType.QInt8)
        quant_seconds = time.perf_counter() - start
        report.update({"feasible": True, "export_seconds": export_seconds, "quantization_seconds": quant_seconds,
                       "bytes": int8_path.stat().st_size, "export": "legacy TorchScript exporter (dynamo=False)"})
    except Exception as exc:
        report.update({"error": f"{type(exc).__name__}: {exc}"})
    write_json(out_dir / "quantization.json", report)
    return report


def finish_model_rank(candidates: Sequence[Candidate], selected_positions: Sequence[int], selected_scores: Sequence[float],
                      pre: Ranked) -> Ranked:
    selected_positions = list(selected_positions)
    position_by_id = {c.id: i for i, c in enumerate(candidates)}
    model_order = sorted(range(len(selected_positions)), key=lambda k: (-selected_scores[k], selected_positions[k]))
    ordered_selected = [selected_positions[k] for k in model_order]
    selected_set = set(ordered_selected)
    rest_positions = [position_by_id[i] for i in pre.ids if i in position_by_id and position_by_id[i] not in selected_set]
    order = [*ordered_selected, *rest_positions]
    values = [float(len(order) - i) for i in range(len(order))]
    return Ranked([candidates[i].id for i in order], values, 0.0)


def model_rankings_batch(dataset: Dataset, scorer) -> tuple[dict[str, list[Ranked]], int]:
    plans: list[dict[str, Any] | None] = []
    pair_texts: list[tuple[str, str]] = []
    bypassed = 0
    for example in dataset.examples:
        candidates = examples_candidates(dataset, example)
        hit = unique_exact_match(example.formatted_query, candidates)
        if hit is not None:
            plans.append({"bypass": bypass_rank(example.formatted_query, candidates, hit)})
            bypassed += 1
            continue
        if not candidates:
            plans.append({"bypass": Ranked([], [], 0.0)})
            continue
        pre = rank_bm25(example.formatted_query, candidates)
        start = len(pair_texts)
        pair_texts.extend((model_query(example), candidate_passage(c)) for c in candidates)
        plans.append({"candidates": candidates, "pre": pre, "start": start, "count": len(candidates)})
    scores = scorer.score_pairs(pair_texts) if pair_texts else np.array([])
    rankings = {"all": [], "rerank50": []}
    for plan in plans:
        assert plan is not None
        if "bypass" in plan:
            rankings["all"].append(plan["bypass"])
            rankings["rerank50"].append(plan["bypass"])
            continue
        candidates = plan["candidates"]
        pre = plan["pre"]
        start, count = plan["start"], plan["count"]
        all_scores = scores[start:start + count]
        all_positions = list(range(count))
        rankings["all"].append(finish_model_rank(candidates, all_positions, all_scores, pre))
        position_by_id = {c.id: i for i, c in enumerate(candidates)}
        selected_positions = [position_by_id[eid] for eid in pre.ids[:RERANK_K] if eid in position_by_id]
        selected_scores = [all_scores[pos] for pos in selected_positions]
        rankings["rerank50"].append(finish_model_rank(candidates, selected_positions, selected_scores, pre))
    return rankings, bypassed


def policy_rankings(dataset: Dataset, backends: dict[str, Any] | None = None, include_models: bool = True) -> dict[str, list[Ranked]]:
    backends = backends or {}
    lexical = {"exact": rank_exact, "bm25": rank_bm25, "rules-strongest": rank_rules}
    rankings: dict[str, list[Ranked]] = {name: [] for name in lexical}
    if include_models:
        for suffix in ("all", "rerank50"):
            rankings[f"ettin-{suffix}"] = []
            rankings[f"ettin-int8torch-{suffix}"] = []
            if backends.get("onnx") is not None:
                rankings[f"ettin-int8onnx-{suffix}"] = []
    bypass_counts: Counter[str] = Counter()
    for example in dataset.examples:
        candidates = examples_candidates(dataset, example)
        for name, fn in lexical.items():
            rankings[name].append(fn(example.formatted_query, candidates))
    if include_models:
        specs = [
            ("ettin", backends.get("torch")),
            ("ettin-int8torch", backends.get("torch_int8")),
            ("ettin-int8onnx", backends.get("onnx")),
        ]
        for prefix, scorer in specs:
            if scorer is None:
                continue
            model_rankings, bypassed = model_rankings_batch(dataset, scorer)
            for suffix in ("all", "rerank50"):
                rankings[f"{prefix}-{suffix}"].extend(model_rankings[suffix])
                bypass_counts[f"{prefix}-{suffix}"] += bypassed
    for name, count in sorted(bypass_counts.items()):
        print(f"{name}: unique exact bypasses {count}", file=sys.stderr)
    return rankings


def make_backends(model_dir: Path = ETTIN_DIR, out_dir: Path = GROUNDING_DIR, threads: int = 1,
                  include_torch_int8: bool = True, include_onnx: bool = True) -> dict[str, Any]:
    backends: dict[str, Any] = {
        "torch": TorchCrossEncoder(model_dir, quantized=False, threads=threads),
    }
    if include_torch_int8:
        backends["torch_int8"] = TorchCrossEncoder(model_dir, quantized=True, threads=threads)
    if include_onnx:
        quant = ensure_onnx_int8(model_dir, out_dir)
        if quant.get("feasible"):
            backends["onnx"] = OnnxCrossEncoder(out_dir / "ettin-e17-int8.onnx", model_dir, threads=threads)
    return backends


def evaluate_all(out_dir: Path = GROUNDING_DIR, datasets: Sequence[str] | None = None, include_models: bool = True,
                 threads: int = 1) -> dict[str, Any]:
    names = list(datasets or ["webarena-fresh-dev", "guirilla-regression", "heldout-regression", "mac-regression"])
    backends = make_backends(threads=threads) if include_models else {}
    results = {}
    for name in names:
        dataset = load_fresh_dataset(out_dir=out_dir) if name == "webarena-fresh-dev" else load_regression_dataset(name)
        rankings = policy_rankings(dataset, backends, include_models=include_models)
        results[name] = evaluate_rankings(dataset, rankings)
        write_json(out_dir / f"metrics-{name}.json", results[name])
        print(f"{name}: evaluated {len(dataset.examples)} examples", file=sys.stderr)
    write_json(out_dir / "metrics.json", results)
    return results


def synthetic_candidates(n: int) -> list[Candidate]:
    roles = ["button", "link", "textbox", "checkbox", "combobox", "tab", "menuitem"]
    out = []
    for i in range(n):
        role = roles[i % len(roles)]
        label = f"{role.title()} option {i % 37} group {i // 37}"
        context = f"Section {i % 11} row {i % 53} detail alpha beta gamma {i % 97}"
        el = Element(i, role, label, context)
        out.append(Candidate(i, role, label, context, state_text(el), action_text(el), element=el))
    return out


def percentile(values: Sequence[float], q: float) -> float:
    return float(np.percentile(np.asarray(values), q)) if values else 0.0


def benchmark_once(ranker, query: str, candidates: Sequence[Candidate], repeats: int = 5, warmups: int = 1) -> dict[str, float]:
    for _ in range(warmups):
        ranker(query, candidates)
    times = []
    for _ in range(repeats):
        start = time.perf_counter()
        ranker(query, candidates)
        times.append((time.perf_counter() - start) * 1000)
    return {"p50_ms": percentile(times, 50), "p95_ms": percentile(times, 95), "mean_ms": statistics.mean(times),
            "min_ms": min(times), "max_ms": max(times), "repeats": repeats}


def rss_mib() -> float:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return float(rss / (1024 * 1024)) if sys.platform == "darwin" else float(rss / 1024)


def latency_worker(backend: str, model_dir: Path = ETTIN_DIR, out_dir: Path = GROUNDING_DIR) -> dict[str, Any]:
    query = "perform the unobtainium workflow for the quarterly record"
    sizes = [25, 100, 500, 2000]
    before_rss = rss_mib()
    start = time.perf_counter()
    if backend == "lexical":
        scorer = None
    elif backend == "torch":
        scorer = TorchCrossEncoder(model_dir, quantized=False, threads=1)
    elif backend == "torch-int8":
        scorer = TorchCrossEncoder(model_dir, quantized=True, threads=1)
    elif backend == "onnx-int8":
        scorer = OnnxCrossEncoder(out_dir / "ettin-e17-int8.onnx", model_dir, threads=1)
    else:
        raise ValueError(backend)
    cold_load_s = time.perf_counter() - start
    after_rss = rss_mib()
    policies: dict[str, Any] = {}
    if backend == "lexical":
        policies = {"exact": rank_exact, "bm25": rank_bm25, "rules-strongest": rank_rules}
    else:
        prefix = {"torch": "ettin", "torch-int8": "ettin-int8torch", "onnx-int8": "ettin-int8onnx"}[backend]

        class ExampleFactory:
            @staticmethod
            def make() -> GroundingExample:
                return GroundingExample("latency", "latency", query)

        for suffix, prefilter in (("all", None), ("rerank50", RERANK_K)):
            policies[f"{prefix}-{suffix}"] = (
                lambda q, cs, prefilter=prefilter: model_rank(ExampleFactory.make(), cs, scorer, prefilter)[0]
            )
    rows = []
    for threads in (1, 2):
        if isinstance(scorer, TorchCrossEncoder):
            scorer.threads = threads
        if isinstance(scorer, OnnxCrossEncoder):
            scorer = OnnxCrossEncoder(out_dir / "ettin-e17-int8.onnx", model_dir, threads=threads)
        for n in sizes:
            candidates = synthetic_candidates(n)
            for policy, fn in sorted(policies.items()):
                measurement = benchmark_once(fn, query, candidates)
                rows.append({"backend": backend, "policy": policy, "threads": threads, "candidates": n, **measurement})
    return {"backend": backend, "cold_load_s": cold_load_s, "rss_mib_after_load": after_rss,
            "rss_delta_mib": after_rss - before_rss, "rows": rows}


def run_latency(out_dir: Path = GROUNDING_DIR, model_dir: Path = ETTIN_DIR) -> dict[str, Any]:
    quant = ensure_onnx_int8(model_dir, out_dir)
    backends = ["lexical", "torch", "torch-int8"] + (["onnx-int8"] if quant.get("feasible") else [])
    all_rows = []
    loads = {}
    for backend in backends:
        output = out_dir / f"latency-{backend}.json"
        cmd = [sys.executable, "-m", "tools.grounding_gate", "latency-worker", "--backend", backend,
               "--out", str(output)]
        completed = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, timeout=1800)
        if completed.returncode:
            raise RuntimeError(f"latency worker {backend} failed: {(completed.stderr or completed.stdout)[-1000:]}")
        data = json.loads(output.read_text())
        loads[backend] = {k: data[k] for k in ("cold_load_s", "rss_mib_after_load", "rss_delta_mib")}
        all_rows.extend(data["rows"])
    result = {"rows": all_rows, "loads": loads, "quantization": quant,
              "gate": {"warm_p95_ms_max": 50.0}}
    write_json(out_dir / "latency.json", result)
    return result


def percent(value: float) -> str:
    return f"{100 * value:.1f}"


def metric_table(dataset_result: dict[str, Any]) -> str:
    lines = ["| policy | valid n | top-1 % | top-3 % | zero-overlap n/top-3 % | ambiguous n/top-3 % | target available % | unmappable |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for name, metrics in sorted(dataset_result["policies"].items()):
        zero = metrics["zero_overlap"]
        ambiguous = metrics["ambiguous_label"]
        lines.append(
            f"| {name} | {metrics.get('valid_n', metrics['n'])} | {percent(metrics['top1'])} | {percent(metrics['top3'])} | "
            f"{zero['n']}/{percent(zero['top3'])} | {ambiguous['n']}/{percent(ambiguous['top3'])} | "
            f"{percent(metrics.get('target_available', 1.0))} | {metrics['unmappable']} |"
        )
    absent = next((m["absent"] for m in dataset_result["policies"].values() if m.get("absent", {}).get("n")), None)
    if absent:
        lines += ["", f"Absent-target examples: {absent['n']}; abstention is unavailable in these policies, "
                      f"top-1 false-positive rate {percent(absent['top1_false_positive'])}%, abstained {absent['abstained']}."]
    return "\n".join(lines)


def accuracy_drop_table(metrics: dict[str, Any]) -> str:
    lines = ["| dataset | variant | fp32 top-3 % | INT8 torch top-3 % | drop, points | ONNX INT8 top-3 % | drop, points |",
             "|---|---|---:|---:|---:|---:|---:|"]
    for dataset, result in sorted(metrics.items()):
        policies = result.get("policies", {})
        for suffix in ("all", "rerank50"):
            fp = policies.get(f"ettin-{suffix}")
            qt = policies.get(f"ettin-int8torch-{suffix}")
            qo = policies.get(f"ettin-int8onnx-{suffix}")
            if not fp:
                continue
            torch_drop = (fp["top3"] - qt["top3"]) * 100 if qt else math.nan
            onnx_drop = (fp["top3"] - qo["top3"]) * 100 if qo else math.nan
            lines.append(f"| {dataset} | {suffix} | {percent(fp['top3'])} | "
                         f"{percent(qt['top3']) if qt else 'n/a'} | {torch_drop:+.1f} | "
                         f"{percent(qo['top3']) if qo else 'n/a'} | {onnx_drop:+.1f} |")
    return "\n".join(lines)


def interval_table(dataset_result: dict[str, Any]) -> str:
    lines = ["| model variant | top-3 delta vs rules, points | 95% cluster bootstrap interval | clusters |",
             "|---|---:|---:|---:|"]
    for name, interval in sorted(dataset_result.get("intervals_vs_rules", {}).items()):
        top3 = interval["top3"]
        lines.append(f"| {name} | {100 * top3['delta']:+.1f} | "
                     f"[{100 * top3['ci_low']:+.1f}, {100 * top3['ci_high']:+.1f}] | {top3['clusters']} |")
    return "\n".join(lines)


def latency_table(latency: dict[str, Any]) -> str:
    lines = ["| policy | threads | candidates | warm p50 ms | warm p95 ms |", "|---|---:|---:|---:|---:|"]
    for row in sorted(latency.get("rows", []), key=lambda r: (r["policy"], r["threads"], r["candidates"])):
        lines.append(f"| {row['policy']} | {row['threads']} | {row['candidates']} | "
                     f"{row['p50_ms']:.1f} | {row['p95_ms']:.1f} |")
    lines.extend(["", "| backend | cold load s | RSS after load MiB |", "|---|---:|---:|"])
    for backend, load in sorted(latency.get("loads", {}).items()):
        lines.append(f"| {backend} | {load['cold_load_s']:.2f} | {load['rss_mib_after_load']:.0f} |")
    return "\n".join(lines)


def gate_verdict(metrics: dict[str, Any], latency: dict[str, Any]) -> dict[str, Any]:
    fresh = metrics.get("webarena-fresh-dev", {})
    rows = []
    for variant in ("ettin-rerank50", "ettin-int8torch-rerank50", "ettin-int8onnx-rerank50", "ettin-all"):
        accuracy = fresh.get("intervals_vs_rules", {}).get(variant, {}).get("top3", {}).get("delta")
        lat = [r for r in latency.get("rows", []) if r["policy"] == variant]
        max_p95 = max((r["p95_ms"] for r in lat), default=math.inf)
        rows.append({"variant": variant, "top3_delta": accuracy, "max_warm_p95_ms": max_p95,
                     "accuracy_pass": accuracy is not None and accuracy >= 0.05,
                     "latency_pass": max_p95 <= 50.0})
    web_pass = any(r["accuracy_pass"] and r["latency_pass"] for r in rows)
    any_accuracy = any(r["accuracy_pass"] for r in rows)
    verdict = "pass" if web_pass else "fail"
    reason = ("the fresh web accuracy and latency gates pass; the Mac fresh development set remains pending" if web_pass else
              "no model variant both improves fresh web top-3 by at least 5 points and meets 50 ms warm p95")
    if any_accuracy and not web_pass:
        reason = "accuracy target met by at least one variant, but the 50 ms latency gate is not met"
    elif not any_accuracy and any(r["latency_pass"] for r in rows):
        best = max((r["top3_delta"] for r in rows if r["top3_delta"] is not None), default=0.0)
        reason = (f"fresh web accuracy target is not met (best top-3 delta {100 * best:+.1f} points); "
                  "fp32 rerank50 does meet the latency gate")
    return {"verdict": verdict, "web_pass": web_pass, "mac_status": "pending", "reason": reason, "variants": rows}


def render_report(out_dir: Path = GROUNDING_DIR) -> str:
    metrics = json.loads((out_dir / "metrics.json").read_text()) if (out_dir / "metrics.json").exists() else {}
    latency = json.loads((out_dir / "latency.json").read_text()) if (out_dir / "latency.json").exists() else {"rows": [], "loads": {}}
    fresh_summary = json.loads((out_dir / "webarena-dev-summary.json").read_text()) if (out_dir / "webarena-dev-summary.json").exists() else {}
    quantization = json.loads((out_dir / "quantization.json").read_text()) if (out_dir / "quantization.json").exists() else latency.get("quantization", {})
    verdict = gate_verdict(metrics, latency)
    lines = [
        "# Offline grounding gate", "",
        "## Gate verdict", "",
        f"**{verdict['verdict'].upper()}**: {verdict['reason']}.", "",
        "| variant | top-3 delta vs strongest rules | max warm p95 ms | accuracy gate | latency gate |",
        "|---|---:|---:|---|---|",
    ]
    for row in verdict["variants"]:
        delta = "n/a" if row["top3_delta"] is None else f"{100 * row['top3_delta']:+.1f} points"
        lines.append(f"| {row['variant']} | {delta} | {row['max_warm_p95_ms']:.1f} | "
                     f"{row['accuracy_pass']} | {row['latency_pass']} |")
    lines += ["", "## Dataset sizes", "",
              "| dataset | platform | examples | families/clusters | unmappable | capture errors | provenance |",
              "|---|---|---:|---:|---:|---:|---|"]
    for name, result in sorted(metrics.items()):
        cluster_count = next((v["top3"]["clusters"] for v in result.get("intervals_vs_rules", {}).values()), 0)
        lines.append(f"| {name} | {result['platform']} | {next(iter(result['policies'].values()))['n'] if result.get('policies') else 0} | "
                     f"{cluster_count} | {result.get('unmappable', 0)} | {result.get('capture_errors', 0)} | {result.get('provenance', '')} |")
    if fresh_summary:
        lines += ["", "### Fresh WebArena dev construction", "",
                  f"- Dev ids only; successful official runs inspected: {fresh_summary.get('successful_runs', 0)}. "
                  f"Runs contributing examples: {fresh_summary.get('runs', 0)}; tasks: {fresh_summary.get('tasks', 0)}; "
                  f"families: {fresh_summary.get('families', 0)}.",
                  f"- Extracted targets: {fresh_summary.get('targets', 0)}; examples after one row per acted control: "
                  f"{fresh_summary.get('examples', 0)}.",
                  f"- Unmappable targets counted as misses in raw coverage: {fresh_summary.get('unmappable', 0)}.",
                  f"- Capture errors counted as unmappable: {fresh_summary.get('capture_errors', 0)}.",
                  f"- Subgoals are agent-written, not human-written. Actions without recoverable agent-written text were excluded: "
                  f"{fresh_summary.get('missing_subgoals', 0)}.",
                  f"- Unique live URLs recaptured read-only: {fresh_summary.get('unique_urls', 0)}; captured pages: "
                  f"{fresh_summary.get('captured_pages', 0)}.",
                  f"- State check before/after: {'clean' if fresh_summary.get('state', {}).get('clean') else 'differs or unavailable'}.",
                  "", "Mapping methods:", "",
                  "| method | count |", "|---|---:|"]
        for method, count in sorted(fresh_summary.get("mapping_methods", {}).items()):
            lines.append(f"| {method} | {count} |")
    lines += ["", "## Accuracy", "",
              "GUIrilla, held-out web, and Mac are regression evidence only: their prompts and targets were previously "
              "inspected during model selection. The gate decision uses only the fresh WebArena dev table. Fresh WebArena "
              "subgoals are agent-written, not human-written.", ""]
    for name, result in sorted(metrics.items()):
        lines += [f"### {name}", "", metric_table(result), "", "Paired family-cluster bootstrap, 10,000 rounds, seed 0:", "",
                  interval_table(result), ""]
    lines += ["## INT8 conversion", ""]
    if quantization.get("feasible"):
        lines.append(f"ONNX INT8 export is feasible at `{quantization.get('int8_onnx')}` "
                     f"({quantization.get('bytes', 0)} bytes). Export path: {quantization.get('export', 'cache')}.")
    else:
        lines.append(f"ONNX INT8 export was not feasible: {quantization.get('error', 'not attempted')}.")
    lines += ["", accuracy_drop_table(metrics), "",
              "Positive drop means accuracy lost after quantization; negative drop means a small gain from quantization noise.",
              "", "## Latency", "", latency_table(latency), "",
              "## Mac fresh development data", "",
              "No fresh Mac dev data exists in this checkout. Once the screen is unlocked, record purpose-built walks in "
              "unseen app families before any variants or hard-negative mining: the human-written immediate subgoal must "
              "be written before each action; capture the AX page state at that instant, the acted control identity, role, "
              "label, parent/row context, state, supported action, app, window, walk id and timestamp. Hold out whole "
              "app/workflow families for dev and separate families for test; do not use the existing Logic-Pro-heavy goal "
              "test as fresh evidence.", ""]
    text = "\n".join(lines)
    write_json(out_dir / "gate-verdict.json", verdict)
    (out_dir / "results.md").write_text(text, encoding="utf-8")
    return text


def cmd_build_fresh(args: argparse.Namespace) -> None:
    _, summary = build_fresh_dataset(out_dir=Path(args.out), capture=not args.no_capture)
    print(json.dumps(summary, indent=2, sort_keys=True))


def cmd_evaluate(args: argparse.Namespace) -> None:
    evaluate_all(Path(args.out), threads=args.threads, include_models=not args.lexical_only)


def cmd_latency(args: argparse.Namespace) -> None:
    result = run_latency(Path(args.out))
    print(json.dumps({"rows": len(result["rows"]), "loads": result["loads"]}, indent=2, sort_keys=True))


def cmd_latency_worker(args: argparse.Namespace) -> None:
    result = latency_worker(args.backend, out_dir=Path(args.out).parent if args.out else GROUNDING_DIR)
    if args.out:
        write_json(Path(args.out), result)
    else:
        print(json.dumps(result))


def cmd_report(args: argparse.Namespace) -> None:
    print(render_report(Path(args.out)))


def cmd_all(args: argparse.Namespace) -> None:
    out = Path(args.out)
    if not args.skip_capture:
        build_fresh_dataset(out_dir=out, capture=True)
    ensure_onnx_int8(out_dir=out)
    run_latency(out)
    evaluate_all(out, threads=args.threads)
    print(render_report(out))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    build = sub.add_parser("build-fresh")
    build.add_argument("--out", default=str(GROUNDING_DIR))
    build.add_argument("--no-capture", action="store_true")
    build.set_defaults(func=cmd_build_fresh)
    evaluate = sub.add_parser("evaluate")
    evaluate.add_argument("--out", default=str(GROUNDING_DIR))
    evaluate.add_argument("--threads", type=int, default=1)
    evaluate.add_argument("--lexical-only", action="store_true")
    evaluate.set_defaults(func=cmd_evaluate)
    latency = sub.add_parser("latency")
    latency.add_argument("--out", default=str(GROUNDING_DIR))
    latency.set_defaults(func=cmd_latency)
    worker = sub.add_parser("latency-worker")
    worker.add_argument("--backend", required=True)
    worker.add_argument("--out", default="")
    worker.set_defaults(func=cmd_latency_worker)
    report = sub.add_parser("report")
    report.add_argument("--out", default=str(GROUNDING_DIR))
    report.set_defaults(func=cmd_report)
    all_cmd = sub.add_parser("all")
    all_cmd.add_argument("--out", default=str(GROUNDING_DIR))
    all_cmd.add_argument("--threads", type=int, default=1)
    all_cmd.add_argument("--skip-capture", action="store_true")
    all_cmd.set_defaults(func=cmd_all)
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
