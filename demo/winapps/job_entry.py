"""Guest-side JSON job launcher used by the Windows benchmark scheduled task.

The scheduled action runs through pythonw.exe so helper jobs do not open transient console windows on the
benchmark desktop. This entry point therefore owns stdout/stderr capture and the completion markers itself.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import traceback


def main() -> int:
    if len(sys.argv) != 2:
        return 2
    job_path = Path(sys.argv[1])
    jobdir = job_path.parent
    stdout_path = jobdir / "stdout.txt"
    stderr_path = jobdir / "stderr.txt"
    exit_path = jobdir / "exit.txt"
    done_path = jobdir / "done.txt"
    code = 2
    with stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
        try:
            spec = json.loads(job_path.read_text(encoding="utf-8"))
            command = [str(part) for part in spec["command"]]
            env = os.environ.copy()
            env.update({str(key): str(value) for key, value in spec.get("env", {}).items()})
            proc = subprocess.run(command, cwd=spec.get("cwd") or None, env=env, check=False, stdout=stdout, stderr=stderr, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            code = int(proc.returncode)
        except Exception:
            stderr.write((traceback.format_exc() + "\n").encode("utf-8", errors="replace"))
    try:
        exit_path.write_text(f"{code}\n", encoding="ascii")
    finally:
        done_path.write_text("done\n", encoding="ascii")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
