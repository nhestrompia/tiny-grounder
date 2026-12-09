"""ONNX Runtime cross-encoder binder behind the evidence-only Binder protocol."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import numpy as np

from grounder_tool.server.binder import BindingRequest, BindingResult, RowVerdict
from grounder_tool.server.binder_render import binder_family, render_input, row_segment_token_types

STATE_TO_INDEX = {"exclude": 0, "include": 1, "abstain": 2}
INDEX_TO_STATE = {value: key for key, value in STATE_TO_INDEX.items()}


def softmax(logits: np.ndarray, temperature: float = 1.0) -> np.ndarray:
    scaled = logits / max(float(temperature), 1e-6)
    shifted = scaled - scaled.max(axis=-1, keepdims=True)
    exp = np.exp(shifted)
    return exp / exp.sum(axis=-1, keepdims=True)


def load_config(model_dir: Path) -> dict[str, Any]:
    try:
        config = json.loads((model_dir / "binder-config.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"model binder config is unreadable: {exc}") from exc
    if not isinstance(config.get("reason_codes"), list) or not config["reason_codes"]:
        raise ValueError("model binder config must contain a non-empty reason_codes list")
    return config


def request_record(request: BindingRequest, row: dict[str, Any]) -> dict[str, Any]:
    return {
        "goal": request.goal,
        "subgoal": request.subgoal,
        "output_schema": request.output_schema,
        "collection": request.collection,
        "coverage": request.coverage,
        "row": row,
    }


class ModelBinder:
    """Row-state cross-encoder using a quantized ONNX encoder and a fast tokenizer."""

    def __init__(self, model_dir: str | Path, *, confidence_threshold: float | None = None,
                 session_factory: Callable[..., Any] | None = None, tokenizer: Any | None = None,
                 num_threads: int | None = None) -> None:
        self.model_dir = Path(model_dir)
        self.config = load_config(self.model_dir)
        self.max_length = int(self.config.get("max_length", 320))
        self.temperature = float(self.config.get("temperature", 1.0))
        default_threshold = float(self.config.get("confidence_threshold", 0.55))
        self.confidence_threshold = default_threshold if confidence_threshold is None else float(confidence_threshold)
        self.include_threshold = float(self.config.get("include_threshold", self.confidence_threshold))
        configured = self.config.get("family_thresholds") or {}
        self.family_thresholds = {str(key): float(value) for key, value in configured.items()}
        self.reason_codes = [str(item) for item in self.config["reason_codes"]]
        self.tokenizer = tokenizer or self._load_tokenizer()
        self.session = session_factory() if session_factory else self._load_session(num_threads)

    def _load_tokenizer(self) -> Any:
        try:
            from tokenizers import Tokenizer
        except ImportError as exc:
            raise ValueError("model binder requires the optional 'binder' dependencies") from exc
        path = self.model_dir / "tokenizer.json"
        if not path.exists():
            raise ValueError(f"model binder tokenizer is missing: {path}")
        tokenizer = Tokenizer.from_file(str(path))
        tokenizer.no_padding()
        tokenizer.enable_truncation(max_length=self.max_length)
        return tokenizer

    def _load_session(self, num_threads: int | None) -> Any:
        try:
            import onnxruntime as ort
        except ImportError as exc:
            raise ValueError("model binder requires the optional 'binder' dependencies") from exc
        model = self.model_dir / str(self.config.get("onnx_model", "model-int8.onnx"))
        if not model.exists():
            raise ValueError(f"model binder ONNX model is missing: {model}")
        options = ort.SessionOptions()
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        if num_threads:
            options.intra_op_num_threads = int(num_threads)
        return ort.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"])

    def encode(self, texts: list[str]) -> dict[str, np.ndarray]:
        encodings = self.tokenizer.encode_batch(texts, add_special_tokens=True)
        width = max((min(len(item.ids), self.max_length) for item in encodings), default=1)
        input_ids = np.zeros((len(encodings), width), dtype=np.int64)
        attention = np.zeros_like(input_ids)
        token_types = np.zeros_like(input_ids)
        sep_id = self.tokenizer.token_to_id("[SEP]") if hasattr(self.tokenizer, "token_to_id") else None
        for row, item in enumerate(encodings):
            length = min(len(item.ids), width)
            input_ids[row, :length] = item.ids[:length]
            attention[row, :length] = item.attention_mask[:length]
            types = row_segment_token_types(item.ids[:length], sep_id)
            token_types[row, :length] = types
        return {"input_ids": input_ids, "attention_mask": attention, "token_type_ids": token_types}

    def _run(self, encoded: dict[str, np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
        names = {item.name for item in self.session.get_inputs()}
        feeds = {key: value for key, value in encoded.items() if key in names}
        outputs = self.session.run(["state_logits", "reason_logits"], feeds)
        return np.asarray(outputs[0]), np.asarray(outputs[1])

    def predict_rows(self, request: BindingRequest) -> list[dict[str, Any]]:
        if not request.rows:
            return []
        texts = [render_input(request_record(request, row)) for row in request.rows]
        state_logits, reason_logits = self._run(self.encode(texts))
        state_probs = softmax(state_logits, self.temperature)
        reason_probs = softmax(reason_logits, 1.0)
        predictions = []
        for row, state_logit, state_prob, reason_prob in zip(request.rows, state_logits, state_probs, reason_probs):
            state_index = int(np.argmax(state_logit))
            confidence = float(state_prob[state_index])
            reason_index = int(np.argmax(reason_prob))
            include_score = float(state_prob[STATE_TO_INDEX["include"]])
            predictions.append({
                "row_key": str(row.get("key") or ""), "state": INDEX_TO_STATE[state_index],
                "confidence": confidence, "include_score": include_score,
                "reason_code": self.reason_codes[reason_index],
                "state_probabilities": {INDEX_TO_STATE[i]: float(state_prob[i]) for i in sorted(INDEX_TO_STATE)},
            })
        return predictions

    def threshold_for_request(self, request: BindingRequest) -> float:
        family = binder_family(request.goal, request.collection)
        return float(self.family_thresholds.get(family, self.include_threshold))

    def _verdict(self, prediction: dict[str, Any], threshold: float | None = None) -> RowVerdict:
        include_threshold = self.include_threshold if threshold is None else float(threshold)
        include_score = float(prediction.get("include_score", prediction["state_probabilities"]["include"]))
        positive = include_score >= include_threshold
        weak_positive = prediction["state"] == "include" and not positive
        uncertain = not positive and (weak_positive or prediction["confidence"] < self.confidence_threshold)
        abstain = not positive and (prediction["state"] == "abstain" or uncertain)
        reason = prediction["reason_code"] if not uncertain else "low_confidence"
        confidence = include_score if positive else prediction["confidence"]
        return RowVerdict(
            row_key=prediction["row_key"], include=positive, confidence=confidence, reason_code=reason,
            reason="model row-state prediction", abstain=abstain,
        )

    @staticmethod
    def _population(request: BindingRequest, rows: list[RowVerdict]) -> dict[str, Any]:
        complete = bool(request.coverage.get("complete", True))
        abstentions = sum(1 for row in rows if row.abstain)
        return {
            "required": True, "complete": complete,
            "sufficient": bool(complete) and abstentions == 0,
            "basis": "extraction coverage plus model row certainty",
            "row_abstentions": abstentions,
        }

    def bind(self, request: BindingRequest) -> BindingResult:
        threshold = self.threshold_for_request(request)
        rows = [self._verdict(item, threshold) for item in self.predict_rows(request)]
        if not rows:
            return BindingResult(True, reason_code="empty_binding", reason="no rows were presented to the model binder")
        active = [row for row in rows if not row.abstain]
        confidence = min((row.confidence for row in active), default=0.0)
        if not active:
            return BindingResult(
                True, rows=rows, population=self._population(request, rows), confidence=confidence,
                reason_code="model_abstained", reason="all row decisions are uncertain or evidence-insufficient",
            )
        return BindingResult(
            False, rows=rows, population=self._population(request, rows), confidence=confidence,
            reason_code="model_rows", reason="cross-encoder row-state predictions",
        )
