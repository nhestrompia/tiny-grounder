"""Guest-side JSON job launcher used by the Windows benchmark scheduled task."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: job_entry.py JOB.json", file=sys.stderr)
        return 2
    spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    command = [str(part) for part in spec["command"]]
    env = os.environ.copy()
    env.update({str(key): str(value) for key, value in spec.get("env", {}).items()})
    proc = subprocess.run(command, cwd=spec.get("cwd") or None, env=env, check=False)
    return int(proc.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
