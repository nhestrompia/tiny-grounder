"""Whisper large-v3-turbo through mlx-whisper: an accuracy reference only.

About 1.6 GB of fp16 weights plus activations: outside the 4 GB budget once the Q4 planner (about
2.84 GB) is loaded. Do not ship it as the default path.
"""
from __future__ import annotations

import os

from .chunked import ChunkedSpeechInput

DEFAULT_REPO = "mlx-community/whisper-large-v3-turbo"


def repo() -> str:
    return os.environ.get("WHISPER_MLX_REPO", DEFAULT_REPO)


def available() -> str:
    try:
        import mlx_whisper  # noqa: F401
    except ImportError:
        return "mlx-whisper not installed (uv sync --extra speech-reference)"
    try:
        from huggingface_hub import snapshot_download

        snapshot_download(repo(), local_files_only=True)
    except Exception:
        return f"{repo()} not in the Hugging Face cache"
    return ""


class WhisperSpeechInput(ChunkedSpeechInput):
    name = "whisper-large-v3-turbo-mlx"
    step_s = 1.0
    min_partial_s = 0.6

    def _load(self) -> None:
        import numpy as np
        from huggingface_hub import snapshot_download

        self._path = snapshot_download(repo(), local_files_only=True)
        self._decode(np.zeros(self.sample_rate, dtype=np.float32))

    def _decode(self, samples) -> str:
        import mlx_whisper

        out = mlx_whisper.transcribe(samples, path_or_hf_repo=self._path, language="en", temperature=0.0,
                                     condition_on_previous_text=False, without_timestamps=True, verbose=None)
        return str(out.get("text", ""))

    def gpu_peak_bytes(self) -> int | None:
        try:
            import mlx.core as mx

            return int(mx.get_peak_memory())
        except Exception:
            return None
