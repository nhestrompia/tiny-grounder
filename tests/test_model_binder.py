from __future__ import annotations

import json

import numpy as np
import pytest

from grounder_tool.server.binder import BindingRequest, BindingResult, RowVerdict, compact_binding, merge_binding_results
from grounder_tool.server.binder_render import render_input
from grounder_tool.server.model_binder import ModelBinder


class FakeEncoding:
    def __init__(self, text: str) -> None:
        length = 8 + len(text) % 5
        self.ids = [101] + [10] * (length - 2) + [102]
        self.attention_mask = [1] * length
        self.type_ids = [0] * length


class FakeTokenizer:
    def encode_batch(self, texts, add_special_tokens=True):
        return [FakeEncoding(text) for text in texts]


class Input:
    def __init__(self, name: str) -> None:
        self.name = name


class FakeSession:
    def __init__(self, state_logits: list[list[float]]) -> None:
        self.state_logits = state_logits

    def get_inputs(self):
        return [Input("input_ids"), Input("attention_mask"), Input("token_type_ids")]

    def run(self, _outputs, feeds):
        batch = feeds["input_ids"].shape[0]
        state = np.array((self.state_logits * batch)[:batch], dtype=np.float32)
        reason = np.tile(np.array([[0.0, 4.0]], dtype=np.float32), (batch, 1))
        return [state, reason]


def model_dir(tmp_path):
    (tmp_path / "binder-config.json").write_text(json.dumps({
        "reason_codes": ["other", "constraint_satisfied"], "temperature": 1.0,
        "confidence_threshold": 0.55, "max_length": 64, "onnx_model": "model-int8.onnx",
    }), encoding="utf-8")
    return tmp_path


def request() -> BindingRequest:
    row = {"key": "r1", "fields": {"title": {"text": "Genuine brush head", "value": "Genuine brush head", "unit": None, "state": {}}}}
    return BindingRequest(
        goal="find genuine brush heads", subgoal="", output_schema=None, current_date="",
        collection={"label": "Products", "kind": "cards", "columns": [{"id": "title"}]},
        rows=[row], coverage={"complete": True, "seen": 1},
    )


def binder(tmp_path, logits):
    return ModelBinder(model_dir(tmp_path), tokenizer=FakeTokenizer(), session_factory=lambda: FakeSession(logits))


def test_model_binder_returns_evidence_only_row_verdicts(tmp_path):
    result = binder(tmp_path, [[0.0, 4.0, 0.0]]).bind(request())
    assert result.abstain is False
    assert result.reason_code == "model_rows"
    assert result.rows[0].include is True
    assert result.rows[0].reason_code == "constraint_satisfied"
    assert result.rows[0].fields == {}
    assert result.output_shape == {}
    assert result.population["sufficient"] is True


def test_model_binder_abstains_below_confidence_threshold(tmp_path):
    result = binder(tmp_path, [[1.0, 1.2, 0.0]]).bind(request())
    assert result.abstain is True
    assert result.reason_code == "model_abstained"
    assert result.rows[0].abstain is True
    assert result.rows[0].include is False
    assert result.rows[0].reason_code == "low_confidence"
    compact = compact_binding(result)
    assert compact["abstained_count"] == 1
    assert compact["excluded_count"] == 0


def test_renderer_orders_inference_request_exactly_like_training_record():
    req = request()
    record = {"goal": req.goal, "subgoal": req.subgoal, "output_schema": req.output_schema,
              "collection": req.collection, "coverage": req.coverage, "row": req.rows[0]}
    text = render_input(record)
    assert text.startswith("goal: find genuine brush heads [SEP] subgoal:  [SEP]")
    assert "collection Products (cards); columns: title" in text
    assert text.endswith("row key: r1 | title: Genuine brush head")


def test_merge_binding_results_preserves_abstained_rows_from_mixed_batches():
    included = RowVerdict(row_key="in", include=True, confidence=0.9, reason_code="test_include")
    uncertain = RowVerdict(row_key="uncertain", include=False, abstain=True, confidence=0.4, reason_code="low_confidence")
    positive_batch = BindingResult(False, rows=[included], population={"complete": True, "sufficient": True})
    abstained_batch = BindingResult(True, rows=[uncertain], population={"complete": True, "sufficient": False})
    merged = merge_binding_results([positive_batch, abstained_batch])
    assert [row.row_key for row in merged.rows] == ["in", "uncertain"]
    assert merged.population["row_abstentions"] == 1
    assert merged.population["batch_abstentions"] == 1
    assert merged.population["sufficient"] is False
    compact = compact_binding(merged)
    assert compact["match_count"] == 1
    assert compact["abstained_count"] == 1


def test_merge_binding_results_preserves_rows_when_every_batch_abstains():
    first = RowVerdict(row_key="first", include=False, abstain=True, confidence=0.4, reason_code="low_confidence")
    second = RowVerdict(row_key="second", include=False, abstain=True, confidence=0.3, reason_code="low_confidence")
    batches = [
        BindingResult(True, rows=[first], population={"complete": True, "sufficient": False}, reason_code="model_abstained"),
        BindingResult(True, rows=[second], population={"complete": True, "sufficient": False}, reason_code="model_abstained"),
    ]
    merged = merge_binding_results(batches)
    assert merged.abstain is True
    assert [row.row_key for row in merged.rows] == ["first", "second"]
    assert merged.population["batch_abstentions"] == 2
    assert merged.population["row_abstentions"] == 2
    assert merged.population["sufficient"] is False


def test_runtime_disables_padding_exported_into_tokenizer_artifact(tmp_path):
    pytest.importorskip("tokenizers")
    from tokenizers import Tokenizer, models, pre_tokenizers
    backend = Tokenizer(models.WordPiece(vocab={"[PAD]": 0, "[UNK]": 1, "[CLS]": 2, "[SEP]": 3, "goal": 4, "row": 5}, unk_token="[UNK]"))
    backend.pre_tokenizer = pre_tokenizers.Whitespace()
    backend.enable_padding(length=32, pad_id=0, pad_token="[PAD]")
    backend.save(str(tmp_path / "tokenizer.json"))
    instance = ModelBinder(model_dir(tmp_path), session_factory=lambda: FakeSession([[0.0, 4.0, 0.0]]))
    assert instance.tokenizer.padding is None
    encoded = instance.encode(["goal: test [SEP] row key: r1"])
    assert encoded["input_ids"].shape[1] < 32
