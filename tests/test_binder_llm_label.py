from __future__ import annotations

import json

import pytest

from tools.binder_dataset import write_jsonl
from tools.binder_llm_label import fake_response, labels_by_key, parse_response_text, parse_responses, prompt_payload


def group_fixture():
    return {
        "id": "g", "task": "wa-119", "family": "250",
        "collection": {"label": "Reviews", "kind": "grid", "columns": ["title", "rating"]},
        "rows": [
            {"key": "r1", "fields": {"title": {"text": "alpha review", "value": "alpha review"}, "rating": {"text": "4", "value": 4}}},
            {"key": "r2", "fields": {"title": {"text": "beta review", "value": "beta review"}, "rating": {"text": "2", "value": 2}}},
        ],
    }


def prompt_fixture():
    return prompt_payload(group_fixture(), "Select rows whose title mentions 'alpha'.", 0)


def test_prompt_and_fake_responder_round_trip(tmp_path):
    prompt = prompt_fixture()
    fake = fake_response(prompt)
    parsed = parse_response_text(json.dumps(fake["response"]))
    labels = labels_by_key(parsed, prompt)
    assert labels["r1"]["include"] is True
    assert labels["r2"]["include"] is False
    prompts, responses = tmp_path / "prompts.jsonl", tmp_path / "responses.jsonl"
    write_jsonl(prompts, [prompt])
    write_jsonl(responses, [fake])
    records = parse_responses(prompts, responses)
    assert len(records) == 2
    assert records[0]["source"] == "llm"
    assert records[0]["group_id"] == prompt["group_id"]


def test_strict_response_parser_rejects_markdown_and_unknown_keys():
    with pytest.raises(ValueError, match="strict JSON"):
        parse_response_text('```json\n{"row_labels": []}\n```')
    with pytest.raises(ValueError, match="only row_labels"):
        parse_response_text('{"row_labels": [], "extra": true}')
    response = {"row_labels": [{"row_key": "r1", "include": True, "abstain": False, "reason_code": "x", "extra": 1}]}
    with pytest.raises(ValueError, match="invalid keys"):
        parse_response_text(json.dumps(response))


def test_response_must_cover_exact_prompt_rows():
    prompt = prompt_fixture()
    response = {"row_labels": [{"row_key": "r1", "include": True, "abstain": False, "reason_code": "x"}]}
    with pytest.raises(ValueError, match="omits"):
        labels_by_key(response, prompt)
    response["row_labels"].append({"row_key": "bad", "include": False, "abstain": False, "reason_code": "x"})
    with pytest.raises(ValueError, match="unknown row key"):
        labels_by_key(response, prompt)


def test_abstain_requires_null_include():
    payload = {"row_labels": [{"row_key": "r1", "include": True, "abstain": True, "reason_code": "unclear"}]}
    with pytest.raises(ValueError, match="include null"):
        parse_response_text(json.dumps(payload))


def test_non_abstain_response_cannot_have_null_include():
    payload = {"row_labels": [{"row_key": "r1", "include": None, "abstain": False, "reason_code": "unclear"}]}
    with pytest.raises(ValueError, match="non-abstaining"):
        parse_response_text(json.dumps(payload))


def test_response_parser_enforces_strict_json_schema_types():
    payload = {"row_labels": [{"row_key": "r1", "include": 1, "abstain": False, "reason_code": "x"}]}
    with pytest.raises(ValueError, match="invalid keys or values"):
        parse_response_text(json.dumps(payload))
    payload["row_labels"][0]["include"] = True
    payload["row_labels"][0]["confidence"] = "high"
    with pytest.raises(ValueError, match="invalid keys or values"):
        parse_response_text(json.dumps(payload))
