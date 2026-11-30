"""Folate (figranium/folate, Apache-2.0) as an external baseline: an INT8 ONNX ELECTRA-base cross-encoder trained on
Mind2Web that scores (query, serialized DOM element) pairs on CPU.

Folate's own package extracts candidates from raw HTML and serializes them as
`[TAG] button [TYPE] submit [DATA-TESTID] x [TEXT] Search Flights [PARENT] form`. Our test pages keep extracted
elements, not raw HTML, so this adapter rebuilds that format from what we have (tag, role, text, context; attributes
such as id/name/testid are not stored). It is an approximation of Folate's input, scored over *every* candidate
(Folate's package first pre-filters to 48 lexically), so read the result as "Folate's model on our candidates".

    uv run hf download figranium/folate model_quantized.onnx tokenizer.json --local-dir .cache/folate
    uv run python -m grounder.eval --baseline folate --baseline-model .cache/folate --pages P --examples E
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from grounder.ranking import Ranked, example_elements
from grounder.records import Element, Example, Page

DEFAULT_DIR = Path(".cache/folate")
MAX_LENGTH = 128
BATCH = 64
MAX_TEXT = 80


def serialize(e: Element) -> str:
    parts = [f"[TAG] {e.tag or e.role}"]
    if e.role and e.role != e.tag:
        parts.append(f"[ROLE] {e.role}")
    text = " ".join(e.text.split())[:MAX_TEXT]
    if text:
        parts.append(f"[TEXT] {text}")
    context = " ".join(e.context.split())[:MAX_TEXT]
    if context:
        parts.append(f"[PARENT] {context}")
    return " ".join(parts)


def query_string(example: Example) -> str:
    done = f" | previous: {'; '.join(example.history)}" if example.history else ""
    return f"{example.query}{done}"


class FolateRanker:
    def __init__(self, model_dir: str | Path = DEFAULT_DIR, threads: int = 0) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        d = Path(model_dir)
        opts = ort.SessionOptions()
        if threads:
            opts.intra_op_num_threads = threads
        self.session = ort.InferenceSession(str(d / "model_quantized.onnx"), opts, providers=["CPUExecutionProvider"])
        self.tokenizer = Tokenizer.from_file(str(d / "tokenizer.json"))
        self.tokenizer.enable_truncation(MAX_LENGTH)
        self.tokenizer.enable_padding()

    def scores(self, query: str, passages: list[str]) -> np.ndarray:
        out = []
        for i in range(0, len(passages), BATCH):
            enc = self.tokenizer.encode_batch([(query, p) for p in passages[i : i + BATCH]])
            feed = {
                "input_ids": np.array([e.ids for e in enc], dtype=np.int64),
                "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64),
                "token_type_ids": np.array([e.type_ids for e in enc], dtype=np.int64),
            }
            out.append(self.session.run(["logits"], feed)[0].reshape(-1))
        return np.concatenate(out) if out else np.zeros(0)

    def rank(self, page: Page, example: Example) -> Ranked:
        elements = example_elements(page, example)
        if not elements:
            return Ranked([], [], 0.0)
        s = self.scores(query_string(example), [serialize(e) for e in elements])
        order = np.argsort(-s, kind="stable")
        p = 1 / (1 + np.exp(-s))
        return Ranked([elements[i].id for i in order], [float(p[i]) for i in order], 0.0)
