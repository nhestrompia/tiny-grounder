import json
from pathlib import Path

import numpy as np

from grounder.records import Cell, Collection, Element, Page, Row
from tools.grounding_gate import (
    Candidate,
    GroundingExample,
    Ranked,
    TargetSpec,
    bm25_scores,
    candidates_from_page,
    clustered_paired_bootstrap,
    label_ambiguity,
    map_target,
    model_rank,
    normalized_label,
    parse_agent_calls,
    parse_digest_elements,
    parse_snapshot_refs,
    rank_rules,
    resolve_clipped_url,
    summarize_rows,
    synthetic_candidates,
    target_specs_for_call,
    unique_exact_match,
    zero_overlap,
)


def page_with_collection():
    elements = [
        Element(1, "button", "Add", "row one", checked=False, enabled=True),
        Element(2, "textbox", "", "search area", enabled=False),
    ]
    row = Row("r1", cells=[Cell("name", "Alpha row"), Cell("price", "$10")], actions=[1])
    page = Page("p", "https://x", "x", "t", [100, 100], [100, 100], elements,
                collections=[Collection("c", "table", "Products", rows=[row])])
    return page


def test_shared_candidate_representation_has_row_state_and_action():
    candidates = candidates_from_page(page_with_collection())
    first = candidates[0]
    assert first.role == "button"
    assert first.label == "Add"
    assert "Alpha row" in first.context
    assert "unchecked" in first.state
    assert first.action == "click"
    assert candidates[1].action == "type"
    assert candidates[1].state == "disabled"


def test_rules_exact_then_role_then_row_context():
    candidates = candidates_from_page(page_with_collection())
    candidates.append(Candidate(3, "button", "Add", "completely unrelated", "", "click"))
    ranked = rank_rules("click the Add button", candidates)
    assert ranked.ids[:2] == [1, 3]  # row-context BM25 breaks the exact-label tie
    textbox = [c for c in candidates if c.role == "textbox"][0]
    ranked = rank_rules("type in the text field", candidates)
    assert ranked.ids[0] == textbox.id


def test_unique_exact_match_bypasses_model():
    candidates = [Candidate(1, "button", "Save", "", "", "click"), Candidate(2, "button", "Cancel", "", "", "click")]

    class FailingScorer:
        def score_pairs(self, pairs):
            raise AssertionError("model must not run for a unique exact match")

    example = GroundingExample("e", "p", "click Save")
    ranked, bypassed = model_rank(example, candidates, FailingScorer())
    assert bypassed
    assert ranked.ids[0] == 1
    assert unique_exact_match(example.formatted_query, candidates) == 0


def test_rerank_scores_only_prefiltered_candidates():
    candidates = synthetic_candidates(80)
    seen = []

    class Scorer:
        def score_pairs(self, pairs):
            seen.extend(pairs)
            return np.arange(len(pairs), dtype=float)

    example = GroundingExample("e", "p", "no exact lexical overlap")
    model_rank(example, candidates, Scorer(), prefilter=50)
    assert len(seen[0]) == 0 or len(seen) == 50


def test_bm25_empty_inputs_are_zero():
    assert bm25_scores("", ["", "x"]).tolist() == [0.0, 0.0]
    assert bm25_scores("query", []).tolist() == []


def test_target_mapping_normalizes_labels_and_uses_row_context():
    candidates = [
        Candidate(1, "link", "View Order", "000000170 Jan 1 $10", "", "click", "/sales/order/view/order_id/170/"),
        Candidate(2, "link", "View Order", "000000180 Feb 1 $20", "", "click", "/sales/order/view/order_id/180/"),
    ]
    target = TargetSpec("click", " View Order for order 000000180 ", "link")
    target_id, method, equivalents = map_target(candidates, target)
    assert target_id == 2
    assert "context" in method
    assert equivalents == [2]
    assert normalized_label("\ue000 Sales*") == "sales"


def test_target_mapping_ambiguous_and_absent_are_misses():
    candidates = [Candidate(1, "button", "Add to Cart", "alpha", "", "click"),
                  Candidate(2, "button", "Add to Cart", "beta", "", "click")]
    target_id, method, _ = map_target(candidates, TargetSpec("click", "Add to Cart", "button"))
    assert target_id is None
    assert method == "ambiguous_2"
    target_id, method, _ = map_target(candidates, TargetSpec("click", "Missing", "button"))
    assert target_id is None
    assert method == "label_absent"


def test_digest_and_snapshot_target_parsing():
    digest = "url: http://x\n12|button|Save|Form row|score=0.900\n13|link|Cancel|Form row|score=0.100"
    assert parse_digest_elements(digest)[12] == {"role": "button", "label": "Save", "context": "Form row"}
    snapshot = """### Page
```yaml
  - link \" Sales\" [ref=e10] [cursor=pointer]:
    - /url: \"#\"
  - textbox \"From *\" [ref=f1e77]:
```"""
    refs = parse_snapshot_refs(snapshot)
    assert refs["e10"]["role"] == "link"
    assert refs["e10"]["label"] == " Sales"
    assert refs["e10"]["href"] == "#"
    assert refs["f1e77"]["role"] == "textbox"
    call = {"name": "browser_click", "args": {"target": "e10", "element": "Sales"}, "result": ""}
    specs = target_specs_for_call(call, snapshot)
    assert specs[0].label == " Sales"
    assert specs[0].href == "#"


def test_agent_parser_prefers_immediate_agent_written_query(tmp_path: Path):
    path = tmp_path / "agent.jsonl"
    rows = [
        {"type": "item.completed", "item": {"type": "agent_message", "text": "I will open the report."}},
        {"type": "item.started", "item": {"type": "mcp_tool_call", "tool": "find", "arguments": {"query": "Reports menu"}}},
        {"type": "item.started", "item": {"type": "mcp_tool_call", "tool": "click", "arguments": {"id": 7}}},
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows))
    calls = parse_agent_calls(path)
    assert calls[-1]["subgoal"] == "Reports menu"
    assert calls[-1]["subgoal_source"] == "find_query"


def test_clipped_url_recovers_unique_navigation():
    navigations = ["http://localhost:7780/admin/reports/report_sales/bestsellers/"]
    assert resolve_clipped_url("http://localhost:7780/admin/reports/report_sales/best…", navigations) == navigations[0]
    assert resolve_clipped_url("http://x", navigations) == "http://x"


def test_metrics_slices_and_unmappable_count_as_misses():
    rows = [
        {"top1": True, "top3": True, "unmappable": False, "absent": False, "zero_overlap": False, "ambiguous_label": False, "false_positive": False},
        {"top1": False, "top3": False, "unmappable": True, "absent": False, "zero_overlap": True, "ambiguous_label": True, "false_positive": False},
    ]
    summary = summarize_rows(rows)
    assert summary["n"] == 2
    assert summary["top1"] == 0.5
    assert summary["top3"] == 0.5
    assert summary["unmappable"] == 1
    assert summary["zero_overlap"]["n"] == 1
    assert summary["ambiguous_label"]["n"] == 1
    assert zero_overlap("remove the error", "Save")
    assert not zero_overlap("click save", "Save")


def test_clustered_bootstrap_is_deterministic_and_paired():
    rows_a = [
        {"id": "1", "family": "f1", "top1": True, "top3": True},
        {"id": "2", "family": "f1", "top1": False, "top3": False},
        {"id": "3", "family": "f2", "top1": True, "top3": True},
    ]
    rows_b = [
        {"id": "1", "family": "f1", "top1": False, "top3": True},
        {"id": "2", "family": "f1", "top1": False, "top3": False},
        {"id": "3", "family": "f2", "top1": False, "top3": False},
    ]
    first = clustered_paired_bootstrap(rows_a, rows_b, rounds=100, seed=0)
    second = clustered_paired_bootstrap(rows_a, rows_b, rounds=100, seed=0)
    assert first == second
    assert first["clusters"] == 2
    assert first["delta"] == 1 / 3
    assert first["ci_low"] <= first["delta"] <= first["ci_high"]


def test_label_ambiguity():
    candidates = [Candidate(1, "button", "Save", "", "", "click"), Candidate(2, "button", "save", "", "", "click")]
    assert label_ambiguity(candidates, "Save") is True
    assert label_ambiguity(candidates[:1], "Save") is False
    assert label_ambiguity(candidates, "Missing") is None


def test_batched_model_rankings_match_single_example_policy():
    from grounder.records import Page
    from tools.grounding_gate import Dataset, model_rankings_batch

    class Scorer:
        def score_pairs(self, pairs):
            return np.asarray([(len(p[0] + p[1]) * 7 + len(p[1])) % 17 for p in pairs], dtype=float)

    elements = [Element(i, "button" if i % 2 else "link", f"Control {i}", f"row {i}") for i in range(12)]
    page = Page("p", "https://x", "x", "t", [100, 100], [100, 100], elements)
    examples = [GroundingExample(f"e{i}", "p", f"perform unobtainium workflow {i}") for i in range(4)]
    dataset = Dataset("synthetic", "web", examples, {"p": page}, "test")
    batched, _ = model_rankings_batch(dataset, Scorer())
    for variant, prefilter in (("all", None), ("rerank50", 50)):
        for index, example in enumerate(examples):
            single, _ = model_rank(example, [c for c in candidates_from_page(page)], Scorer(), prefilter)
            assert batched[variant][index].ids == single.ids


def test_bootstrap_excludes_absent_targets_and_gate_is_plain(tmp_path: Path):
    from tools.grounding_gate import gate_verdict

    model = [
        {"id": "a", "family": "f", "top3": True, "absent": False},
        {"id": "null", "family": "f", "top3": False, "absent": True},
    ]
    base = [
        {"id": "a", "family": "f", "top3": False, "absent": False},
        {"id": "null", "family": "f", "top3": True, "absent": True},
    ]
    result = clustered_paired_bootstrap(model, base, rounds=20)
    assert result["delta"] == 1.0
    metrics = {"webarena-fresh-dev": {"intervals_vs_rules": {"ettin-rerank50": {"top3": {"delta": 0.06}}}}}
    latency = {"rows": [{"policy": "ettin-rerank50", "p95_ms": 20.0}]}
    verdict = gate_verdict(metrics, latency)
    assert verdict["verdict"] == "pass"
    assert verdict["mac_status"] == "pending"
