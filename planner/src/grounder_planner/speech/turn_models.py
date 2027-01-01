"""Hands-free turn taking: Silero VAD (streaming) and the Smart Turn end-of-turn model, both ONNX on the CPU.

* **Silero VAD v6.3** (MIT, github.com/snakers4/silero-vad, tag v6.3 = commit 63d4a2a7). One 32 ms frame
  (512 samples at 16 kHz, plus the previous 64 samples as context) in, a speech probability out. ~2 MB.
* **Smart Turn v3.2, CPU build** (BSD-2-Clause, huggingface.co/pipecat-ai/smart-turn-v3 at revision f766f81d).
  The last 8 s of a turn's audio in (Whisper log-mel, 80 x 800), P(the speaker has finished) out. ~8.7 MB.

Neither file is in the repo. ``ensure_models()`` downloads them once: Smart Turn into the Hugging Face cache by
revision, Silero into ``$GROUNDER_VOICE_MODELS`` (default ``~/.cache/grounder-voice/models``) by commit. Both are
checked against the sha256 pinned below before they are loaded; a mismatch is an error, never a silent load.

The Whisper front end is reimplemented in numpy (``log_mel``) so the planner doesn't need transformers; it matches
``transformers.WhisperFeatureExtractor(chunk_length=8)`` to float rounding (tests/test_listener.py has the check data).
"""
from __future__ import annotations

import hashlib
import os
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path

SAMPLE_RATE = 16000

SILERO = {
    "url": "https://raw.githubusercontent.com/snakers4/silero-vad/63d4a2a7bfce8cd9bb39ed8fa0afcb5236d73e01/"
           "src/silero_vad/data/silero_vad.onnx",
    "file": "silero-vad-v6.3/silero_vad.onnx",
    "sha256": "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31",
    "licence": "MIT",
}
SMART_TURN = {
    "repo": "pipecat-ai/smart-turn-v3",
    "revision": "f766f81d3cfdf7737ac64aad813d91bbfd56bf93",
    "file": "smart-turn-v3.2-cpu.onnx",
    "sha256": "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f",
    "licence": "BSD-2-Clause",
}


def models_dir() -> Path:
    return Path(os.environ.get("GROUNDER_VOICE_MODELS", Path.home() / ".cache" / "grounder-voice" / "models"))


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _checked(path: Path, want: str) -> Path:
    got = sha256(path)
    if got != want:
        raise RuntimeError(f"{path}: sha256 {got} does not match the pinned {want}; delete it and download again")
    return path


def silero_path(download: bool = True) -> Path:
    path = models_dir() / SILERO["file"]
    if not path.exists():
        if not download:
            raise FileNotFoundError(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        urllib.request.urlretrieve(SILERO["url"], tmp)  # noqa: S310 - a pinned https URL
        _checked(tmp, SILERO["sha256"])
        tmp.replace(path)
    return _checked(path, SILERO["sha256"])


def smart_turn_path(download: bool = True) -> Path:
    from huggingface_hub import hf_hub_download

    path = Path(hf_hub_download(SMART_TURN["repo"], SMART_TURN["file"], revision=SMART_TURN["revision"],
                                local_files_only=not download))
    return _checked(path, SMART_TURN["sha256"])


def ensure_models(download: bool = True) -> dict[str, Path]:
    return {"vad": silero_path(download), "turn": smart_turn_path(download)}


def _session(path: Path, threads: int = 1):
    import onnxruntime as ort

    so = ort.SessionOptions()
    so.intra_op_num_threads = threads
    so.inter_op_num_threads = 1
    so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    # measured (tools/voice_ux_bench ram): basic graph optimization, no weight prepacking, no arena and no memory
    # pattern hold the least RSS (~10 MB under ENABLE_ALL with prepacking) at the same speed for these two small graphs
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
    so.add_session_config_entry("session.disable_prepacking", "1")
    so.enable_cpu_mem_arena = False
    so.enable_mem_pattern = False
    return ort.InferenceSession(str(path), sess_options=so, providers=["CPUExecutionProvider"])


class SileroVAD:
    """Streaming VAD: ``prob(frame)`` for consecutive 512-sample frames; ``reset()`` between unrelated streams."""

    FRAME = 512
    CONTEXT = 64

    def __init__(self, path: Path | None = None) -> None:
        import numpy as np

        self._np = np
        self.sess = _session(path or silero_path())
        self._sr = np.array(SAMPLE_RATE, dtype=np.int64)
        self.reset()

    def reset(self) -> None:
        np = self._np
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros(self.CONTEXT, dtype=np.float32)

    def prob(self, frame) -> float:
        np = self._np
        frame = np.asarray(frame, dtype=np.float32)
        if frame.shape[0] != self.FRAME:
            raise ValueError(f"Silero wants {self.FRAME}-sample frames, got {frame.shape[0]}")
        x = np.concatenate([self._context, frame])[None, :]
        out, self._state = self.sess.run(None, {"input": x, "state": self._state, "sr": self._sr})
        self._context = frame[-self.CONTEXT:]
        return float(out[0, 0])


# ----------------------------------------------------------------------------- Whisper log-mel (numpy)

N_FFT, HOP, N_MELS = 400, 160, 80
_mel_lock = threading.Lock()
_mel_cache: dict[str, object] = {}


def _hz_to_mel(f):
    import numpy as np

    f = np.asarray(f, dtype=np.float64)
    min_log_hz, min_log_mel, logstep = 1000.0, 15.0, np.log(6.4) / 27.0
    mel = 3.0 * f / 200.0
    return np.where(f >= min_log_hz, min_log_mel + np.log(np.maximum(f, 1e-10) / min_log_hz) / logstep, mel)


def _mel_to_hz(m):
    import numpy as np

    m = np.asarray(m, dtype=np.float64)
    min_log_hz, min_log_mel, logstep = 1000.0, 15.0, np.log(6.4) / 27.0
    return np.where(m >= min_log_mel, min_log_hz * np.exp(logstep * (m - min_log_mel)), 200.0 * m / 3.0)


def mel_filters():
    """Slaney-style mel filterbank (librosa.filters.mel(sr=16000, n_fft=400, n_mels=80), Whisper's), (201, 80)."""
    import numpy as np

    with _mel_lock:
        if "mel" not in _mel_cache:
            n_freqs = N_FFT // 2 + 1
            fft_freqs = np.linspace(0, SAMPLE_RATE // 2, n_freqs)
            mel_pts = np.linspace(_hz_to_mel(0.0), _hz_to_mel(8000.0), N_MELS + 2)
            filter_freqs = _mel_to_hz(mel_pts)
            fdiff = np.diff(filter_freqs)
            slopes = filter_freqs[None, :] - fft_freqs[:, None]
            down = -slopes[:, :-2] / fdiff[:-1]
            up = slopes[:, 2:] / fdiff[1:]
            fb = np.maximum(0.0, np.minimum(down, up))
            enorm = 2.0 / (filter_freqs[2:N_MELS + 2] - filter_freqs[:N_MELS])
            _mel_cache["mel"] = (fb * enorm[None, :]).astype(np.float64)
            n = np.arange(N_FFT)
            _mel_cache["win"] = 0.5 - 0.5 * np.cos(2 * np.pi * n / N_FFT)  # periodic Hann
        return _mel_cache["mel"], _mel_cache["win"]


def log_mel(audio, seconds: int = 8):
    """Smart Turn's input: the last ``seconds`` of audio (zero-padded at the start), normalized to zero mean and unit
    variance, as Whisper log-mel features (80, seconds*100), float32."""
    import numpy as np

    n = seconds * SAMPLE_RATE
    x = np.asarray(audio, dtype=np.float64)
    x = x[-n:] if x.shape[0] > n else np.pad(x, (n - x.shape[0], 0))
    x = (x - x.mean()) / np.sqrt(x.var() + 1e-7)
    mel, win = mel_filters()
    pad = N_FFT // 2
    xp = np.pad(x, (pad, pad), mode="reflect")
    frames = 1 + (xp.shape[0] - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(frames)[:, None]
    spec = np.abs(np.fft.rfft(xp[idx] * win[None, :], axis=1)) ** 2  # (frames, 201)
    m = spec @ mel  # (frames, 80)
    logs = np.log10(np.maximum(m, 1e-10)).T[:, :-1]
    logs = np.maximum(logs, logs.max() - 8.0)
    return ((logs + 4.0) / 4.0).astype(np.float32)


@dataclass
class TurnVerdict:
    complete: bool
    probability: float


class SmartTurn:
    """End-of-turn: ``predict(audio)`` on the turn's audio so far (16 kHz float). Thread-safe (one call at a time)."""

    THRESHOLD = 0.5

    def __init__(self, path: Path | None = None, threads: int = 1) -> None:
        self.sess = _session(path or smart_turn_path(), threads)
        self._lock = threading.Lock()

    def predict(self, audio) -> TurnVerdict:
        feats = log_mel(audio)[None, :, :]
        with self._lock:
            out = self.sess.run(None, {"input_features": feats})[0]
        p = float(out.reshape(-1)[0])
        if not 0.0 <= p <= 1.0:  # the graph ends in a sigmoid; guard against an export that doesn't
            import math

            p = 1.0 / (1.0 + math.exp(-p))
        return TurnVerdict(p >= self.THRESHOLD, p)
