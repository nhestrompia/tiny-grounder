"""Batch-decode study clips with one ASR model per process; prints result JSONL for ``score.py``.

    python speech/asr_study/run_model.py BACKEND --model PATH_OR_REPO --manifest M [--manifest M2] > out.jsonl

Backends:

* ``onnxasr``: onnx-asr models (``--name nemo-parakeet-tdt-0.6b-v2|...-v3|whisper-base|whisper``),
  int8 when ``--quant int8``; prepacking off and no memory arena, as in the shipped Parakeet backend.
* ``hf-seq2seq``: transformers speech seq2seq (Cohere Transcribe 2.0 Nano, Moonshine, Whisper).
* ``hf-ctc``: transformers CTC (Granite speech 5.0 470M TurboCTC).
* ``sherpa-transducer``: sherpa-onnx transducer (streaming zipformer); ``--hotwords`` enables
  modified beam search with each clip's on-screen names as hotwords.

``--dtype`` (float32|bfloat16) and ``--int8`` (torch dynamic int8 on Linear layers) apply to the
transformers backends. Each clip is decoded once after a warm-up; ``decode_s`` is that one call.
Peak RSS of the whole process is in the trailing ``_meta`` line (``ru_maxrss``).
"""
from __future__ import annotations

import argparse
import json
import os
import resource
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf


def rss_mb() -> float:
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(r / 1e6 if sys.platform == "darwin" else r / 1e3, 1)


def load_clips(manifests: list[Path], limit: int) -> list[tuple[Path, dict]]:
    out = []
    for m in manifests:
        for line in m.read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                out.append((m.parent / r["clip"], r))
    return out[:limit] if limit else out


class OnnxAsr:
    def __init__(self, a):
        import onnx_asr
        import onnxruntime as ort

        so = ort.SessionOptions()
        so.intra_op_num_threads = a.threads
        so.add_session_config_entry("session.disable_prepacking", "1")
        so.enable_cpu_mem_arena = False
        self.m = onnx_asr.load_model(a.name, a.model, quantization=a.quant or None, sess_options=so,
                                     providers=["CPUExecutionProvider"])

    def __call__(self, x, row):
        return str(self.m.recognize(x, sample_rate=16000))


class HfSeq2Seq:
    def __init__(self, a):
        import torch
        from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

        torch.set_num_threads(a.threads)
        self.torch = torch
        dtype = getattr(torch, a.dtype)
        self.proc = AutoProcessor.from_pretrained(a.model, trust_remote_code=a.trust)
        self.m = AutoModelForSpeechSeq2Seq.from_pretrained(a.model, dtype=dtype, trust_remote_code=a.trust).eval()
        if a.int8:
            self.m = torch.ao.quantization.quantize_dynamic(self.m, {torch.nn.Linear}, dtype=torch.qint8)
        self.dtype = dtype
        self.gen = json.loads(a.gen) if a.gen else {}

    def __call__(self, x, row):
        t = self.torch
        cohere = hasattr(self.proc, "apply_transcription_request")
        if cohere:
            inp = self.proc.apply_transcription_request(x, language="en")
        else:
            inp = self.proc(x, sampling_rate=16000, return_tensors="pt")
        chunk_index = inp.pop("audio_chunk_index", None) if cohere else None
        inp = {k: (v.to(self.dtype) if hasattr(v, "dtype") and v.dtype.is_floating_point else v) for k, v in inp.items()}
        gen = dict(self.gen)
        if "max_new_tokens" not in gen and "max_length" not in gen:
            gen["max_new_tokens"] = int(7 * len(x) / 16000) + 10  # ~6.5 tokens/s is Moonshine's hallucination guard
        with t.inference_mode():
            ids = self.m.generate(**inp, **gen)
        if cohere:
            return self.proc.decode(ids, skip_special_tokens=True, audio_chunk_index=chunk_index)[0].strip()
        return self.proc.batch_decode(ids, skip_special_tokens=True)[0].strip()


class HfQwen3Asr:
    """Qwen3-ASR (audio encoder + Qwen3 LM). ``--hotwords`` puts the clip's on-screen names in the system prompt,
    which is the model's documented context/hotword input."""

    def __init__(self, a):
        import torch
        from transformers import AutoProcessor, Qwen3ASRForConditionalGeneration

        torch.set_num_threads(a.threads)
        self.torch = torch
        self.dtype = getattr(torch, a.dtype)
        self.proc = AutoProcessor.from_pretrained(a.model)
        self.m = Qwen3ASRForConditionalGeneration.from_pretrained(a.model, dtype=self.dtype).eval()
        if a.int8:
            self.m = torch.ao.quantization.quantize_dynamic(self.m, {torch.nn.Linear}, dtype=torch.qint8)
        self.hot = a.hotwords

    def __call__(self, x, row):
        t = self.torch
        prompt = ", ".join(row.get("context", [])) if self.hot and row.get("set") != "libri" else None
        inp = self.proc.apply_transcription_request(x, language="en", prompt=prompt)
        inp = {k: (v.to(self.dtype) if hasattr(v, "dtype") and v.dtype.is_floating_point else v) for k, v in inp.items()}
        n = inp["input_ids"].shape[1]
        with t.inference_mode():
            ids = self.m.generate(**inp, max_new_tokens=int(7 * len(x) / 16000) + 12, do_sample=False)
        # the prompt is prefilled with "language English<asr_text>", so the new tokens are the transcript alone
        return self.proc.batch_decode(ids[:, n:], skip_special_tokens=True)[0].strip()


class HfCtc:
    def __init__(self, a):
        import torch
        from transformers import AutoModelForCTC, AutoProcessor

        torch.set_num_threads(a.threads)
        self.torch = torch
        self.dtype = getattr(torch, a.dtype)
        self.proc = AutoProcessor.from_pretrained(a.model, trust_remote_code=a.trust)
        self.m = AutoModelForCTC.from_pretrained(a.model, dtype=self.dtype, trust_remote_code=a.trust).eval()
        if a.int8:
            self.m = torch.ao.quantization.quantize_dynamic(self.m, {torch.nn.Linear}, dtype=torch.qint8)

    def __call__(self, x, row):
        t = self.torch
        inp = self.proc([x], sampling_rate=16000)
        inp = {k: (v.to(self.dtype) if hasattr(v, "dtype") and v.dtype.is_floating_point else v) for k, v in inp.items()}
        with t.inference_mode():
            ids = self.m.generate(**inp)
        return self.proc.batch_decode(ids, skip_special_tokens=True)[0].strip()


class SherpaTransducer:
    def __init__(self, a):
        import sherpa_onnx

        d = Path(a.model)
        f = lambda pat: str(next(iter(sorted(d.glob(pat)))))  # noqa: E731
        kw = dict(tokens=str(d / "tokens.txt"), encoder=f(a.enc), decoder=f(a.dec), joiner=f(a.join),
                  num_threads=a.threads, sample_rate=16000, feature_dim=80)
        if a.hotwords:
            kw.update(decoding_method="modified_beam_search", hotwords_score=a.hotwords_score,
                      max_active_paths=4, modeling_unit="bpe", bpe_vocab=str(d / "bpe.vocab"))
        self.streaming = a.streaming
        if a.streaming:
            self.rec = sherpa_onnx.OnlineRecognizer.from_transducer(**kw)
        else:
            self.rec = sherpa_onnx.OfflineRecognizer.from_transducer(**kw)
        self.hot = a.hotwords
        self.final_s = None

    def __call__(self, x, row):
        hw = None
        if self.hot and row.get("context"):
            hw = "/".join(n.upper() for n in row["context"])
        s = self.rec.create_stream(hotwords=hw) if hw else self.rec.create_stream()
        if not self.streaming:
            s.accept_waveform(16000, x)
            self.rec.decode_stream(s)
            return s.result.text
        for i in range(0, len(x), 3200):
            s.accept_waveform(16000, x[i:i + 3200])
            while self.rec.is_ready(s):
                self.rec.decode_stream(s)
        t = time.perf_counter()
        s.accept_waveform(16000, np.zeros(8000, dtype=np.float32))
        s.input_finished()
        while self.rec.is_ready(s):
            self.rec.decode_stream(s)
        self.final_s = time.perf_counter() - t
        return self.rec.get_result(s)


BACKENDS = {"onnxasr": OnnxAsr, "hf-seq2seq": HfSeq2Seq, "hf-ctc": HfCtc, "hf-qwen3asr": HfQwen3Asr, "sherpa-transducer": SherpaTransducer}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("backend", choices=list(BACKENDS))
    ap.add_argument("--model", required=True)
    ap.add_argument("--name", default="")
    ap.add_argument("--quant", default="")
    ap.add_argument("--dtype", default="float32")
    ap.add_argument("--int8", action="store_true")
    ap.add_argument("--trust", action="store_true")
    ap.add_argument("--gen", default="", help="JSON generate() kwargs")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--manifest", type=Path, action="append", required=True)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--hotwords", action="store_true")
    ap.add_argument("--hotwords-score", type=float, default=1.5)
    ap.add_argument("--streaming", action="store_true")
    ap.add_argument("--enc", default="encoder*.int8.onnx")
    ap.add_argument("--dec", default="decoder*.onnx")
    ap.add_argument("--join", default="joiner*.int8.onnx")
    a = ap.parse_args(argv)
    os.environ.setdefault("OMP_NUM_THREADS", str(a.threads))
    t0 = time.perf_counter()
    be = BACKENDS[a.backend](a)
    be(np.zeros(16000, dtype=np.float32), {})
    load_s = time.perf_counter() - t0
    rss_load = rss_mb()
    print(json.dumps({"_meta": {"backend": a.backend, "model": a.model, "name": a.name, "quant": a.quant,
                                "dtype": a.dtype, "int8": a.int8, "load_s": round(load_s, 2), "rss_after_load_mb": rss_load,
                                "hotwords": a.hotwords, "streaming": a.streaming, "threads": a.threads,
                                "loadavg_start": os.getloadavg()}}), flush=True)
    for path, row in load_clips(a.manifest, a.limit):
        x, sr = sf.read(path, dtype="float32")
        assert sr == 16000, path
        t = time.perf_counter()
        try:
            text = be(x, row)
        except Exception as exc:  # keep going; an error is an empty transcript
            text = ""
            print(f"error on {path.name}: {exc!r}", file=sys.stderr)
        dt = time.perf_counter() - t
        out = {"clip": path.name, "text": text, "decode_s": round(dt, 4), "audio_s": round(len(x) / 16000, 3)}
        if getattr(be, "final_s", None) is not None:
            out["final_s"] = round(be.final_s, 4)
        print(json.dumps(out), flush=True)
    print(json.dumps({"_meta": {"backend": a.backend, "model": a.model, "load_s": round(load_s, 2),
                                "rss_after_load_mb": rss_load, "peak_rss_mb": rss_mb(), "loadavg_end": os.getloadavg(),
                                "hotwords": a.hotwords, "streaming": a.streaming, "int8": a.int8, "dtype": a.dtype}}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
