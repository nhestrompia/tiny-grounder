from __future__ import annotations

import json

import pytest

from tools.binder_dataset import write_jsonl
from tools.binder_llm_label import (
    REASON_CODES,
    fake_response,
    few_shot_examples,
    labels_by_key,
    parse_response_text,
    parse_responses,
    prompt_payload,
    validate_catalog_prompts,
)


def group_fixture():
    return {
        "id": "g", "task": "wa-119", "family": "250", "site": "shopping", "area": "unit", "url": "http://localhost:7770/unit",
        "collection": {"label": "Reviews", "kind": "grid", "columns": ["title", "rating"]},
        "coverage": {"matched": 2, "seen": 2},
        "rows": [
            {"key": "r1", "fields": {"title": {"text": "alpha review", "value": "alpha review"}, "rating": {"text": "4", "value": 4}}},
            {"key": "r2", "fields": {"title": {"text": "beta review", "value": "beta review"}, "rating": {"text": "2", "value": 2}}},
        ],
    }


def prompt_fixture():
    return prompt_payload(group_fixture())


def response_fixture(keys=("r1", "r2")):
    def labels(positive):
        return [
            {"row_key": keys[0], "include": positive, "abstain": False,
             "reason_code": "constraint_satisfied" if positive else "constraint_not_met"},
            {"row_key": keys[1], "include": not positive, "abstain": False,
             "reason_code": "constraint_satisfied" if not positive else "constraint_not_met"},
        ]
    return {"goals": [
        {"goal_id": "g1", "goal": "Find the review that says alpha.", "row_labels": labels(True)},
        {"goal_id": "g2", "goal": "Find the review that does not say alpha.", "row_labels": labels(False)},
    ]}


def test_prompt_and_fake_responder_round_trip(tmp_path):
    prompt = prompt_fixture()
    fake = fake_response(prompt)
    parsed = parse_response_text(json.dumps(fake["response"]))
    assert [item["goal_id"] for item in parsed["goals"]] == ["g1", "g2"]
    labels = labels_by_key(parsed["goals"][0], prompt)
    assert labels["r1"]["include"] is True
    assert labels["r2"]["include"] is False
    prompts, responses = tmp_path / "prompts.jsonl", tmp_path / "responses.jsonl"
    write_jsonl(prompts, [prompt])
    write_jsonl(responses, [fake])
    records = parse_responses(prompts, responses)
    assert len(records) == 4
    assert records[0]["source"] == "llm"
    assert {record["goal"] for record in records} == {goal["goal"] for goal in fake["response"]["goals"]}
    assert {record["group_id"].rsplit(":", 1)[-1] for record in records} == {"1", "2"}


def test_prompt_embeds_multi_goal_schema_and_synthetic_few_shots():
    prompt = prompt_fixture()
    body = json.loads(prompt["prompt"])
    assert body["response_schema"]["required"] == ["goals"]
    assert 2 <= len(body["few_shot_examples"]) <= 2
    assert all(item["example_id"] and not str(item["example_id"]).startswith("wa-") for item in body["few_shot_examples"])
    assert "compatible" in json.dumps(body["few_shot_examples"]).casefold()
    assert len(body["rows"]) == 2


def test_few_shot_outputs_are_schema_valid_and_reason_codes_fixed():
    assert len(REASON_CODES) == len(set(REASON_CODES))
    for example in few_shot_examples():
        parsed = parse_response_text(json.dumps(example["output"]))
        assert parsed["goals"][0]["row_labels"]
        for goal in parsed["goals"]:
            assert {label["reason_code"] for label in goal["row_labels"]} <= set(REASON_CODES)


def test_strict_response_parser_rejects_markdown_and_unknown_top_level_keys():
    with pytest.raises(ValueError, match="strict JSON"):
        parse_response_text('```json\n{"goals": []}\n```')
    with pytest.raises(ValueError, match="only goals"):
        parse_response_text(json.dumps({"goals": [], "extra": True}))
    response = response_fixture()
    response["goals"][0]["row_labels"][0]["extra"] = 1
    with pytest.raises(ValueError, match="invalid keys"):
        parse_response_text(json.dumps(response))


def test_response_must_cover_exact_prompt_rows_for_each_goal():
    prompt = prompt_fixture()
    response = response_fixture()
    response["goals"][0]["row_labels"] = response["goals"][0]["row_labels"][:1]
    with pytest.raises(ValueError, match="omits"):
        labels_by_key(response["goals"][0], prompt)
    response["goals"][0]["row_labels"].append({"row_key": "bad", "include": False, "abstain": False, "reason_code": "constraint_not_met"})
    with pytest.raises(ValueError, match="unknown row key"):
        labels_by_key(response["goals"][0], prompt)
    duplicate = response_fixture()
    duplicate["goals"][0]["row_labels"].append(dict(duplicate["goals"][0]["row_labels"][0]))
    with pytest.raises(ValueError, match="repeats"):
        labels_by_key(duplicate["goals"][0], prompt)


def test_response_requires_two_or_three_stable_goal_ids():
    payload = response_fixture()
    payload["goals"] = payload["goals"][:1]
    with pytest.raises(ValueError, match="2 or 3 goals"):
        parse_response_text(json.dumps(payload))
    payload = response_fixture()
    payload["goals"][1]["goal_id"] = "goal-two"
    with pytest.raises(ValueError, match="stable g1"):
        parse_response_text(json.dumps(payload))
    payload = response_fixture()
    payload["goals"][0]["wrong"] = True
    with pytest.raises(ValueError, match="only goal_id"):
        parse_response_text(json.dumps(payload))


def test_abstain_requires_null_include():
    payload = response_fixture()
    payload["goals"][0]["row_labels"][0].update({"include": True, "abstain": True})
    with pytest.raises(ValueError, match="include null"):
        parse_response_text(json.dumps(payload))


def test_non_abstain_response_cannot_have_null_include():
    payload = response_fixture()
    payload["goals"][0]["row_labels"][0]["include"] = None
    with pytest.raises(ValueError, match="non-abstaining"):
        parse_response_text(json.dumps(payload))


def test_response_parser_enforces_types_and_reason_code_ontology():
    payload = response_fixture()
    payload["goals"][0]["row_labels"][0]["include"] = 1
    with pytest.raises(ValueError, match="invalid keys or values"):
        parse_response_text(json.dumps(payload))
    payload = response_fixture()
    payload["goals"][0]["row_labels"][0]["confidence"] = "high"
    with pytest.raises(ValueError, match="invalid keys or values"):
        parse_response_text(json.dumps(payload))
    payload = response_fixture()
    payload["goals"][0]["row_labels"][0]["reason_code"] = "made_up_reason"
    with pytest.raises(ValueError, match="fixed ontology"):
        parse_response_text(json.dumps(payload))


def catalog_collection_fixture(row_count=24):
    rows = []
    for index in range(row_count):
        rows.append({"key": f"r{index}", "fields": {
            "title": {"text": f"Marketplace product title number {index}", "value": f"Marketplace product title number {index}"},
            "price": {"text": str(10 + index), "value": 10 + index},
            "rating": {"text": "4", "value": 4},
        }})
    return {
        "id": "catalog-group", "task": "crawl", "family": "shop_search", "site": "shopping", "area": "shop_search",
        "url": "http://localhost:7770/catalogsearch/result/?q=train",
        "collection": {"label": "Search results", "kind": "cards", "columns": ["title", "price", "rating", "review_count"]},
        "coverage": {"matched": row_count, "seen": row_count}, "rows": rows,
    }


def test_catalog_v2_prompt_is_strictly_aligned_and_validated():
    payload = prompt_payload(catalog_collection_fixture(), catalog_v2=True)
    summary = validate_catalog_prompts([payload])
    assert summary == {"collections": 1, "rows": 24, "max_rows": 24}
    body = json.loads(payload["prompt"])
    assert "compatible-with" in " ".join(body["goal_requirements"])
    assert [row["key"] for row in body["rows"]] == [row["key"] for row in payload["rows"]]


def test_catalog_v2_prompt_validation_rejects_shape_mismatch():
    payload = prompt_payload(catalog_collection_fixture(), catalog_v2=True)
    payload["collection"]["kind"] = "table"
    try:
        validate_catalog_prompts([payload])
    except ValueError as exc:
        assert "invalid catalog prompts" in str(exc)
    else:
        raise AssertionError("non-card catalog prompt should be rejected")
