"""Scorers behind the cascade's verifier and router: an exported encoder (ONNX on the CPU) or a llama-server model
read for label log-probabilities. Both return a probability per label; neither generates free text.

The encoder files come from ``planner/cascade/train_encoder.py``: ``model.onnx`` (inputs ``input_ids`` and
``attention_mask``, output ``probs``), ``tokenizer.json`` and ``meta.json`` (labels, max length, special ids).
They need the optional ``cascade`` extra (onnxruntime, tokenizers, numpy).
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, Sequence

from .cascade_labels import classifier_text


class Scorer(Protocol):
    labels: Sequence[str]

    def scores(self, platform: str, state_text: str) -> dict[str, float]:
        ...


@dataclass
class OnnxClassifier:
    """An exported encoder classifier; ``scores`` returns {label: probability}."""

    path: str
    threads: int = 2
    labels: tuple[str, ...] = ()
    meta: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        root = Path(self.path).expanduser()
        self.meta = json.loads((root / "meta.json").read_text())
        self.labels = tuple(self.meta["labels"])
        self.tok = Tokenizer.from_file(str(root / "tokenizer.json"))
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = self.threads
        self.sess = ort.InferenceSession(str(root / "model.onnx"), opts, providers=["CPUExecutionProvider"])

    def ids(self, text: str) -> list[int]:
        """Same packing as training: [CLS] goal-head [SEP] history-tail [SEP]."""
        m = self.meta
        goal, _, rest = text.partition("\n")
        g = self.tok.encode(goal, add_special_tokens=False).ids[: m.get("goal_tokens", 96)]
        r = self.tok.encode(rest, add_special_tokens=False).ids
        room = m["max_len"] - len(g) - 3
        r = r[-room:] if len(r) > room else r
        return [m["cls"], *g, m["sep"], *r, m["sep"]]

    def scores(self, platform: str, state_text: str) -> dict[str, float]:
        import numpy as np

        ids = self.ids(classifier_text(platform, state_text))
        feed = {"input_ids": np.array([ids], dtype=np.int64), "attention_mask": np.ones((1, len(ids)), dtype=np.int64)}
        probs = self.sess.run(["probs"], feed)[0][0]
        return {lab: float(p) for lab, p in zip(self.labels, probs)}


@dataclass
class FoldedOnnx:
    """A trainer output directory: ``final/`` plus one ``fold<k>/`` model per family fold, each with the goals it held
    out (``heldout.json``). :meth:`bind` picks, for a goal, the fold model that never saw that goal's family, so a run
    on a training-pool task is still scored out of fold; other goals use ``final/``."""

    path: str
    threads: int = 2
    labels: tuple[str, ...] = ()
    active: str = "final"

    def __post_init__(self) -> None:
        root = Path(self.path).expanduser()
        self._models: dict[str, OnnxClassifier] = {}
        self._goals: dict[str, str] = {}
        for d in sorted(root.glob("fold*")):
            held = d / "heldout.json"
            if (d / "model.onnx").exists() and held.exists():
                for g in json.loads(held.read_text()).get("goals", []):
                    self._goals[g] = d.name
        self.labels = self._model("final").labels

    def _model(self, name: str) -> OnnxClassifier:
        if name not in self._models:
            self._models[name] = OnnxClassifier(str(Path(self.path).expanduser() / name), self.threads)
        return self._models[name]

    def bind(self, goal: str) -> str:
        from .cascade_labels import goal_core

        self.active = self._goals.get(goal_core(goal), "final")
        return self.active

    def scores(self, platform: str, state_text: str) -> dict[str, float]:
        return self._model(self.active).scores(platform, state_text)


def onnx_scorer(path: str) -> Any:
    """A folded trainer directory (has ``final/``) or a single exported model directory."""
    root = Path(path).expanduser()
    return FoldedOnnx(str(root)) if (root / "final" / "model.onnx").exists() else OnnxClassifier(str(root))


VERIFIER_QUESTION = (
    "You check a computer-use agent. Given the goal and the most recent tool receipts, answer yes only if the "
    "evidence shown proves the goal is already fully satisfied (every requested change made and saved, or the "
    "requested value visible). Otherwise answer no.")
ROUTER_QUESTION = (
    "You choose the next tool for a computer-use agent. act: perform a UI action. find: search the current surface "
    "for text. snapshot: re-read the surface. read_rows: read rows of a list or table. open: open an app, window or "
    "URL. ocr: read text from pixels. ask: ask the user. Answer with the tool name only.")


@dataclass
class LlamaLabelScorer:
    """A llama-server chat model used as a scorer: one forward pass, the next-token log-probabilities of each label's
    first token, normalised over the labels. ``labels`` must have distinct first tokens for the model."""

    base_url: str
    labels: tuple[str, ...]
    question: str
    client: Any = None
    top_n: int = 40
    timeout: float = 120.0

    def __post_init__(self) -> None:
        import httpx

        self.base_url = self.base_url.rstrip("/")
        if self.client is None:
            self.client = httpx.Client(timeout=self.timeout)

    def body(self, platform: str, state_text: str) -> dict[str, Any]:
        options = ", ".join(self.labels)
        return {
            "messages": [{"role": "system", "content": self.question},
                         {"role": "user", "content": f"Platform: {platform}\n{state_text}\n\nAnswer with one of: {options}."}],
            "max_tokens": 1, "temperature": 0.0, "logprobs": True, "top_logprobs": self.top_n, "cache_prompt": True,
            "chat_template_kwargs": {"enable_thinking": False}, "stream": False,
        }

    def scores(self, platform: str, state_text: str) -> dict[str, float]:
        r = self.client.post(f"{self.base_url}/v1/chat/completions", json=self.body(platform, state_text))
        r.raise_for_status()
        return label_probs(r.json(), self.labels)


def label_probs(data: dict[str, Any], labels: Sequence[str]) -> dict[str, float]:
    """Normalised probabilities of each label from an OpenAI-style ``top_logprobs`` list (first generated token).
    A label matches a candidate token when the token, stripped and lower-cased, is a non-empty prefix of the label."""
    choice = (data.get("choices") or [{}])[0]
    content = ((choice.get("logprobs") or {}).get("content") or [{}])
    tops = content[0].get("top_logprobs") or [] if content else []
    best: dict[str, float] = {}
    for t in tops:
        tok = str(t.get("token", "")).strip().lower()
        if not tok:
            continue
        for lab in labels:
            if lab.lower().startswith(tok) and len(tok) >= min(2, len(lab)):
                lp = float(t.get("logprob", -1e9))
                if lp > best.get(lab, -1e9):
                    best[lab] = lp
    if not best:
        return {lab: 1.0 / len(labels) for lab in labels}
    floor = min(best.values()) - 10.0
    raw = {lab: math.exp(best.get(lab, floor)) for lab in labels}
    z = sum(raw.values())
    return {lab: v / z for lab, v in raw.items()}
