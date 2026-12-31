"""Build the ASR study audio sets: a held-out command test set and a disjoint training set.

    python speech/asr_study/build_sets.py --split test  --out ../runs/asr-study/test  --kokoro DIR
    python speech/asr_study/build_sets.py --split train --out ../runs/asr-study/train --kokoro DIR

Two TTS engines, so the test set is not one engine's voice: macOS ``say`` (every installed English
voice that sounds like speech; the novelty voices such as Bells, Zarvox or Whisper are left out) and
Kokoro-82M (Apache-2.0, ONNX on the CPU, ``kokoro-onnx``). Voices are split by speaker: a speaker
used for training never speaks in the test set (``say`` UK/US variants of one name stay on the same
side). Commands are split too: the test set is ``speech/commands.jsonl`` plus
``test_commands.jsonl``; the training set is ``train_commands.py`` output, whose sentences never
appear in the test set (checked at build time).

Each clip gets one condition: clean, noise (pink or babble, 10-20 dB SNR), reverb (synthetic room,
RT60 0.25-0.6 s), pause (a 350-700 ms hesitation inside the command) or noise+reverb. Audio is
written as 16 kHz mono 16-bit WAV with a manifest in the ``speech/manifest.py`` format plus
``engine``, ``condition`` and ``context`` (the on-screen names for that clip). Audio stays under
runs/ (gitignored).
"""
from __future__ import annotations

import argparse
import json
import random
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import fftconvolve, resample_poly

HERE = Path(__file__).resolve().parent
SPEECH = HERE.parent
SR = 16000

# say: realistic English voices. Split by speaker name.
SAY_TEST = ["Samantha", "Daniel", "Karen", "Moira", "Rishi", "Tessa", "Aman", "Fred",
            "Eddy (English (US))", "Eddy (English (UK))", "Flo (English (US))", "Flo (English (UK))",
            "Reed (English (US))", "Reed (English (UK))", "Sandy (English (US))", "Sandy (English (UK))"]
SAY_TRAIN = ["Albert", "Junior", "Kathy", "Ralph", "Tara",
             "Grandma (English (US))", "Grandma (English (UK))", "Grandpa (English (US))", "Grandpa (English (UK))",
             "Rocko (English (US))", "Rocko (English (UK))", "Shelley (English (US))", "Shelley (English (UK))"]
KOKORO_TEST = ["af_heart", "af_bella", "af_nicole", "af_sky", "af_river", "am_adam", "am_michael", "am_onyx",
               "am_puck", "bf_emma", "bf_lily", "bm_george", "bm_fable"]
KOKORO_TRAIN = ["af_alloy", "af_aoede", "af_jessica", "af_kore", "af_nova", "af_sarah", "am_echo", "am_eric",
                "am_fenrir", "am_liam", "bf_alice", "bf_isabella", "bm_daniel", "bm_lewis"]
assert not set(SAY_TEST) & set(SAY_TRAIN) and not set(KOKORO_TEST) & set(KOKORO_TRAIN)

CONDITIONS = ["clean", "noise", "reverb", "pause", "clean", "noise+reverb"]


def say_wav(text: str, voice: str, rate: int) -> np.ndarray:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "a.wav"
        subprocess.run(["say", "-v", voice, "-r", str(rate), "-o", str(p), f"--data-format=LEI16@{SR}", "--", text],
                       check=True, capture_output=True)
        a, sr = sf.read(p, dtype="float32")
    assert sr == SR
    return a


class Kokoro:
    def __init__(self, folder: Path):
        import onnxruntime as ort
        from kokoro_onnx import Kokoro as K

        so = ort.SessionOptions()
        so.intra_op_num_threads = 4  # the host is shared with latency benchmarks
        sess = ort.InferenceSession(str(folder / "kokoro-v1.0.int8.onnx"), so, providers=["CPUExecutionProvider"])
        self.k = K.from_session(sess, str(folder / "voices-v1.0.bin"))

    def wav(self, text: str, voice: str, speed: float) -> np.ndarray:
        lang = "en-gb" if voice.startswith("b") else "en-us"
        a, sr = self.k.create(text, voice=voice, speed=speed, lang=lang)
        assert sr == 24000
        return resample_poly(np.asarray(a, dtype=np.float32), 2, 3).astype(np.float32)


def pink(n: int, rng: np.random.Generator) -> np.ndarray:
    spec = np.fft.rfft(rng.standard_normal(n))
    f = np.arange(len(spec)); f[0] = 1
    x = np.fft.irfft(spec / np.sqrt(f), n)
    return (x / (np.std(x) + 1e-9)).astype(np.float32)


def mix(speech: np.ndarray, noise: np.ndarray, snr_db: float, rng: np.random.Generator) -> np.ndarray:
    if len(noise) < len(speech):
        noise = np.tile(noise, len(speech) // len(noise) + 1)
    off = int(rng.integers(0, len(noise) - len(speech) + 1))
    nz = noise[off:off + len(speech)]
    active = speech[np.abs(speech) > 0.01 * np.max(np.abs(speech))]
    ps = np.mean(active ** 2) if len(active) else np.mean(speech ** 2)
    pn = np.mean(nz ** 2) + 1e-12
    return speech + nz * np.sqrt(ps / (pn * 10 ** (snr_db / 10)))


def reverb(x: np.ndarray, rt60: float, rng: np.random.Generator) -> np.ndarray:
    n = int(rt60 * SR)
    t = np.arange(n) / SR
    rir = rng.standard_normal(n) * np.exp(-6.9 * t / rt60)
    rir[: int(0.002 * SR)] = 0
    rir[0] = 1.0 / 0.35  # direct path dominates (~-9 dB direct-to-reverberant)
    y = fftconvolve(x, rir)[: len(x) + n // 2]
    return (y * (np.max(np.abs(x)) / (np.max(np.abs(y)) + 1e-9))).astype(np.float32)


def pause_split(text: str, rng: random.Random) -> tuple[str, str] | None:
    """Where a speaker would hesitate: at a comma, else after the first word or two."""
    if "," in text:
        a, b = text.split(",", 1)
        return a.strip(), b.strip()
    words = text.split()
    if len(words) < 2:
        return None
    k = 1 if len(words) < 4 else rng.choice([1, 2])
    return " ".join(words[:k]), " ".join(words[k:])


def build_babble(kokoro: Kokoro, rng: np.random.Generator) -> np.ndarray:
    # Unrelated sentences from training voices only, overlapped six deep.
    lines = ["The weather turned cold before the market opened this morning",
             "She said the train would be a little late again today",
             "We should paint the fence before the summer holidays begin",
             "Nobody remembered where the spare keys had been left",
             "The library closes early on the first Sunday of the month",
             "His brother moved to the coast and bought a small boat"]
    tracks = []
    for i, line in enumerate(lines):
        tracks.append(kokoro.wav(line, KOKORO_TRAIN[i * 2 % len(KOKORO_TRAIN)], 1.0))
        tracks.append(say_wav(line, SAY_TRAIN[i % len(SAY_TRAIN)], 180))
    n = 20 * SR
    out = np.zeros(n, dtype=np.float32)
    for tr in tracks:
        tr = np.tile(tr, n // len(tr) + 1)[:n]
        out += np.roll(tr, int(rng.integers(0, n)))
    return out / (np.std(out) + 1e-9)


def load_rows(split: str) -> list[dict]:
    if split == "test":
        ctx = json.loads((SPEECH / "context.json").read_text())
        rows = []
        for line in (SPEECH / "commands.jsonl").read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                r["ctx"] = ctx.get("relevant", {}).get(r["id"], [])
                r["set"] = "core50"
                rows.append(r)
        for line in (HERE / "test_commands.jsonl").read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                r["set"] = "everyday115"
                rows.append(r)
        return rows
    sys.path.insert(0, str(HERE))
    from train_commands import train_rows

    rows = train_rows()
    test_texts = {norm_text(r["text"]) for r in load_rows("test")}
    clash = [r["text"] for r in rows if norm_text(r["text"]) in test_texts]
    assert not clash, f"training sentences also in the test set: {clash[:5]}"
    return rows


def norm_text(t: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", t.lower()))


DISTRACTORS = json.loads((SPEECH / "context.json").read_text())["distractors"] + [
    "Safari", "Finder", "Notes", "Slack", "Google Chrome", "Spotify", "Visual Studio Code", "Reminders",
    "Clock", "System Settings", "Microsoft Word", "zoom.us", "Discord", "Preview", "TextEdit", "Numbers",
    "resume draft.pdf", "grocery list old.txt", "invoice template copy.docx", "monthly report.numbers",
]


def clip_context(row: dict) -> list[str]:
    seen, out = set(), []
    for n in list(row.get("ctx", [])) + DISTRACTORS:
        if n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--split", choices=["test", "train"], required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--kokoro", type=Path, required=True, help="folder with kokoro-v1.0.int8.onnx and voices-v1.0.bin")
    ap.add_argument("--per-command", type=int, default=3)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args(argv)

    rng = np.random.default_rng(args.seed + (0 if args.split == "test" else 1000))
    prng = random.Random(args.seed + (0 if args.split == "test" else 1000))
    say_voices = SAY_TEST if args.split == "test" else SAY_TRAIN
    kok_voices = KOKORO_TEST if args.split == "test" else KOKORO_TRAIN
    kokoro = Kokoro(args.kokoro)
    babble = build_babble(kokoro, rng)
    rows = load_rows(args.split)
    if args.limit:
        rows = rows[: args.limit]
    args.out.mkdir(parents=True, exist_ok=True)
    out_rows = []
    k = 0
    for ci, row in enumerate(rows):
        spoken = row.get("say") or row["text"]
        for v in range(args.per_command):
            engine = "say" if (ci + v) % 2 == 0 else "kokoro"
            cond = CONDITIONS[k % len(CONDITIONS)]
            k += 1
            if engine == "say":
                voice = say_voices[(ci * args.per_command + v) % len(say_voices)]
                rate = int(prng.choice([150, 170, 185, 200, 220]))
                gen = lambda t: say_wav(t, voice, rate)  # noqa: E731
                speed = None
            else:
                voice = kok_voices[(ci * args.per_command + v) % len(kok_voices)]
                speed = float(prng.choice([0.85, 0.95, 1.0, 1.1, 1.2]))
                rate = None
                gen = lambda t: kokoro.wav(t, voice, speed)  # noqa: E731
            parts = pause_split(spoken, prng) if cond == "pause" else None
            if parts:
                gap = np.zeros(int(prng.uniform(0.35, 0.7) * SR), dtype=np.float32)
                a = np.concatenate([trim(gen(parts[0])), gap, trim(gen(parts[1]))])
            else:
                if cond == "pause":
                    cond = "clean"
                a = trim(gen(spoken))
            lead, tail = prng.uniform(0.15, 0.4), prng.uniform(0.25, 0.5)
            a = np.concatenate([np.zeros(int(lead * SR), np.float32), a, np.zeros(int(tail * SR), np.float32)])
            snr = None
            if "reverb" in cond:
                a = reverb(a, prng.uniform(0.25, 0.6), rng)
            if "noise" in cond:
                snr = float(prng.choice([10, 13, 16, 20]))
                noise = babble if prng.random() < 0.5 else pink(len(a) + SR, rng)
                a = mix(a, noise, snr, rng)
            a = a / (np.max(np.abs(a)) + 1e-9) * prng.uniform(0.3, 0.9)
            vslug = re.sub(r"[^a-z0-9]+", "", voice.lower())
            name = f"{row['id']}-{engine}-{vslug}-{cond.replace('+', '')}.wav"
            sf.write(args.out / name, a, SR, subtype="PCM_16")
            out_rows.append({"clip": name, "id": row["id"], "text": row["text"], "critical": row.get("critical", []),
                             "category": row.get("category", ""), "stop": bool(row.get("stop", False)),
                             "voice": voice, "rate": rate, "speed": speed, "engine": engine, "condition": cond,
                             "noise_snr_db": snr, "source": engine, "set": row.get("set", "train"),
                             "audio_s": round(len(a) / SR, 3), "context": clip_context(row)})
            print(name, f"{len(a) / SR:.2f}s", flush=True)
    (args.out / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in out_rows), encoding="utf-8")
    print(f"wrote {len(out_rows)} clips")
    return 0


def trim(a: np.ndarray, thr: float = 0.005) -> np.ndarray:
    idx = np.nonzero(np.abs(a) > thr * max(1e-9, float(np.max(np.abs(a)))))[0]
    if len(idx) == 0:
        return a
    return a[max(0, idx[0] - 800): idx[-1] + 1600]


if __name__ == "__main__":
    raise SystemExit(main())
