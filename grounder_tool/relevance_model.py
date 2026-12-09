"""Optional local CPU bi-encoder used only as a relevance fallback."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Sequence

import numpy as np

from grounder_tool.relevance import RELEVANCE_MAX_LENGTH, RELEVANCE_TOP_K, RelevanceCandidate, relevance_passage

_PAD_ID = 50283
_PAD_TOKEN = '<pad>'
_BATCH_SIZE = 16
_CACHE_LIMIT = 512


class RelevanceEncoder:
    """Lazy ONNX/tokenizer bi-encoder. Construction is local-file and CPU only."""

    def __init__(self, model_path: Path, tokenizer_path: Path, threshold: float = 1.0) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.threshold = float(threshold)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        self._session = ort.InferenceSession(str(model_path), sess_options=options, providers=['CPUExecutionProvider'])
        self._tokenizer = Tokenizer.from_file(str(tokenizer_path))
        self._tokenizer.enable_truncation(max_length=RELEVANCE_MAX_LENGTH)
        self._tokenizer.enable_padding(pad_id=_PAD_ID, pad_token=_PAD_TOKEN, length=RELEVANCE_MAX_LENGTH)
        self._lock = threading.Lock()
        self._vectors: dict[str, np.ndarray] = {}
        self._revision: tuple[str, int] | None = None

    @classmethod
    def from_bundle(cls, path: Path) -> 'RelevanceEncoder':
        config = json.loads((path / 'relevance.json').read_text())
        threshold = float(config.get('threshold', 1.0))
        if not np.isfinite(threshold) or not -1.0 <= threshold <= 1.001:
            raise ValueError('relevance threshold must be finite and within [-1, 1.001]')
        return cls(path / 'model.int8.onnx', path / 'tokenizer.json', threshold)

    def clear_cache(self) -> None:
        with self._lock:
            self._vectors.clear()
            self._revision = None

    def _encode(self, texts: Sequence[str]) -> np.ndarray:
        encoded = []
        for start in range(0, len(texts), _BATCH_SIZE):
            batch = self._tokenizer.encode_batch(list(texts[start:start + _BATCH_SIZE]))
            ids = np.asarray([item.ids for item in batch], dtype=np.int64)
            mask = np.asarray([item.attention_mask for item in batch], dtype=np.int64)
            output = self._session.run(['scores'], {'ids': ids, 'mask': mask})[0]
            vectors = np.asarray(output, dtype=np.float32)
            norms = np.linalg.norm(vectors, axis=1, keepdims=True)
            encoded.append(vectors / np.maximum(norms, 1e-12))
        return np.concatenate(encoded, axis=0)

    def score(
        self,
        query: str,
        candidates: Sequence[RelevanceCandidate],
        order: Sequence[int],
        revision: tuple[str, int] | None = None,
    ) -> list[tuple[int, float]]:
        return self.score_all(query, candidates, order[:RELEVANCE_TOP_K], revision)

    def score_all(
        self,
        query: str,
        candidates: Sequence[RelevanceCandidate],
        order: Sequence[int],
        revision: tuple[str, int] | None = None,
    ) -> list[tuple[int, float]]:
        indices = list(order)
        if not indices:
            return []
        passages = [relevance_passage(candidates[i]) for i in indices]
        with self._lock:
            if revision is None:
                cache: dict[str, np.ndarray] = {}
            else:
                if self._revision != revision:
                    self._vectors.clear()
                    self._revision = revision
                cache = self._vectors
            if len(dict.fromkeys(passages)) > _CACHE_LIMIT:
                # Oversized requests score through a local scratch without evicting the revision cache.
                cache = {}
            missing = list(dict.fromkeys(p for p in passages if p not in cache))
            if missing:
                if len(cache) + len(missing) > _CACHE_LIMIT:
                    cache.clear()
                    missing = list(dict.fromkeys(p for p in passages if p not in cache))
                cache.update(zip(missing, self._encode(missing)))
            scores = np.stack([cache[p] for p in passages]) @ self._encode([query])[0]
        if not np.isfinite(scores).all():
            raise ValueError('Non-finite relevance scores.')
        return sorted(zip(indices, map(float, scores)), key=lambda pair: -pair[1])
