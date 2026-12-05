from tools.grounding_router import (
    blend_ids,
    bm25_top_margin,
    coverage_share,
    cv_r1,
    estimate_latency,
    hit_rank,
    make_family_folds,
    merge_shortlist,
    r1_decision,
    route_r1_ids,
    select_r1_tau,
)


def row(example_id="e", family="f", coverage=0.0, margin=0.0, unique_exact=False,
        rules=(1, 2, 3, 4), ettin=(3, 2, 1, 4), model_scored=True):
    return {
        "example_id": example_id,
        "family": family,
        "candidate_count": 4,
        "unique_exact": unique_exact,
        "coverage_label": coverage,
        "coverage_label_context": coverage,
        "bm25_margin": margin,
        "rules_ids": list(rules),
        "rules_scores": [4.0, 3.0, 2.0, 1.0],
        "bm25_ids": list(rules),
        "bm25_scores": [4.0, 3.0, 2.0, 1.0],
        "ettin_ids": list(ettin),
        "ettin_score_ids": list(ettin),
        "ettin_scores": [8.0, 4.0, 2.0, 1.0],
        "model_scored": model_scored,
    }


def test_coverage_and_bm25_margin_are_runtime_signals():
    assert coverage_share("click the Save button", "Save") == 1.0
    assert coverage_share("open quarterly invoice", "Open Invoice row Quarterly") == 1.0
    assert coverage_share("open quarterly invoice", "unrelated") == 0.0
    assert bm25_top_margin([10.0, 8.0]) == 0.2
    assert bm25_top_margin([10.0]) == 1.0
    assert bm25_top_margin([0.0, 0.0]) == 0.0


def test_r1_routes_unique_exact_to_rules_and_low_confidence_to_model():
    exact = row(unique_exact=True, coverage=0.0, rules=(1, 2), ettin=(2, 1), model_scored=False)
    assert not r1_decision(exact, 0.2, "coverage_label_context")
    assert route_r1_ids(exact, 0.2, "coverage_label_context") == [1, 2]
    weak = row(coverage=0.1, rules=(1, 2), ettin=(2, 1))
    assert r1_decision(weak, 0.2, "coverage_label_context")
    assert route_r1_ids(weak, 0.2, "coverage_label_context") == [2, 1]
    strong = row(coverage=0.8, rules=(1, 2), ettin=(2, 1))
    assert not r1_decision(strong, 0.2, "coverage_label_context")


def test_merged_shortlists_keep_rules_top1_and_fill_without_duplicates():
    merged = merge_shortlist([1, 2, 3, 4], [2, 5, 6, 1, 3, 4], 2, 1)
    assert merged[:3] == [1, 2, 5]
    assert len(merged) == len(set(merged)) == 6
    merged = merge_shortlist([1, 2, 3, 4], [1, 5, 6, 2, 3, 4], 1, 2)
    assert merged[:3] == [1, 5, 6]
    assert len(merged) == len(set(merged)) == 6


def test_blend_orders_scored_candidates_and_appends_unscored_lexical_tail():
    r = row(rules=(1, 2, 3, 4), ettin=(4, 3, 2, 1))
    r["rules_scores"] = [0.0, 0.0, 0.0, 0.0]
    r["ettin_score_ids"] = [3, 4]
    r["ettin_scores"] = [10.0, -10.0]
    assert blend_ids(r, 1.0, "rules") == [3, 4, 1, 2]


def test_tau_selection_prefers_accuracy_then_lower_invocation():
    rows = [row("a", coverage=1.0, rules=(1, 2), ettin=(2, 1)),
            row("b", coverage=0.0, rules=(1, 2), ettin=(2, 1))]
    truth = [
        {"absent": False, "rules_hit": 1, "ettin_hit": 2, "positives": {1}},
        {"absent": False, "rules_hit": None, "ettin_hit": 1, "positives": {2}},
    ]
    selected = select_r1_tau(rows, truth, [0, 1], "coverage_label_context", grid=(0.2, 0.8))
    assert selected["tau"] == 0.2
    assert selected["top3"] == 1.0
    assert selected["invocation_fraction"] == 0.5


def test_family_folds_are_grouped_and_cv_is_deterministic():
    rows = [row(f"e{i}", family=f"f{i}", coverage=0.0 if i else 1.0, rules=(1, 2), ettin=(2, 1)) for i in range(8)]
    truth = [
        {"absent": False, "rules_hit": None if i else 1, "ettin_hit": 1 if i else 2, "positives": {1 if i == 0 else 2}}
        for i in range(8)
    ]
    assignment, folds = make_family_folds(rows, 3)
    assert sorted(assignment) == [f"f{i}" for i in range(8)]
    assert sum(len(f) for f in folds) == 8
    first = cv_r1(rows, truth, "coverage_label_context", grid=(0.2, 0.8), n_folds=3)
    second = cv_r1(rows, truth, "coverage_label_context", grid=(0.2, 0.8), n_folds=3)
    assert first["final_tau"] == second["final_tau"]
    assert [f["chosen_on_train"] for f in first["folds"]] == [f["chosen_on_train"] for f in second["folds"]]
    assert len(first["ids"]) == len(rows)


def test_hit_rank_and_latency_mixture():
    assert hit_rank([4, 2, 1], {1}) == 3
    latency = {"rows": []}
    for policy, values in {"rules-strongest": {25: 1.0, 100: 2.0, 500: 4.0, 2000: 8.0},
                           "ettin-rerank50": {25: 10.0, 100: 20.0, 500: 30.0, 2000: 40.0}}.items():
        for candidates, p95 in values.items():
            latency["rows"].append({"policy": policy, "threads": 1, "candidates": candidates, "p95_ms": p95})
    rows = [row("a"), row("b")]
    rows[0]["candidate_count"] = 25
    rows[1]["candidate_count"] = 101
    estimate = estimate_latency(rows, [False, True], latency)
    assert estimate["ettin_fraction"] == 0.5
    assert estimate["max_ms"] == 34.0
    assert 1.0 < estimate["p95_ms"] <= 34.0
