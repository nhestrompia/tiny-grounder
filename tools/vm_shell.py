"""Run one shell script on a benchmark VM for the voice agent (``GROUNDER_VOICE_SHELL``; see
planner/src/grounder_planner/assistant/shell.py).

    GROUNDER_VOICE_SHELL="/path/.venv/bin/python -m tools.vm_shell mac"   # the Mac VM (bash)
    GROUNDER_VOICE_SHELL="/path/.venv/bin/python -m tools.vm_shell win"   # the Windows VM (PowerShell, desktop session)

The script is the last argument; its stdout is printed and its exit code returned. macOS runs it with bash over the
VM's ssh; Windows runs it in the logged-in desktop session (a hidden, non-admin PowerShell job), so per-user settings
and the screen are the user's: on one resident PowerShell that the first call starts
(tools/win_shell_server.py, ~0.05 s a script after that), else as a scheduled-task job (~2.2 s). After a run:
``python -m tools.vm_shell win --stop`` stops the resident PowerShell and its ssh master. The VM lock is NOT taken here: the voice session that calls this already holds it
(tools/vm_mcp.py). VM settings come from the environment (MACVM_*, WINVM_*); nothing is printed about them.
"""
from __future__ import annotations

import base64
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("mac", "win"):
        print("usage: python -m tools.vm_shell mac|win SCRIPT", file=sys.stderr)
        return 2
    kind, script = argv
    if kind == "mac":
        from demo.macapps.vm import VMConfig, run_vm

        p = run_vm(VMConfig.from_env_or_args(), ["bash", "-c", script], timeout=60)
        out = p.stdout if isinstance(p.stdout, str) else (p.stdout or b"").decode(errors="replace")
        sys.stdout.write(out)
        return p.returncode
    from demo.winapps.vm import VMConfig, run_interactive
    from tools import win_shell_server

    vm = VMConfig.from_env_or_args()
    if script == "--stop":
        print("resident shell stopped" if win_shell_server.stop(vm) else "no resident shell recorded")
        return 0
    fast = win_shell_server.run(vm, script)  # the run's resident PowerShell (tools/win_shell_server.py)
    if fast is not None:
        sys.stdout.write(fast[1])
        return fast[0]

    encoded = base64.b64encode(script.encode("utf-16-le")).decode()
    spec = {"command": ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
                        "-EncodedCommand", encoded]}
    res = run_interactive(vm, f"voiceshell-{int(time.time() * 1000) % 10**9}", spec, 60)
    sys.stdout.write(str(res.get("stdout") or ""))
    return 124 if res.get("timeout") else int(res.get("returncode") or 0)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
