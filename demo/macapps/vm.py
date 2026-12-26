"""Small host-side SSH wrapper for the disposable macOS benchmark VM."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import shlex
from dataclasses import dataclass

REPO = Path(__file__).resolve().parents[2]
VMSSH = Path(__file__).with_name("vmssh.sh")
REMOTE_BENCH_DIR = "bench-macapps"
REMOTE_TG = "tg"


@dataclass(frozen=True)
class VMConfig:
    host: str
    key: Path
    known_hosts: Path
    user: str = "testtt"

    @classmethod
    def from_env_or_args(cls, host: str = "", key: str = "", known_hosts: str = "", user: str = "") -> "VMConfig":
        key_value = key or os.environ.get("MACVM_KEY", "")
        known_value = known_hosts or os.environ.get("MACVM_KNOWN_HOSTS", "")
        if key_value and not known_value:
            sibling = Path(key_value).expanduser().parent / "known_hosts"
            if sibling.exists():
                known_value = str(sibling)
        cfg = cls(
            host=host or os.environ.get("MACVM_HOST", ""),
            key=Path(key_value).expanduser() if key_value else Path(""),
            known_hosts=Path(known_value).expanduser() if known_value else Path(""),
            user=user or os.environ.get("MACVM_USER", "testtt"),
        )
        missing = []
        if not cfg.host:
            missing.append("MACVM_HOST/--vm-host")
        if not key_value:
            missing.append("MACVM_KEY/--vm-key")
        if not known_value:
            missing.append("MACVM_KNOWN_HOSTS/--vm-known-hosts")
        if missing:
            raise ValueError("missing VM configuration: " + ", ".join(missing))
        return cfg

    def env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.update(MACVM_HOST=self.host, MACVM_KEY=str(self.key), MACVM_KNOWN_HOSTS=str(self.known_hosts), MACVM_USER=self.user)
        return env


def run_vm(vm: VMConfig, args: list[str], *, input_bytes: bytes | None = None, timeout: float = 30.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(VMSSH), "exec", *args], input=input_bytes, capture_output=True, timeout=timeout,
        env=vm.env(), check=False,
    )


def remote_json(vm: VMConfig, args: list[str], timeout: float = 30.0) -> dict:
    proc = run_vm(vm, args, timeout=timeout)
    text = proc.stdout.decode(errors="replace").strip().splitlines()
    if not text:
        return {"ok": False, "message": (proc.stderr.decode(errors="replace").strip() or "no remote output"), "returncode": proc.returncode}
    try:
        out = json.loads(text[-1])
    except json.JSONDecodeError:
        return {"ok": False, "message": text[-1], "returncode": proc.returncode}
    out["returncode"] = proc.returncode
    if proc.stderr:
        out["stderr"] = proc.stderr.decode(errors="replace")[-500:]
    return out


def put(vm: VMConfig, local: Path, remote: str, timeout: float = 30.0) -> None:
    proc = subprocess.run([str(VMSSH), "put", str(local), remote], capture_output=True, timeout=timeout, env=vm.env(), check=False)
    if proc.returncode:
        raise RuntimeError(proc.stderr.decode(errors="replace").strip() or f"could not copy {local} to VM")


def get(vm: VMConfig, remote: str, local: Path, timeout: float = 30.0, missing_ok: bool = False) -> bool:
    local.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run([str(VMSSH), "get", remote, str(local)], capture_output=True, timeout=timeout, env=vm.env(), check=False)
    if proc.returncode:
        if missing_ok:
            return False
        raise RuntimeError(proc.stderr.decode(errors="replace").strip() or f"could not copy {remote} from VM")
    return True


def source_tar_bytes() -> bytes:
    buf = io.BytesIO()
    def include(path: str) -> bool:
        parts = Path(path).parts
        return not any(part in {"__pycache__", ".pytest_cache", ".build"} for part in parts) and not path.endswith(".pyc")
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for package in ("grounder", "grounder_tool"):
            for path in sorted((REPO / package).rglob("*")):
                rel = path.relative_to(REPO)
                if include(str(rel)):
                    tar.add(path, arcname=str(rel), recursive=False)
    return buf.getvalue()


def deploy(vm: VMConfig, sync_tiny_source: bool = True) -> None:
    proc = run_vm(vm, ["mkdir", "-p", REMOTE_BENCH_DIR], timeout=15)
    if proc.returncode:
        raise RuntimeError(proc.stderr.decode(errors="replace").strip() or "could not create remote benchmark directory")
    base = Path(__file__).parent
    put(vm, base / "remote.py", f"{REMOTE_BENCH_DIR}/remote.py")
    put(vm, base / "tasks.json", f"{REMOTE_BENCH_DIR}/tasks.json")
    # remote.py resolves task ids across both files and restores the macOSWorld settings baseline on every prepare.
    put(vm, base / "macosworld.json", f"{REMOTE_BENCH_DIR}/macosworld.json")
    # The first-demo invoice tasks and their seeder/checker package (demo/invoice -> bench-macapps/invoice).
    put(vm, base / "invoice_demo.json", f"{REMOTE_BENCH_DIR}/invoice_demo.json")
    run_vm(vm, ["mkdir", "-p", f"{REMOTE_BENCH_DIR}/invoice"], timeout=15)
    for path in sorted((REPO / "demo" / "invoice").glob("*.py")):
        put(vm, path, f"{REMOTE_BENCH_DIR}/invoice/{path.name}")
    # Planner Mac dev sessions and their seeder/checker package (demo/planmac -> bench-macapps/planmac).
    if (base / "planner_mac.json").exists():
        put(vm, base / "planner_mac.json", f"{REMOTE_BENCH_DIR}/planner_mac.json")
        run_vm(vm, ["mkdir", "-p", f"{REMOTE_BENCH_DIR}/planmac"], timeout=15)
        for path in sorted((REPO / "demo" / "planmac").glob("*.py")):
            put(vm, path, f"{REMOTE_BENCH_DIR}/planmac/{path.name}")
    if sync_tiny_source:
        proc = run_vm(vm, ["sh", "-c", f'cd "$HOME/{REMOTE_TG}" && tar -xf -'], input_bytes=source_tar_bytes(), timeout=60)
        if proc.returncode:
            raise RuntimeError(proc.stderr.decode(errors="replace").strip() or "could not sync tiny-grounder source")
        release = REPO / "grounder/extract/macos/.build/release"
        helpers = [path for path in (release / name for name in ("axdump", "mouseclick", "ocrlines")) if path.is_file()]
        if helpers:
            run_vm(vm, ["mkdir", "-p", f"{REMOTE_TG}/grounder/extract/macos/.build/release"], timeout=15)
            for helper in helpers:
                put(vm, helper, f"{REMOTE_TG}/grounder/extract/macos/.build/release/{helper.name}", timeout=30)


def gui_session_ready(vm: VMConfig) -> bool:
    """Whether the SSH user owns an active WindowServer session in the VM."""
    proc = run_vm(vm, ["sh", "-lc", 'uid=$(id -u); launchctl print "gui/$uid" >/dev/null 2>&1'], timeout=8)
    return proc.returncode == 0


def keep_awake(vm: VMConfig, seconds: int) -> None:
    """Prevent the disposable VM's display from sleeping for one attempt without changing settings."""
    seconds = max(30, int(seconds))
    run_vm(
        vm,
        ["sh", "-c", f"nohup caffeinate -diu -t {seconds} >/dev/null 2>&1 &"],
        timeout=8,
    )


def remote_helper_command(operation: str, task_id: str = "", answer: str = "") -> list[str]:
    cmd = [
        "sh", "-c",
        'cd "$HOME/bench-macapps" && "$HOME/tg/.venv/bin/python" remote.py '
        + operation + (" " + shlex.quote(task_id) if task_id else "") + (" --answer " + shlex.quote(answer) if answer else ""),
    ]
    return cmd
