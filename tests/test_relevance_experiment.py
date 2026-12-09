"""Check the source fence, contrastive batches, and offline metrics."""

import pytest

from grounder_tool.relevance import RelevanceCandidate
from tools.eval_relevance import METHODS, gate, lexical, metric
from tools.relevance_data import hard_negatives, query_overlap, validate_queries, verify_fence
from tools.train_relevance import batches, calibration, contrastive_inputs


def test_fence_rejects_held_out_site_and_cross_site_redirect():
    probes = [{"source": "https://docs.python.org/example"}]
    capture = {"source": "https://go.dev/doc/", "split": "train",
               "page": {"url": "https://go.dev/doc/", "page_id": "go.dev-0", "site": "go.dev"}}
    verify_fence(probes, [capture])
    with pytest.raises(ValueError, match="fence"):
        verify_fence([{"source": "https://go.dev/another-page"}], [capture])
    with pytest.raises(ValueError, match="fence"):
        verify_fence(probes, [{**capture, "page": {**capture["page"], "url": "https://docs.python.org/example"}}])
    with pytest.raises(ValueError, match="fence"):
        verify_fence(probes, [{**capture, "split": "validation"}])


def item(ident, label, context="", role="button"):
    return {"id": ident, "label": label, "role": role, "context": context}


def test_query_styles_and_overlap_count():
    selected = [item("p", "Edit address")]
    queries = [{"id": "p", "literal": "Click Edit address", "paraphrase": "Change where mail goes",
                "goal": "Update the destination for my deliveries"}]
    validate_queries({"queries": queries}, selected, False)
    with pytest.raises(ValueError, match="nonliteral"):
        validate_queries({"queries": [{**queries[0], "paraphrase": "Use Edit address now"}]}, selected, False)
    result = query_overlap(["Edit address", "Show account preferences"],
                           ["edit ADDRESS!", "Show account preference", "Use a new address"])
    assert (result["exact"], result["near_including_exact"]) == (1, 2)


def test_contrastive_batch_keeps_hard_negatives_and_masks_same_label():
    positive = item("p", "Email alerts", "Account")
    same = item("same", "EMAIL ALERTS", "Notifications")
    sibling = item("s", "SMS alerts", "Account")
    unrelated = item("u", "Delete log")
    assert hard_negatives("change alert address", positive, [positive, same, unrelated, sibling]) == [sibling, unrelated]
    passages, targets, skipped = contrastive_inputs([
        ("change alert address", positive, [sibling]),
        ("change where notifications go", same, [unrelated]),
    ])
    assert targets == [0, 2]
    assert passages == ["button | Email alerts | Account", "button | SMS alerts | Account",
                        "button | EMAIL ALERTS | Notifications", "button | Delete log | "]
    assert skipped == [[False, False, True, False], [True, False, False, False]]
    rows = list(range(16))
    assert list(batches(rows, 4, 41, 0)) == list(batches(rows, 4, 41, 0))
    assert list(batches(rows, 4, 41, 0)) != list(batches(rows, 4, 41, 1))


def test_calibration_requires_correct_hits_and_rejects_absent_queries():
    thresholds = calibration([(True, 0.9, 0.7), (True, 0.99, None), (False, 0.6, None)])
    assert thresholds["threshold"] == 0.7
    assert thresholds["positive_recall5"] == 0.5
    assert thresholds["absent_rejected"] == 1


def test_rank_replay_metrics_measure_multiple_targets_and_within_call_auc():
    rows = [
        {"call": "find", "relevant_ids": ["a", "b"], "rankings": {"m": (["c", "a"], 0.6)}},
        {"call": "find", "relevant_ids": [], "rankings": {"m": (["z"], 0.6)}},
        {"call": "open", "relevant_ids": [], "rankings": {"m": ([], 1.0)}},
    ]
    assert metric(rows, "m") == {"positive": 1, "absent": 2, "recall5": 50, "recall10": 50,
                                  "mrr": 50, "abstention_auc": 50, "auc_pairs": 1}
    exact, _, _, _ = lexical("email alerts", [RelevanceCandidate("Email alerts history", "link", "Email alerts"),
                                             RelevanceCandidate("Email alerts", "button", "")])
    assert exact == [1, 0]


def test_gate_rejects_missing_cohorts_and_requires_uncached_routed_latency():
    rank = {method: (["a"], 1) for method in (*METHODS, "gated_tuned_int8")}
    rows = [{"call": "find", "origin": "fresh", "rule": {"status": "absent"}, "slice": "literal",
             "relevant_ids": ["a"], "rankings": rank}]
    result = gate(rows, {"tuned_int8": 24_000_000},
                  {"tuned_int8": {"gated_fresh_revision": {"p95": 10}, "model_routed_fresh_revision": {"p95": 60}}})
    assert result["verdict"] == "FAIL"
    assert not result["latency_pass"]
    assert result["cohorts"]["literal"]["recall5"]["pass"]
    assert not result["cohorts"]["snapshot_over_budget"]["recall5"]["pass"]


def test_parse_queries_filters_label_echoing_agent_style():
    from tools.label_relevance_v2 import parse_queries
    rows = parse_queries(
        '{"queries":[["p","Edit address","Change where mail goes","Where can I update my shipping destination?","Edit address now"]]}',
        [item("p", "Edit address")],
        False,
    )
    assert rows == [
        {"query": "Edit address", "id": "p", "style": "literal"},
        {"query": "Change where mail goes", "id": "p", "style": "paraphrase"},
        {"query": "Where can I update my shipping destination?", "id": "p", "style": "goal"},
    ]
