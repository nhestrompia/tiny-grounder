"""Parakeet TDT 0.6B (v2, English) at int8 on the CPU through onnxruntime (``onnx-asr``).

Runtime choice, measured on the M5 host (see docs/planner-speech-report.md):

* ``onnx-asr`` + onnxruntime, int8 weights, weight prepacking off: about 0.88 GB peak RSS for the
  whole worker process, 0.19 s to decode 3 s of audio. Chosen.
* The same with prepacking on: about 1.03 GB, 0.13 s. Set ``PARAKEET_PREPACK=1`` to trade memory for speed.
* sherpa-onnx with its int8 export: 1.6-1.7 GiB peak RSS, because it keeps the model bytes resident
  beside the session. Rejected for the 4 GB budget.
* parakeet-mlx: Mac only and bf16 weights (about 1.2 GB); not 8-bit and not portable to Windows.

Contextual biasing: not supported. onnx-asr 0.13 decodes TDT greedily (argmax per frame) and has no
hotword, boosting or beam-search option, so ``context`` is ignored here. Two ways to add it later:
sherpa-onnx's modified beam search with a hotwords file (rejected above for memory), or a token-trie
boost inside the greedy loop. Until then, file and app names are repaired after recognition by
``resolve.resolve_entities``.

CPU-only keeps the GPU free for the llama.cpp planner, and the same artifact runs on Windows.
Weights: Hugging Face ``istupakov/parakeet-tdt-0.6b-v2-onnx`` (``encoder-model.int8.onnx``,
``decoder_joint-model.int8.onnx``, about 0.66 GB). ``PARAKEET_MODEL_DIR`` points at a local copy instead.
"""
from __future__ import annotations

import os

from .chunked import ChunkedSpeechInput

MODEL = "nemo-parakeet-tdt-0.6b-v2"
REPO = "istupakov/parakeet-tdt-0.6b-v2-onnx"


def available() -> str:
    """Empty when usable, else the reason it is not."""
    try:
        import onnx_asr  # noqa: F401
        import onnxruntime  # noqa: F401
    except ImportError:
        return "onnx-asr/onnxruntime not installed (uv sync --extra speech)"
    if os.environ.get("PARAKEET_MODEL_DIR"):
        return "" if os.path.isdir(os.environ["PARAKEET_MODEL_DIR"]) else "PARAKEET_MODEL_DIR does not exist"
    try:
        from huggingface_hub import snapshot_download

        snapshot_download(REPO, local_files_only=True, allow_patterns=["*.int8.onnx", "*.txt", "*.json"])
    except Exception:
        return f"{REPO} not in the Hugging Face cache (download: hf download {REPO} --include '*int8*' vocab.txt config.json)"
    return ""


class ParakeetSpeechInput(ChunkedSpeechInput):
    name = "parakeet-tdt-0.6b-v2-int8"
    step_s = 0.4

    def __init__(self, num_threads: int = 4) -> None:
        super().__init__()
        self.num_threads = num_threads
        self._model = None

    def _load(self) -> None:
        import numpy as np
        import onnx_asr
        import onnxruntime as ort

        so = ort.SessionOptions()
        so.intra_op_num_threads = self.num_threads
        if os.environ.get("PARAKEET_PREPACK") != "1":
            so.add_session_config_entry("session.disable_prepacking", "1")
            so.enable_cpu_mem_arena = False
        path = os.environ.get("PARAKEET_MODEL_DIR") or None
        if path is None:
            from huggingface_hub import snapshot_download

            path = snapshot_download(REPO, local_files_only=True, allow_patterns=["*.int8.onnx", "*.txt", "*.json"])
        self._model = onnx_asr.load_model(MODEL, path, quantization="int8", sess_options=so,
                                          providers=["CPUExecutionProvider"])
        self._decode(np.zeros(self.sample_rate // 2, dtype=np.float32))  # first-run graph setup counts as load

    def _decode(self, samples) -> str:
        assert self._model is not None
        return str(self._model.recognize(samples, sample_rate=self.sample_rate))

    def close(self) -> None:
        self._model = None
