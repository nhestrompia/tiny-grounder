"""Memory added by the listener's VAD + Smart Turn, as macOS ``phys_footprint`` (counts compressed pages; RSS shrinks
under memory compression and gave negative deltas). Each arm runs in a fresh process.

    planner/.venv/bin/python -m tools.voice_ux_ram [CLIPS]

* ``cold``: numpy + onnxruntime imported, then VAD + Smart Turn loaded and run over the complete clip set.
* ``with_asr``: Parakeet loaded and warmed first (a real session), then the same.
Added = footprint after the runs - footprint before loading. CPU: seconds per second of audio.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CHILD = r'''
import ctypes, json, sys, time
sys.path.insert(0, sys.argv[3])
import numpy as np, onnxruntime as ort

def footprint_mb():
    lib = ctypes.CDLL("/usr/lib/libproc.dylib")
    buf = (ctypes.c_uint64 * 64)()
    lib.proc_pid_rusage(__import__("os").getpid(), 2, ctypes.byref(buf))  # RUSAGE_INFO_V2
    return buf[2 + 7] / 2**20  # after the 16-byte uuid: user, system, idle, interrupt, pageins, wired, resident, footprint

if sys.argv[1] == "with_asr":
    from grounder_planner.speech.asr import make_asr
    a = make_asr("parakeet"); a.load(); a.transcribe(np.zeros(48000, np.float32))
import gc; gc.collect()
before = footprint_mb()
from grounder_planner.speech import turn_models as tm
from grounder_planner.speech.audio import read_wav
vad, turn = tm.SileroVAD(), tm.SmartTurn()
loaded = footprint_mb()
clips = __import__("pathlib").Path(sys.argv[2])
man = json.loads((clips / "manifest.json").read_text())
cpu_v = cpu_t = audio = 0.0
for e in man:
    x = np.asarray(read_wav(clips / e["file"])[0], dtype=np.float32)
    vad.reset(); t = time.process_time()
    for i in range(0, len(x) - 511, 512):
        vad.prob(x[i:i + 512])
    cpu_v += time.process_time() - t; t = time.process_time()
    turn.predict(x[: int((e["speech_end"] + 0.2) * 16000)]); cpu_t += time.process_time() - t
    audio += len(x) / 16000
after = footprint_mb()
print(json.dumps({"arm": sys.argv[1], "before_mb": round(before, 1), "added_at_load_mb": round(loaded - before, 1),
                  "added_after_runs_mb": round(after - before, 1), "audio_s": round(audio, 1),
                  "vad_cpu_s_per_audio_s": round(cpu_v / audio, 4), "turn_cpu_ms_per_call": round(cpu_t / len(man) * 1000, 1),
                  "cpu_s_per_audio_s": round((cpu_v + cpu_t) / audio, 4)}))
'''


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    clips = Path(argv[0]) if argv else REPO / "runs" / "voice-ux" / "clips" / "complete"
    rows = []
    for arm in ("cold", "with_asr", "cold", "with_asr"):
        p = subprocess.run([sys.executable, "-c", CHILD, arm, str(clips), str(REPO / "planner" / "src")],
                           capture_output=True, text=True, check=True)
        rows.append(json.loads(p.stdout.strip().splitlines()[-1]))
        print(json.dumps(rows[-1]), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
