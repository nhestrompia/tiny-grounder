from __future__ import annotations

import pytest

from tools.train_binder import class_weights, collection_group, label_state, query_family, source_weight, split_records


def record(source="llm", group="llm:abc", area="shop_search", url="", label=True, family="crawl", near=""):
    return {
        "source": source, "group_id": group, "area": area, "url": url, "family": family,
        "near_miss_type": near, "label": {"include": label, "abstain": False, "reason_code": "x"},
    }


def test_llm_collection_group_removes_goal_suffix():
    assert collection_group(record(group="llm:abc:2")) == "llm:abc"
    assert collection_group(record(source="synthetic", group="synth:x:2")) == "synth:x:2"


def test_query_family_uses_normalized_search_query():
    row = record(url="http://shop/catalogsearch/result/?q=Water+Flosser+Plus")
    assert query_family(row) == "water flosser plus"
    assert query_family(record(area="shop_category", url="http://shop/cat.html")) == ""


def test_source_weights_follow_teacher_confidence_policy():
    positive = record(source="teacher", family="249", label=True)
    negative = record(source="teacher", family="249", label=False)
    customer_negative = record(source="teacher", family="364", label=False)
    assert source_weight(positive) == 0.5
    assert source_weight(negative) == 0.25
    assert source_weight(customer_negative) == 0.125
    assert source_weight(record(source="synthetic")) == 1.0
    hard_negative = record(source="synthetic", label=False, near="price_threshold")
    assert source_weight(hard_negative) == 2.5


def test_class_weights_upweight_minority_include_and_abstain():
    rows = [record(label=True)] + [record(label=False) for _ in range(7)]
    rows[1]["label"]["abstain"] = True
    rows[1]["label"]["include"] = None
    weights = class_weights(rows)
    assert weights["include"] > weights["exclude"]


def test_split_never_separates_goals_from_same_llm_collection():
    rows = []
    for index in range(30):
        rows.extend([
            record(group=f"llm:g{index}:1", area="shop_search", url=f"http://x/?q=q{index}"),
            record(group=f"llm:g{index}:2", area="shop_search", url=f"http://x/?q=q{index}"),
        ])
    train, validation, summary = split_records(rows, 7, 0.2)
    train_groups = {collection_group(row) for row in train}
    validation_groups = {collection_group(row) for row in validation}
    assert train_groups.isdisjoint(validation_groups)
    assert summary["validation_groups"] == len(validation_groups)
    assert all(label_state(row) in {"include", "exclude", "abstain"} for row in rows)


def test_select_confidence_threshold_prefers_validation_f1_operating_point():
    import numpy as np
    from tools.train_binder import select_confidence_threshold
    logits = np.array([[0.0, 3.0, -2.0], [3.0, 0.0, -2.0], [0.0, 0.4, 0.0], [0.0, 0.5, 0.0]], dtype=np.float32)
    labels = np.array([1, 0, 1, 0])
    report = select_confidence_threshold(logits, labels, 1.0)
    assert 0.34 <= report["selected"]["threshold"] <= 0.8
    assert report["selected"]["f1"] > 0
    assert len(report["curve"]) == 47


def test_scratch_tokenizer_is_fit_only_on_supplied_train_records(monkeypatch):
    pytest.importorskip("tokenizers")
    pytest.importorskip("transformers")
    import tools.train_binder as train_binder
    train_record = {"goal": "train only", "collection": {}, "coverage": {}, "row": {"key": "train", "fields": {}}}
    validation_record = {"goal": "validation must not be fitted", "collection": {}, "coverage": {}, "row": {"key": "validation", "fields": {}}}
    seen = []

    def fake_render(record):
        seen.append(record)
        return "goal: train only [SEP] row key: train"

    monkeypatch.setattr(train_binder, "render_input", fake_render)
    tokenizer = train_binder.train_scratch_tokenizer([train_record], 100, 1)
    assert seen == [train_record]
    assert validation_record not in seen
    assert tokenizer.convert_tokens_to_ids("[SEP]") is not None


def test_scratch_model_uses_requested_two_layer_h128_architecture():
    pytest.importorskip("torch")
    pytest.importorskip("transformers")
    from tools.train_binder import make_model, scratch_bert_config
    config = scratch_bert_config(16000, 320)
    model = make_model("unused", 4, 0.1, scratch_config=config)
    encoder = model.encoder.config
    assert encoder.num_hidden_layers == 2
    assert encoder.hidden_size == 128
    assert encoder.vocab_size == 16000
    assert encoder.type_vocab_size == 2
    assert sum(parameter.numel() for parameter in model.parameters()) < 3_000_000


def test_export_onnx_supplies_zero_token_types_when_tokenizer_omits_them(tmp_path, monkeypatch):
    torch = pytest.importorskip("torch")
    from tools.train_binder import export_onnx

    class TokenizerWithoutTokenTypes:
        def __call__(self, _texts, return_tensors=None, truncation=None, max_length=None, padding=None):
            return {"input_ids": torch.ones((1, max_length), dtype=torch.long),
                    "attention_mask": torch.ones((1, max_length), dtype=torch.long)}

    captured = {}

    def fake_export(_model, inputs, _path, **kwargs):
        captured["inputs"] = inputs
        captured["kwargs"] = kwargs

    monkeypatch.setattr(torch.onnx, "export", fake_export)
    model = torch.nn.Linear(2, 2)
    export_onnx(model, TokenizerWithoutTokenTypes(), tmp_path, 8)
    token_types = captured["inputs"][2]
    assert token_types.shape == captured["inputs"][0].shape
    assert int(token_types.abs().sum()) == 0


def test_scratch_runtime_metadata_records_untrained_tokenizer_and_model(tmp_path):
    import argparse
    import json
    from pathlib import Path
    from tools.train_binder import save_runtime_files

    class TinyTokenizer:
        def save_pretrained(self, out):
            Path(out, "tokenizer.json").write_text("{}")

        def __len__(self):
            return 16000

    args = argparse.Namespace(model_name="scratch-bert-l2-h128", scratch=True, max_length=320, confidence_threshold=0.52)
    save_runtime_files(TinyTokenizer(), tmp_path, args, ["other"], 1.0)
    config = json.loads((tmp_path / "binder-config.json").read_text())
    assert config["pretrained"] is False
    assert config["scratch"]["architecture"] == "bert_l2_h128_random_init"
    assert config["scratch"]["vocab_size"] == 16000
    assert config["scratch"]["tokenizer"] == "wordpiece_train_split_only"


def test_export_onnx_preserves_token_types_when_tokenizer_returns_them(tmp_path, monkeypatch):
    torch = pytest.importorskip("torch")
    from tools.train_binder import export_onnx

    class TokenizerWithTokenTypes:
        def __call__(self, _texts, return_tensors=None, truncation=None, max_length=None, padding=None):
            ids = torch.ones((1, max_length), dtype=torch.long)
            types = torch.ones((1, max_length), dtype=torch.long)
            return {"input_ids": ids, "attention_mask": ids.clone(), "token_type_ids": types}

    captured = {}

    def fake_export(_model, inputs, _path, **kwargs):
        captured["inputs"] = inputs

    monkeypatch.setattr(torch.onnx, "export", fake_export)
    export_onnx(torch.nn.Linear(2, 2), TokenizerWithTokenTypes(), tmp_path, 8)
    assert int(captured["inputs"][2].sum()) == 8
