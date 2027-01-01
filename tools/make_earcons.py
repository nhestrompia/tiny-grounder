"""Write the listener's earcons (planner/src/grounder_planner/speech/earcons/*.wav) from earcons.SPECS.

    planner/.venv/bin/python -m tools.make_earcons
"""
from __future__ import annotations

import sys
import wave
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "planner" / "src"))

from grounder_planner.speech.earcons import FOLDER, SPECS, tone  # noqa: E402


def main() -> int:
    import numpy as np

    FOLDER.mkdir(parents=True, exist_ok=True)
    for name, spec in SPECS.items():
        x = (np.clip(tone(spec), -1, 1) * 32767).astype("<i2")
        with wave.open(str(FOLDER / f"{name}.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(x.tobytes())
        print(name, f"{len(x) / 16000 * 1000:.0f} ms", (FOLDER / f"{name}.wav").stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
