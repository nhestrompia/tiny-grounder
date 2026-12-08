from __future__ import annotations

import json

import pytest

from tools import binder_dataset

from tools.binder_dataset import (MAX_RENDER_CHARS, build_split, check_record_leakage, disambiguate_matches,
                                  harvest_group, render_input, validate_record, validate_records)
from tools.binder_synth import generate_synthetic_records


def split_fixture():
    return {
        "evaluation_families": ["222"],
        "train_eligible_tasks": {"wa-119": {"family": "250"}},
        "heldout_eval_tasks": {"wa-21": {"family": "222"}},
    }


def record_fixture(**overrides):
    rec = {
        "id": "r1", "source": "teacher", "family": "250", "task": "wa-119", "goal": "find review",
        "subgoal": "", "output_schema": {"type": "array"},
        "collection": {"label": "Reviews", "kind": "grid", "columns": ["title", "rating"]},
        "row": {"key": "1", "fields": {"title": {"text": "Good", "value": "Good"}, "rating": {"text": "4", "value": 4}}},
        "label": {"include": True, "abstain": False, "reason_code": "fixture"}, "group_id": "g1",
    }
    rec.update(overrides)
    return rec


def test_leakage_fence_blocks_heldout_family_and_unknown_task():
    split = split_fixture()
    check_record_leakage(record_fixture(), split)
    with pytest.raises(ValueError, match="held-out family"):
        check_record_leakage(record_fixture(family="222", task="wa-21"), split)
    with pytest.raises(ValueError, match="not a train-eligible"):
        check_record_leakage(record_fixture(task="wa-999"), split)
    check_record_leakage(record_fixture(source="synthetic", family="synthetic:x", task="x"), split)


def test_computed_split_contains_gate_and_local_eval_families():
    from pathlib import Path

    if not (Path(__file__).resolve().parents[1] / "runs/webarena/split/split.json").exists():
        pytest.skip("needs the local WebArena dev split (gitignored runs/ artifact)")
    split = build_split()
    assert split["heldout_eval_tasks"]["wa-26"]["family"] == "222"
    assert split["heldout_eval_tasks"]["wa-386"]["family"] == "1355"
    assert split["heldout_eval_tasks"]["wa-203"]["family"] == "366"
    assert "wa-119" in split["train_eligible_tasks"]
    assert set(split["evaluation_families"]) == {"1355", "1356", "138", "139", "147", "155", "169", "172", "204", "207", "222", "248", "270", "279", "285", "366"}


def test_record_schema_and_renderer_truncates_deterministically():
    rec = record_fixture()
    rec["row"]["fields"]["title"]["text"] = "x" * 1000
    validate_record(rec)
    rendered = render_input(rec)
    assert "goal: find review [SEP]" in rendered
    assert "title:" in rendered and len(rendered) <= MAX_RENDER_CHARS
    assert rendered == render_input(rec)


def test_validate_records_rejects_bad_abstain_shape():
    bad = record_fixture(id="x")
    bad["label"] = {"include": True, "abstain": True, "reason_code": "bad"}
    with pytest.raises(ValueError, match="abstaining"):
        validate_records([bad])


def test_teacher_overlap_heuristic_unique_positive_and_ambiguous_drop():
    rows = [
        {"key": "a", "fields": {"title": {"text": "Exact Answer", "value": "Exact Answer"}}},
        {"key": "b", "fields": {"title": {"text": "other", "value": "other"}, "rating": {"text": "4", "value": 4}}},
        {"key": "c", "fields": {"title": {"text": "another", "value": "another"}, "rating": {"text": "4", "value": 4}}},
    ]
    answers = [{"path": "x", "value": "Exact Answer", "norm": "exact answer"}, {"path": "y", "value": 4, "norm": "4"}]
    positive, ambiguous = disambiguate_matches(rows, answers)
    assert positive == {"a"}
    assert ambiguous == {"b", "c"}


def test_teacher_substring_requires_unique_long_overlap():
    rows = [
        {"key": "a", "fields": {"title": {"text": "prefix shared long answer suffix", "value": "x"}}},
        {"key": "b", "fields": {"title": {"text": "other shared long answer suffix", "value": "y"}}},
    ]
    answers = [{"path": "x", "value": "shared long answer suffix", "norm": "shared long answer suffix"}]
    positive, ambiguous = disambiguate_matches(rows, answers)
    assert positive == set()
    assert ambiguous == {"a", "b"}


def test_generated_records_validate_and_have_no_eval_family():
    records = generate_synthetic_records(count=80, seed=1)
    validate_records(records)
    assert records
    assert all(str(rec["family"]).startswith("synthetic:") for rec in records)
    assert any(rec["label"]["abstain"] for rec in generate_synthetic_records(count=200, seed=1))


def test_numeric_strings_match_currency_and_plain_numbers():
    rows = [{"key": "n", "fields": {"price": {"text": "$148.80", "value": "$148.80"}}}]
    answers = [{"path": "x", "value": 148.8, "norm": "148.8"}]
    positive, ambiguous = disambiguate_matches(rows, answers)
    assert positive == {"n"}
    assert ambiguous == set()


def test_leakage_fence_fail_closed_for_mislabeled_sources():
    split = split_fixture()
    with pytest.raises(ValueError, match="benchmark task"):
        check_record_leakage(record_fixture(source="synthetic", family="synthetic:x", task="wa-21"), split)
    with pytest.raises(ValueError, match="no WebArena"):
        check_record_leakage(record_fixture(source="llm", task=""), split)


def read_rows_payload() -> str:
    return json.dumps({
        "surface": "web-1", "kind": "read_rows",
        "data": {"headers": ["name"], "rows": [["Synthetic review title"]],
                 "row_keys": ["r1"], "scope": {"label": "reviews", "columns": ["name"]},
                 "coverage": {"row_count": 1}},
    })


def write_jsonl(path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_agent_read_rows_events_claude_and_codex(tmp_path) -> None:
    inner = read_rows_payload()
    claude = tmp_path / "claude.agent.jsonl"
    write_jsonl(claude, [
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "mcp__ui__read_rows", "input": {"subgoal": "reviews"}}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": json.dumps({"result": inner})}]}},
    ])
    events = list(binder_dataset.agent_read_rows_events(claude))
    assert len(events) == 1
    assert events[0]["args"] == {"subgoal": "reviews"}
    assert json.loads(events[0]["result"])["data"]["rows"] == [["Synthetic review title"]]

    codex = tmp_path / "codex.agent.jsonl"
    write_jsonl(codex, [{"type": "item.completed", "item": {
        "type": "mcp_tool_call", "tool": "read_rows", "arguments": {"subgoal": "reviews"},
        "error": None, "result": {"content": [{"type": "text", "text": inner}]}}}])
    events = list(binder_dataset.agent_read_rows_events(codex))
    assert len(events) == 1
    assert json.loads(events[0]["result"])["data"]["row_keys"] == ["r1"]


def test_teacher_harvest_drops_groups_without_verifiable_row_provenance():
    rows = [{"key": "a", "fields": {"order": {"text": "170", "value": 170}}},
            {"key": "b", "fields": {"order": {"text": "171", "value": 171}}}]
    base = {"goal": "Get the order number of my most recent cancelled order", "source": "teacher",
            "family": "250", "task": "wa-119", "subgoal": "", "output_schema": None,
            "collection": {"label": "Orders", "kind": "table", "columns": ["order"]}, "coverage": {}, "group_id": "g"}
    answers = [{"path": "[0]", "value": "999", "norm": "999"}]
    out, stats = harvest_group(base, rows, answers)
    assert out == []
    assert stats["provenance_risk_rows_dropped"] == 2

    ordinary = {**base, "goal": "Get the order number of the cancelled order"}
    out, stats = harvest_group(ordinary, rows, answers)
    assert [rec["label"]["include"] for rec in out] == [False, False]

    out, stats = harvest_group(ordinary, rows, [])
    assert out == []
    assert stats["no_answer_rows_dropped"] == 2

    positive_answer = [{"path": "[0]", "value": "170", "norm": "170"}]
    out, stats = harvest_group(base, rows, positive_answer)
    assert [rec["row"]["key"] for rec in out] == ["a"]
    assert out[0]["label"]["include"] is True
    assert stats["provenance_risk_rows_dropped"] == 1


def test_validate_records_rejects_null_include_without_abstain():
    bad = record_fixture(id="x")
    bad["label"] = {"include": None, "abstain": False, "reason_code": "bad"}
    with pytest.raises(ValueError, match="non-abstaining"):
        validate_records([bad])


def test_renderer_deduplicates_text_and_enriches_structured_values():
    rec = record_fixture()
    rec["row"]["fields"] = {
        "plain": {"text": "19", "value": 19, "unit": None, "state": {}},
        "money": {"text": "$350.42", "value": {"currency": "USD", "value": 350.42}, "unit": None, "state": {}},
    }
    rendered = render_input(rec)
    assert "plain: 19" in rendered
    assert "19; 19" not in rendered
    assert "money: $350.42 (currency=USD)" in rendered


def test_renderer_compacts_coverage_so_row_evidence_remains_visible():
    rec = record_fixture()
    rec["coverage"] = {"complete": True, "seen": 351, "total": 351, "end_evidence": "x" * 1000,
                       "ui": {"url": "y" * 1000}, "state": "loaded"}
    rendered = render_input(rec)
    assert "seen=351" in rendered
    assert "end_evidence" not in rendered and "ui" not in rendered
    assert "row key: 1" in rendered


def test_renderer_orders_row_fields_by_collection_schema():
    rec = record_fixture()
    rec["collection"]["columns"] = ["rating", "title"]
    rec["row"]["fields"] = {"title": {"text": "Title", "value": "Title"}, "rating": {"text": "4", "value": 4}}
    rendered = render_input(rec)
    assert rendered.index("rating: 4") < rendered.index("title: Title")


def test_renderer_token_types_mark_row_payload_as_second_segment():
    from grounder_tool.server.binder_render import row_segment_token_types
    sep = 102
    ids = [101, 11, sep, 12, sep, 13, sep, 14, sep, 15, sep, 16, 17, sep]
    assert row_segment_token_types(ids, sep) == [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1]


def test_label_consistency_drops_contradictory_reason_codes():
    from tools.binder_dataset import drop_inconsistent_labels

    def row(include, abstain, reason):
        return {"label": {"include": include, "abstain": abstain, "reason_code": reason}, "source": "llm"}

    rows = [
        row(True, False, "constraint_not_met"),
        row(False, False, "insufficient_evidence"),
        row(None, True, "constraint_satisfied"),
        row(True, False, "constraint_satisfied"),
        row(False, False, "product_type_mismatch"),
        row(None, True, "ambiguous_row"),
    ]
    kept, counts = drop_inconsistent_labels(rows)
    assert kept == rows[3:]
    assert counts["dropped"] == 3
    assert counts["include_with_negative_reason"] == 1
    assert counts["exclude_with_positive_or_abstain_reason"] == 1
    assert counts["abstain_with_decisive_reason"] == 1


def test_legacy_listing_view_crawl_records_are_dropped_by_fence_cleaning(tmp_path, monkeypatch):
    from tools import binder_dataset
    from tools.binder_dataset import drop_fenced_crawl_records
    from tools.binder_url_fence import fence_url_reason, load_fence

    binder_dir = tmp_path / "binder"
    binder_dir.mkdir()
    (binder_dir / "eval-url-fence.json").write_text(json.dumps({
        "canonical_urls": ["localhost:7770/fenced-product.html"],
        "search_queries": [], "product_ids": [], "order_ids": [], "category_ids": [], "entity_ids": [],
    }), encoding="utf-8")
    monkeypatch.setattr(binder_dataset, "BINDER_DIR", binder_dir)
    fenced_url = "http://localhost:7770/fenced-product.html?product_list_order=price&product_list_dir=asc"
    fence = load_fence(binder_dir / "eval-url-fence.json")
    assert fence_url_reason(fenced_url, fence) == "canonical_url"
    record = {"source": "llm", "family": "crawl", "url": fenced_url, "area": "shop_category_sort", "row": {"key": "x", "fields": {}}}
    kept, stats = drop_fenced_crawl_records([record])
    assert kept == []
    assert stats["dropped"] == 1
