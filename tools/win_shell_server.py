"""A resident PowerShell in the Windows VM's desktop session for the voice agent's shell steps (voice-v6).

Without it every shell step (volume, dark mode, a screenshot) is one scheduled-task job: about 2.2 s of ssh calls,
file copies and a cold powershell.exe per script. With it, the first shell step of a run starts one hidden, non-admin
PowerShell in the logged-in session (the same scheduled-task path, once) that listens on the guest's loopback only;
every later script goes to it over ``ssh -W`` on one persistent ssh master and runs in a fresh runspace of that
process: same user, same session, same scripts, about 0.05 s. The job path stays the fallback.

Lifetime: the guest server exits by itself after ``IDLE_SECONDS`` without a request, the ssh master after
``IDLE_SECONDS`` without a client; ``python -m tools.vm_shell win --stop`` stops both now (run it after a bench or dev
run). State (the guest port and pid) is in ``state_dir()``, outside the repo.
Protocol: one connection per script; the client sends one line (base64 of the UTF-8 script), the server answers one
line (base64 of the UTF-8 JSON {"rc": int, "out": str}).
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import time
from pathlib import Path

IDLE_SECONDS = 900
SCRIPT_TIMEOUT_MS = 60000
JOB = "voiceshell-resident"


def state_dir() -> Path:
    d = Path(os.environ.get("TG_VOICESHELL_DIR") or f"/tmp/tg-voiceshell-{os.getuid()}")
    d.mkdir(mode=0o700, exist_ok=True)
    return d


def server_script(status_file: str) -> str:
    status = status_file.replace("'", "''")
    return rf"""
$ErrorActionPreference = 'Continue'
$l = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0); $l.Start()
$port = $l.LocalEndpoint.Port
(@{{ready=$true; port=$port; pid=$PID}} | ConvertTo-Json -Compress) | Set-Content -Encoding ascii -LiteralPath '{status}'
$last = Get-Date
$utf8 = New-Object System.Text.UTF8Encoding $false
while ($true) {{
  if (-not $l.Pending()) {{
    if (((Get-Date) - $last).TotalSeconds -gt {IDLE_SECONDS}) {{ break }}
    Start-Sleep -Milliseconds 10; continue
  }}
  $c = $l.AcceptTcpClient(); $last = Get-Date
  try {{
    $c.ReceiveTimeout = 10000
    $st = $c.GetStream(); $r = New-Object System.IO.StreamReader($st, $utf8); $w = New-Object System.IO.StreamWriter($st, $utf8)
    $script = $utf8.GetString([Convert]::FromBase64String($r.ReadLine()))
    $ps = [powershell]::Create(); [void]$ps.AddScript($script); $rc = 0; $out = ''
    try {{
      $h = $ps.BeginInvoke()
      if ($h.AsyncWaitHandle.WaitOne({SCRIPT_TIMEOUT_MS})) {{ $out = ($ps.EndInvoke($h) | Out-String -Width 4096) }} else {{ $ps.Stop(); $rc = 124 }}
    }} catch {{ $rc = 1 }}
    if ($rc -eq 0 -and $ps.InvocationStateInfo.State -eq 'Failed') {{ $rc = 1 }}
    $info = @($ps.Streams.Information | ForEach-Object {{ $_.ToString() }}) -join "`n"
    if ($info) {{ $out = $out + $info + "`n" }}
    $ps.Dispose()
    $resp = @{{rc=$rc; out=$out}} | ConvertTo-Json -Compress
    $w.WriteLine([Convert]::ToBase64String($utf8.GetBytes($resp))); $w.Flush()
  }} catch {{}} finally {{ $c.Close() }}
}}
$l.Stop()
"""


def _ssh(vm) -> tuple[list[str], str]:
    """ssh options on our own persistent master (not the session's sshmux shim), and the target."""
    from demo.winapps.vm import ssh_base

    base = ssh_base(vm)
    opts = ["/usr/bin/ssh", *base[1:-1], "-o", "ControlMaster=auto", "-o", f"ControlPath={state_dir()}/m-%C",
            "-o", f"ControlPersist={IDLE_SECONDS}"]
    return opts, base[-1]


def _state() -> dict:
    try:
        return json.loads((state_dir() / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def start(vm) -> dict:
    """Start the guest server (once per run) and record its port; {} when it did not start."""
    from demo.winapps.vm import REMOTE_JOBS, encoded_powershell, start_interactive

    status_file = rf"{REMOTE_JOBS}\{JOB}\shell.json"
    spec = {"command": ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-WindowStyle",
                        "Hidden", "-EncodedCommand", encoded_powershell(server_script(status_file))]}
    status = start_interactive(vm, JOB, spec, "shell.json", timeout=30)
    if not status.get("ready") or not status.get("port"):
        return {}
    state = {"port": int(status["port"]), "pid": int(status.get("pid") or 0), "started": time.time()}
    (state_dir() / "state.json").write_text(json.dumps(state), encoding="utf-8")
    return state


def _send(vm, port: int, script: str, timeout: float) -> tuple[int, str] | None:
    opts, target = _ssh(vm)
    line = base64.b64encode(script.encode("utf-8")) + b"\n"
    try:
        p = subprocess.run(opts + ["-W", f"127.0.0.1:{port}", target], input=line, capture_output=True,
                           timeout=timeout + 10, check=False)
    except subprocess.TimeoutExpired:
        return 124, ""  # it may have run: never run it twice
    out = p.stdout.strip()
    if not out:
        return None  # nothing listens on that port (the server idled out or was stopped): the script never ran
    try:
        resp = json.loads(base64.b64decode(out).decode("utf-8"))
    except ValueError:
        return 1, ""
    return int(resp.get("rc") or 0), str(resp.get("out") or "")


def run(vm, script: str, timeout: float = 60.0) -> tuple[int, str] | None:
    """Run one script on the resident server, starting it if needed; None when it can't (the caller falls back)."""
    if os.environ.get("TG_VOICESHELL_OFF"):
        return None
    state = _state()
    if state.get("port"):
        got = _send(vm, int(state["port"]), script, timeout)
        if got is not None:
            return got
    state = start(vm)
    return _send(vm, state["port"], script, timeout) if state else None


def stop(vm) -> bool:
    """Stop the guest server and the ssh master; True if a server was recorded."""
    from demo.winapps.vm import stop_interactive

    state = _state()
    if state.get("pid"):
        stop_interactive(vm, {"pid": state["pid"]})
    (state_dir() / "state.json").unlink(missing_ok=True)
    opts, target = _ssh(vm)
    subprocess.run(opts + ["-O", "exit", target], capture_output=True, timeout=15, check=False)
    return bool(state)
