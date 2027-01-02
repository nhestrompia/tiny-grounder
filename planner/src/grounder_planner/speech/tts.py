"""System TTS rendered to a buffer (16 kHz mono float32), so the agent plays its replies itself and the echo canceller
has the exact reference. Nothing is played here.

* macOS: ``say -o <tmp>.wav --data-format=LEI16@16000`` (the user's default voice unless ``voice`` is given).
* Windows: System.Speech's ``SpeechSynthesizer.SetOutputToWaveFile`` at 16 kHz / 16 bit / mono, through PowerShell.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

RATE = 16000

_PS = (
    "Add-Type -AssemblyName System.Speech;"
    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
    "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, "
    "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono);"
    "$s.SetOutputToWaveFile($env:GV_TTS_OUT, $f);"
    "if ($env:GV_TTS_RATE) { $s.Rate = [int]$env:GV_TTS_RATE };"
    "$s.Speak([IO.File]::ReadAllText($env:GV_TTS_TEXT));"
    "$s.Dispose()"
)


def render(text: str, voice: str | None = None, rate_wpm: int | None = None, timeout: float = 30.0) -> Any:
    """``text`` as speech: a float32 array at 16 kHz. Raises RuntimeError when no system TTS is available."""
    import numpy as np

    from .audio import read_wav

    text = " ".join((text or "").split())
    if not text:
        return np.zeros(0, dtype=np.float32)
    with tempfile.TemporaryDirectory(prefix="gv-tts-") as d:
        out = Path(d) / "reply.wav"
        if sys.platform == "darwin":
            cmd = ["say", "-o", str(out), f"--data-format=LEI16@{RATE}"]
            if voice:
                cmd += ["-v", voice]
            if rate_wpm:
                cmd += ["-r", str(rate_wpm)]
            subprocess.run(cmd + ["--", text], check=True, timeout=timeout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif sys.platform == "win32":
            src = Path(d) / "reply.txt"
            src.write_text(text, encoding="utf-8")
            env = {**os.environ, "GV_TTS_OUT": str(out), "GV_TTS_TEXT": str(src)}
            if rate_wpm:  # SAPI rate is -10..10 around ~180 wpm
                env["GV_TTS_RATE"] = str(max(-10, min(10, round((rate_wpm - 180) / 18))))
            subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS], check=True, timeout=timeout,
                           env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            raise RuntimeError("no system TTS on this platform")
        samples, rate = read_wav(out)
    if rate != RATE:
        raise RuntimeError(f"TTS gave {rate} Hz audio")
    return np.asarray(samples, dtype=np.float32)
