"""Synthesize the voice dev set's requests as 16 kHz WAV clips (macOS ``say`` to a file: nothing is played).

    python -m tools.voice_dev_clips OUT --tasks tools/voice_dev_v5.json,tools/voice_dev_v6.json [--voices A,B,...]

One clip per task, ``OUT/<id>.wav``, the voice cycling through ``--voices`` in task order, plus ``OUT/manifest.jsonl``
(id, clip, voice, request). Clips go to a gitignored folder (runs/); they are generated, never recorded.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

VOICES = ["Samantha", "Daniel", "Karen", "Moira", "Rishi", "Tessa"]


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    out = Path(argv[0])
    spec = argv[argv.index("--tasks") + 1] if "--tasks" in argv else "tools/voice_dev_v5.json,tools/voice_dev_v6.json"
    voices = argv[argv.index("--voices") + 1].split(",") if "--voices" in argv else VOICES
    tasks = [t for f in spec.split(",") for t in json.loads(Path(f).read_text())["tasks"]]
    out.mkdir(parents=True, exist_ok=True)
    with (out / "manifest.jsonl").open("w") as man:
        for i, t in enumerate(tasks):
            voice = voices[i % len(voices)]
            clip = out / f"{t['id']}.wav"
            if not clip.exists():
                subprocess.run(["say", "-v", voice, "--data-format=LEI16@16000", "-o", str(clip), t["request"]],
                               check=True, timeout=60)
            man.write(json.dumps({"id": t["id"], "clip": clip.name, "voice": voice, "request": t["request"]}) + "\n")
    print(f"{len(tasks)} clips in {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
