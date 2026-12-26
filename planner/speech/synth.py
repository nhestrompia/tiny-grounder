"""Synthesize the speech test set with several macOS ``say`` voices and speeds.

    uv run python speech/synth.py --out ../runs/speech/synth

Writes 16 kHz mono 16-bit WAV clips plus ``manifest.jsonl`` into ``--out`` (keep it under runs/ or
another gitignored path: audio is not committed). Each command gets ``--variants`` clips that rotate
through voices and speaking rates; every third clip gets mild white noise. Each clip is padded with
silence so push-to-talk starts slightly before and ends slightly after the speech.

Real recordings go in their own folder with a manifest in the same format (``"source": "recording"``)
and run through ``bench.py --manifest`` unchanged.
"""
from __future__ import annotations

import argparse
import array
import json
import math
import random
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
VOICES = ["Samantha", "Daniel", "Karen", "Moira", "Rishi", "Tessa"]
RATES = [150, 185, 220]  # words per minute; say's default is about 175
RATE_HZ = 16000


def say_to_wav(text: str, voice: str, rate: int, path: Path) -> None:
    subprocess.run(["say", "-v", voice, "-r", str(rate), "-o", str(path), f"--data-format=LEI16@{RATE_HZ}", "--", text],
                   check=True, capture_output=True)


def read_pcm(path: Path) -> array.array:
    with wave.open(str(path), "rb") as w:
        assert w.getnchannels() == 1 and w.getsampwidth() == 2 and w.getframerate() == RATE_HZ, path
        a = array.array("h")
        a.frombytes(w.readframes(w.getnframes()))
    if sys.byteorder == "big":
        a.byteswap()
    return a


def write_pcm(path: Path, samples: array.array) -> None:
    out = array.array("h", samples)
    if sys.byteorder == "big":
        out.byteswap()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE_HZ)
        w.writeframes(out.tobytes())


def add_noise(samples: array.array, snr_db: float, rng: random.Random) -> array.array:
    power = sum(s * s for s in samples) / max(1, len(samples))
    sigma = math.sqrt(power / (10 ** (snr_db / 10))) if power > 0 else 0.0
    return array.array("h", (max(-32768, min(32767, int(s + rng.gauss(0.0, sigma)))) for s in samples))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--commands", type=Path, default=HERE / "commands.jsonl")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--variants", type=int, default=3)
    ap.add_argument("--noise-snr-db", type=float, default=20.0)
    ap.add_argument("--lead-s", type=float, default=0.25)
    ap.add_argument("--tail-s", type=float, default=0.35)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--clean", action="store_true", help="no noisy clips (the voice demo lines)")
    args = ap.parse_args(argv)

    sys.path.insert(0, str(HERE.parent / "src"))
    from grounder_planner.speech.manifest import load_commands

    commands = load_commands(args.commands)
    rng = random.Random(args.seed)
    args.out.mkdir(parents=True, exist_ok=True)
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for ci, cmd in enumerate(commands.values()):
            for v in range(args.variants):
                k = ci * args.variants + v
                voice = VOICES[k % len(VOICES)]
                rate = RATES[(ci + v) % len(RATES)]
                noisy = k % 3 == 2 and not args.clean
                raw = Path(tmp) / "raw.wav"
                say_to_wav(cmd.spoken, voice, rate, raw)
                pcm = read_pcm(raw)
                pcm = array.array("h", [0] * int(args.lead_s * RATE_HZ)) + pcm + array.array("h", [0] * int(args.tail_s * RATE_HZ))
                if noisy:
                    pcm = add_noise(pcm, args.noise_snr_db, rng)
                name = f"{cmd.id}-{voice.lower()}-r{rate}{'-noise' if noisy else ''}.wav"
                write_pcm(args.out / name, pcm)
                rows.append({"clip": name, "id": cmd.id, "voice": voice, "rate": rate,
                             "noise_snr_db": args.noise_snr_db if noisy else None, "source": "say",
                             "audio_s": round(len(pcm) / RATE_HZ, 3)})
                print(f"{name} {len(pcm) / RATE_HZ:.2f}s", flush=True)
    (args.out / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    print(f"wrote {len(rows)} clips and {args.out / 'manifest.jsonl'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
