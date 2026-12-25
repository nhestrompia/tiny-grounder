"""Host-side SSH, interactive-session and TCP-tunnel plumbing for the disposable Windows benchmark VM."""
from __future__ import annotations

import base64
import hashlib
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tarfile
import tempfile
import time
from dataclasses import dataclass
from typing import Any, Iterator

REPO = Path(__file__).resolve().parents[2]
REMOTE_TG = r"C:\tg"
REMOTE_BENCH = r"C:\tg\bench"
REMOTE_SCRATCH = r"C:\tg-scratch"
REMOTE_JOBS = r"C:\tg-scratch\winbench-jobs"
PYTHON_CANDIDATES = (r"C:\Program Files\Python312-arm64\python.exe", r"C:\Program Files\Python312\python.exe")


@dataclass(frozen=True)
class VMConfig:
    host: str
    key: Path
    known_hosts: Path
    user: str = "claudee"
    port: int = 22

    @classmethod
    def from_env_or_args(cls, host: str = "", key: str = "", known_hosts: str = "", user: str = "", port: int = 0) -> "VMConfig":
        key_value = key or os.environ.get("WINVM_KEY", "")
        known_value = known_hosts or os.environ.get("WINVM_KNOWN_HOSTS", "")
        if key_value and not known_value:
            sibling = Path(key_value).expanduser().parent / "known_hosts"
            if sibling.exists():
                known_value = str(sibling)
        cfg = cls(
            host=host or os.environ.get("WINVM_HOST", "192.168.64.2"),
            key=Path(key_value).expanduser() if key_value else Path(""),
            known_hosts=Path(known_value).expanduser() if known_value else Path(""),
            user=user or os.environ.get("WINVM_USER", "claudee"),
            port=int(port or os.environ.get("WINVM_PORT", "22")),
        )
        missing = []
        if not cfg.host:
            missing.append("WINVM_HOST/--vm-host")
        if not key_value:
            missing.append("WINVM_KEY/--vm-key")
        if not known_value:
            missing.append("WINVM_KNOWN_HOSTS/--vm-known-hosts")
        if missing:
            raise ValueError("missing VM configuration: " + ", ".join(missing))
        return cfg

    @property
    def target(self) -> str:
        return f"{self.user}@{self.host}"


def ssh_base(vm: VMConfig) -> list[str]:
    return [
        "ssh", "-i", str(vm.key), "-p", str(vm.port), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=8", "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={vm.known_hosts}",
        vm.target,
    ]


def scp_base(vm: VMConfig) -> list[str]:
    return [
        "scp", "-q", "-i", str(vm.key), "-P", str(vm.port), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=8", "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={vm.known_hosts}",
    ]


def encoded_powershell(script: str) -> str:
    return base64.b64encode(script.encode("utf-16le")).decode("ascii")


def remote_ps(vm: VMConfig, script: str, timeout: float = 30.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        ssh_base(vm) + ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded_powershell(script)],
        capture_output=True, timeout=timeout, check=False,
    )


def ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def remote_file_exists(vm: VMConfig, path: str, timeout: float = 10.0) -> bool:
    proc = remote_ps(vm, f"if (Test-Path -LiteralPath {ps_quote(path)}) {{ 'True' }} else {{ 'False' }}", timeout)
    return proc.returncode == 0 and b"True" in proc.stdout


def put(vm: VMConfig, local: Path, remote: str, timeout: float = 30.0) -> None:
    proc = subprocess.run(scp_base(vm) + [str(local), f"{vm.target}:{remote}"], capture_output=True, timeout=timeout, check=False)
    if proc.returncode:
        raise RuntimeError(proc.stderr.decode(errors="replace").strip() or f"could not copy {local} to {remote}")


def get(vm: VMConfig, remote: str, local: Path, timeout: float = 30.0, missing_ok: bool = False) -> bool:
    local.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(scp_base(vm) + [f"{vm.target}:{remote}", str(local)], capture_output=True, timeout=timeout, check=False)
    if proc.returncode:
        if missing_ok:
            return False
        raise RuntimeError(proc.stderr.decode(errors="replace").strip() or f"could not copy {remote} from VM")
    return True


def read_remote_text(vm: VMConfig, remote: str, timeout: float = 15.0) -> str | None:
    with tempfile.TemporaryDirectory(prefix="winvm-read-") as tmp:
        path = Path(tmp) / "out.txt"
        if not get(vm, remote, path, timeout=timeout, missing_ok=True):
            return None
        return path.read_text(encoding="utf-8", errors="replace")


def ensure_remote_dirs(vm: VMConfig) -> None:
    proc = remote_ps(vm, "New-Item -ItemType Directory -Force -Path 'C:\\tg','C:\\tg\\bench','C:\\tg-scratch','C:\\tg-scratch\\winbench-jobs' | Out-Null", 20)
    if proc.returncode:
        raise RuntimeError(proc.stderr.decode(errors="replace").strip() or "could not create remote directories")


def source_tar_bytes() -> bytes:
    buf = io.BytesIO()
    ignored = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".build", ".venv", "bin", "obj"}
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for package in ("grounder", "grounder_tool"):
            for path in sorted((REPO / package).rglob("*")):
                if any(part in ignored for part in path.parts) or path.suffix in {".pyc", ".pyo"}:
                    continue
                tar.add(path, arcname=str(path.relative_to(REPO)), recursive=False)
        for filename in ("pyproject.toml", "LICENSE"):
            tar.add(REPO / filename, arcname=filename)
    return buf.getvalue()


def deploy(vm: VMConfig, sync_tiny_source: bool = True) -> None:
    ensure_remote_dirs(vm)
    with tempfile.TemporaryDirectory(prefix="winapps-deploy-") as tmpdir:
        tmp = Path(tmpdir)
        if sync_tiny_source:
            archive = tmp / "tg-upload.tar.gz"
            archive.write_bytes(source_tar_bytes())
            put(vm, archive, r"C:/tg-scratch/tg-upload.tar.gz", timeout=60)
            proc = remote_ps(vm, "tar -xzf 'C:\\tg-scratch\\tg-upload.tar.gz' -C 'C:\\tg'", timeout=60)
            if proc.returncode:
                raise RuntimeError(proc.stderr.decode(errors="replace").strip() or "could not extract tiny-grounder source")
        base = Path(__file__).parent
        for name in ("remote.py", "tasks.json", "heldout_v2.json", "heldout_v3.json", "heldout_v4.json", "heldout_v5.json", "heldout_v6.json", "heldout_v7.json", "devset.json", "planner_families.json", "families.py", "guest_mcp_bridge.py", "job_entry.py"):
            path = base / name
            if path.exists():
                put(vm, path, f"C:/tg/bench/{name}", timeout=30)
    # One idempotent image repair per deploy: broken text-file associations otherwise squat the
    # desktop with Pick-an-app dialogs that capture foreground and poison every arm's attempts.
    try:
        repair = run_interactive(vm, "fix-associations", helper_spec("fix-associations", ""), timeout=45)
        out = str(repair.get("stdout") or "")
        if '"ok": false' in out or '"ok":false' in out:
            print(f"warning: association repair reported failure: {out[-200:]}")
    except Exception as exc:
        print(f"warning: association repair could not run: {exc}")


def safe_job_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", text)[:80].strip("-.") or "job"


def write_job_files(vm: VMConfig, job: str, spec: dict[str, Any]) -> str:
    jobdir = rf"{REMOTE_JOBS}\{job}"
    quoted = ps_quote(jobdir)
    cleanup = "@('stdout.txt','stderr.txt','exit.txt','done.txt','ready.json','child.stderr.txt','job.json','job.cmd') | ForEach-Object { Remove-Item -Force (Join-Path " + quoted + " $_) -ErrorAction SilentlyContinue }"
    remote_ps(vm, f"New-Item -ItemType Directory -Force -Path {quoted} | Out-Null; {cleanup}", 15)
    with tempfile.TemporaryDirectory(prefix="winjob-") as tmpdir:
        tmp = Path(tmpdir)
        job_json = tmp / "job.json"
        job_json.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        put(vm, job_json, jobdir.replace("\\", "/") + "/job.json", 20)
    return jobdir


def schedule_job(vm: VMConfig, job: str, jobdir: str) -> None:
    digest = hashlib.sha1(job.encode("utf-8")).hexdigest()[:8]
    task = "tg-winbench-" + safe_job_name(job)[:31].rstrip("-.") + "-" + digest
    pythonw = PYTHON_CANDIDATES[0].replace("python.exe", "pythonw.exe")
    arguments = "\"" + rf"{REMOTE_BENCH}\job_entry.py" + "\" \"" + jobdir + r"\job.json" + "\""
    quoted_task = ps_quote(task)
    quoted_pythonw = ps_quote(pythonw)
    quoted_arguments = ps_quote(arguments)
    quoted_user = ps_quote(vm.user)
    script = (
        f"$action = New-ScheduledTaskAction -Execute {quoted_pythonw} -Argument {quoted_arguments}; "
        f"$principal = New-ScheduledTaskPrincipal -UserId {quoted_user} -LogonType Interactive; "
        f"Register-ScheduledTask -TaskName {quoted_task} -Action $action -Principal $principal -Force -ErrorAction Stop | Out-Null; "
        f"Start-ScheduledTask -TaskName {quoted_task} -ErrorAction Stop"
    )
    proc = remote_ps(vm, script, 20)
    if proc.returncode:
        raise RuntimeError(proc.stderr.decode(errors="replace").strip() or "could not start interactive scheduled task")


def collect_job(vm: VMConfig, jobdir: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in ("stdout.txt", "stderr.txt", "exit.txt"):
        out[name.removesuffix(".txt")] = read_remote_text(vm, jobdir.replace("\\", "/") + "/" + name, 15) or ""
    try:
        out["returncode"] = int((out.pop("exit") or "").strip())
    except ValueError:
        out["returncode"] = None
    return out


def run_interactive(vm: VMConfig, job: str, spec: dict[str, Any], timeout: float = 90.0) -> dict[str, Any]:
    """Run one short Python job in the interactive desktop session and return captured output."""
    job = safe_job_name(job)
    jobdir = write_job_files(vm, job, spec)
    schedule_job(vm, job, jobdir)
    done = jobdir + r"\done.txt"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if remote_file_exists(vm, done, 8):
            result = collect_job(vm, jobdir)
            result["jobdir"] = jobdir
            return result
        time.sleep(0.4)
    result = collect_job(vm, jobdir)
    result.update(jobdir=jobdir, timeout=True)
    return result


def start_interactive(vm: VMConfig, job: str, spec: dict[str, Any], ready_file: str, timeout: float = 30.0) -> dict[str, Any]:
    """Start a long-running interactive job and wait for its JSON ready/status file."""
    job = safe_job_name(job)
    jobdir = write_job_files(vm, job, spec)
    schedule_job(vm, job, jobdir)
    ready = jobdir + "\\" + ready_file
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        text = read_remote_text(vm, ready.replace("\\", "/"), 8)
        if text:
            try:
                status = json.loads(text)
            except json.JSONDecodeError:
                status = {"error": "invalid ready json", "raw": text}
            status["jobdir"] = jobdir
            return status
        if remote_file_exists(vm, jobdir + r"\done.txt", 8):
            result = collect_job(vm, jobdir)
            result.update(jobdir=jobdir, error="job exited before ready")
            return result
        time.sleep(0.35)
    result = collect_job(vm, jobdir)
    result.update(jobdir=jobdir, error="timed out waiting for interactive job", timeout=True)
    return result


def start_mcp_server(vm: VMConfig, job: str, command: list[str], env: dict[str, str] | None = None,
                     cwd: str = REMOTE_TG, timeout: float = 30.0) -> dict[str, Any]:
    """Start one MCP stdio server inside the interactive desktop session behind guest_mcp_bridge."""
    job = safe_job_name(job)
    jobdir = rf"{REMOTE_JOBS}\{job}"
    ensure_remote_dirs(vm)
    quoted = ps_quote(jobdir)
    cleanup = "@('stdout.txt','stderr.txt','exit.txt','done.txt','ready.json','child.stderr.txt','job.json','job.cmd') | ForEach-Object { Remove-Item -Force (Join-Path " + quoted + " $_) -ErrorAction SilentlyContinue }"
    remote_ps(vm, f"New-Item -ItemType Directory -Force -Path {quoted} | Out-Null; {cleanup}", 15)
    bridge = {
        "command": [str(part) for part in command],
        "env": env or {},
        "cwd": cwd,
        "status_file": jobdir + r"\ready.json",
        "stderr_file": jobdir + r"\child.stderr.txt",
    }
    with tempfile.TemporaryDirectory(prefix="winbridge-") as tmpdir:
        path = Path(tmpdir) / "bridge.json"
        path.write_text(json.dumps(bridge, ensure_ascii=False), encoding="utf-8")
        put(vm, path, jobdir.replace("\\", "/") + "/bridge.json", 20)
    outer = {
        "command": [PYTHON_CANDIDATES[0], rf"{REMOTE_BENCH}\guest_mcp_bridge.py", "--config", jobdir + r"\bridge.json"],
        "cwd": REMOTE_BENCH,
        "env": {"PYTHONPATH": REMOTE_TG},
    }
    return start_interactive(vm, job, outer, "ready.json", timeout=timeout)


def stop_interactive(vm: VMConfig, status: dict[str, Any]) -> None:
    """Stop the bridge and its child process tree. Harness cleanup is outside the agent's GUI-only sandbox."""
    pids = []
    for key in ("child_pid", "pid"):
        try:
            value = int(status.get(key) or 0)
        except (TypeError, ValueError):
            value = 0
        if value:
            pids.append(value)
    if not pids:
        return
    pid_list = ",".join(str(pid) for pid in sorted(set(pids)))
    script = f"""
$roots = @({pid_list})
$all = New-Object System.Collections.Generic.List[int]
$queue = New-Object System.Collections.Generic.Queue[int]
foreach ($root in $roots) {{ $queue.Enqueue([int]$root) }}
while ($queue.Count -gt 0) {{
  $procId = $queue.Dequeue()
  if ($all.Contains($procId)) {{ continue }}
  $all.Add($procId)
  Get-CimInstance Win32_Process -Filter "ParentProcessId=$procId" -ErrorAction SilentlyContinue | ForEach-Object {{ $queue.Enqueue([int]$_.ProcessId) }}
}}
foreach ($procId in ($all | Sort-Object -Descending)) {{ Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue }}
"""
    remote_ps(vm, script, 15)


@contextmanager
def tcp_tunnel(vm: VMConfig, remote_port: int) -> Iterator[int]:
    """Forward 127.0.0.1:<local> on the Mac to 127.0.0.1:<remote_port> in the guest."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        local_port = int(probe.getsockname()[1])
    cmd = ssh_base(vm)[: -1] + [
        "-N", "-L", f"127.0.0.1:{local_port}:127.0.0.1:{int(remote_port)}", vm.target,
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        # Do not probe the forwarded port with a real TCP connection: the guest bridge accepts exactly
        # one MCP client, so even a readiness probe would consume that connection. A live ssh process after
        # a short bind interval is enough; subsequent MCP connection errors are reported by the proxy.
        time.sleep(0.35)
        if proc.poll() is not None:
            stderr = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
            raise RuntimeError(stderr.strip() or "ssh tunnel exited")
        yield local_port
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()


def helper_spec(operation: str, task_id: str, answer: str = "", turn: int | None = None) -> dict[str, Any]:
    args = [operation, task_id]
    if answer:
        args += ["--answer", answer]
    if turn is not None:
        args += ["--turn", str(turn)]
    return {
        "command": [PYTHON_CANDIDATES[0], rf"{REMOTE_BENCH}\remote.py", *args],
        "cwd": REMOTE_BENCH,
        "env": {"PYTHONPATH": REMOTE_TG},
    }


def run_helper(vm: VMConfig, operation: str, task_id: str, answer: str = "", timeout: float = 90.0,
               turn: int | None = None) -> dict[str, Any]:
    result = run_interactive(vm, f"{operation}-{task_id}", helper_spec(operation, task_id, answer, turn), timeout=timeout)
    # Windows batch redirection occasionally becomes visible through OpenSSH a fraction of a second after
    # the done marker. Re-read the completed job output briefly before declaring the helper result invalid.
    for attempt in range(8):
        stdout = str(result.get("stdout") or "")
        lines = [line.strip() for line in stdout.splitlines() if line.strip()]
        if lines:
            try:
                parsed = json.loads(lines[-1])
                parsed["job"] = result
                return parsed
            except json.JSONDecodeError:
                pass
        if attempt + 1 < 8 and result.get("jobdir"):
            time.sleep(0.35)
            result = {**result, **collect_job(vm, str(result["jobdir"]))}
    return {"ok": False, "message": "no remote JSON output", "job": result}
