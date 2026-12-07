import json
import random
from pathlib import Path

import pytest

from grounder.data.pages import load_examples, write_examples
from grounder.records import Element, Example, Page
from tools.agentq_leakage import EvalKeys, audit_examples, norm_query
from tools.build_agentq import (
    context_fragment,
    initial_query_action_pairs,
    partial_label,
    split_by_site,
    synthesize_examples,
    typo,
)


def element(i: int, role: str, text: str, context: str = "", href: str = "") -> Element:
    return Element(id=i, role=role, text=text, context=context, href=href)


def page(pid: str, site: str, elements: list[Element]) -> Page:
    return Page(page_id=pid, url=f"https://{site}/", site=site, title="t", viewport=[1280, 800],
                doc_size=[1280, 800], elements=elements)


def test_initial_query_action_pairs_stop_at_first_action() -> None:
    events = [
        {"name": "find", "args": {"query": "Account link"}, "n": 1},
        {"name": "observe", "args": {"goal": "open orders"}, "n": 2},
        {"name": "click", "args": {"id": 8}, "n": 3},
        {"name": "find", "args": {"query": "later state"}, "n": 4},
        {"name": "click", "args": {"id": 2}, "n": 5},
    ]
    pairs = list(initial_query_action_pairs(events))
    assert [(p["query"], p["target_id"]) for p in pairs] == [("Account link", 8), ("open orders", 8)]
    assert all(p["action"] == "click" for p in pairs)


def test_initial_query_action_pairs_ignore_refused_action() -> None:
    events = [
        {"name": "find", "args": {"query": "search box"}, "n": 1},
        {"name": "click", "args": {"id": 8}, "n": 2, "is_error": True},
    ]
    assert list(initial_query_action_pairs(events)) == []


def test_literal_mutation_helpers() -> None:
    assert partial_label("My Account Settings") == "My Account"
    assert context_fragment("Order # 000000148 View Details") == "000000148"
    mutated = typo("My Account", random.Random(1))
    assert mutated != "My Account"
    assert len(mutated) >= len("My Account") - 1


def test_synthesize_examples_cover_literal_variants() -> None:
    p = page("p1", "shop.example", [
        element(0, "link", "My Account", "header navigation", "/account"),
        element(1, "link", "My Orders", "header navigation", "/orders"),
        element(2, "button", "Add to Cart", "SKU 12345 organic cotton shirt"),
        element(3, "combobox", "Show per page", "orders toolbar"),
        element(4, "link", "View Order", "000000148 customer order", "/order/148"),
        element(5, "link", "View Order", "000000149 customer order", "/order/149"),
    ])
    examples, counts = synthesize_examples({"p1": p}, per_page=6, seed=3)
    assert len(examples) == 6
    assert sum(counts.values()) == 6
    assert {ex.page_id for ex in examples} == {"p1"}
    assert all(ex.target_id is not None and ex.equiv_ids for ex in examples)
    queries = [ex.query for ex in examples]
    assert counts["row-context-hard"] >= 1
    assert any("00000014" in q and "View Order" in q for q in queries)
    assert all((" or " in q and " link" in q) or "disjunction" not in ex.tags for q, ex in zip(queries, examples))
    assert len({norm_query(q) for q in queries}) == len(queries)


def test_split_by_site_is_disjoint() -> None:
    rows = [
        Example(page_id="p1", kind="plain", mode="do", query="a", target_id=0),
        Example(page_id="p2", kind="plain", mode="do", query="b", target_id=0),
        Example(page_id="p3", kind="plain", mode="do", query="c", target_id=0),
    ]
    sites = {"p1": "one.example", "p2": "two.example", "p3": "one.example"}
    train, dev = split_by_site(rows, sites, dev_percent=50, seed=0)
    train_sites = {sites[e.page_id] for e in train}
    dev_sites = {sites[e.page_id] for e in dev}
    assert not (train_sites & dev_sites)


def test_exact_agentq_leakage_audit(tmp_path: Path) -> None:
    examples = [
        Example(page_id="train-p", kind="plain", mode="do", query="My Account link", target_id=0),
        Example(page_id="eval-p", kind="plain", mode="do", query="other", target_id=0),
        Example(page_id="train-p2", kind="plain", mode="do", query="View Order link for 000000148", target_id=0),
    ]
    path = tmp_path / "train.jsonl"
    write_examples(examples, path)
    keys = EvalKeys(page_ids={"eval-p"}, sites={"shop.example"}, queries={norm_query("view order link for 000000148")})
    result = audit_examples([path], keys=keys, page_index={"train-p": "train.example", "train-p2": "other.example"})
    assert not result["ok"]
    assert result["overlap_counts"] == {"page_ids": 1, "sites": 0, "queries": 1}
    assert "eval-p" in result["overlaps"]["page_ids"]


def test_agentq_files_have_zero_eval_overlap_if_built() -> None:
    train = Path("data/agentq/train.jsonl")
    dev = Path("data/agentq/dev.jsonl")
    if not train.exists():
        return  # unit-test environment before the corpus build; the built artifact has its own audit output
    result = audit_examples([train, dev])
    assert result["ok"], json.dumps(result["overlaps"], indent=2, sort_keys=True)


def test_agentq_rerank50_matches_gate_batch_rerank50() -> None:
    import numpy as np

    from tools.grounding_gate import Dataset, GroundingExample, model_rankings_batch
    from tools.evaluate_agentq import model_rerank50_batch

    class Scorer:
        def score_pairs(self, pairs):
            return np.asarray([(len(p[0] + p[1]) * 7 + len(p[1])) % 17 for p in pairs], dtype=float)

    elements = [element(i, "button" if i % 2 else "link", f"Control {i}", f"row {i}") for i in range(60)]
    p = page("p", "shop.example", elements)
    examples = [GroundingExample(f"e{i}", "p", f"perform unobtainium workflow {i}") for i in range(3)]
    dataset = Dataset("synthetic", "web", examples, {"p": p}, "test")
    batched, _ = model_rankings_batch(dataset, Scorer())
    rerank, bypassed, scored = model_rerank50_batch(dataset, Scorer())
    assert [r.ids for r in rerank] == [r.ids for r in batched["rerank50"]]
    assert bypassed == 0
    assert scored == 3 * 50


def test_resolve_action_target_remaps_changed_ids_and_rejects_ambiguity() -> None:
    from tools.build_agentq import resolve_action_target

    p = page("p", "shop.example", [
        element(0, "link", "Home", "", "/"),
        element(1, "link", "View Order", "000000148", "/order/148"),
        element(2, "link", "View Order", "000000149", "/order/149"),
    ])
    pair = {"target_id": 0, "action_result": "clicked link 'View Order'\nurl: x"}
    target, resolution = resolve_action_target(p, pair)
    assert resolution == "label-ambiguous" and target is None
    unique = page("p2", "shop.example", [element(0, "link", "Home", "", "/"), element(1, "link", "Docs", "", "/docs")])
    target, resolution = resolve_action_target(unique, {"target_id": 0, "action_result": "clicked link 'Docs'\nurl: x"})
    assert resolution == "label-remap" and target is not None and target.id == 1


def test_agentq_eval_keys_cover_entire_webarena_benchmark() -> None:
    from tools.agentq_leakage import eval_keys

    required = [Path("runs/grounding/webarena-dev-examples.jsonl"),
                Path("runs/webarena/webarena-verified/assets/dataset/webarena-verified.json")]
    if not all(path.exists() for path in required):
        pytest.skip("requires ignored WebArena evaluation artifacts")
    keys = eval_keys()
    assert keys.counts["webarena-task-definitions"]["queries"] > 0
    assert keys.counts["webarena-verified-dataset"]["queries"] > 700
    assert keys.counts["webarena-agent-run-queries"]["queries"] > 0
    assert keys.counts["webarena-fresh-dev"]["queries"] > 0
    assert {"shopping", "shopping_admin"} <= keys.sites
