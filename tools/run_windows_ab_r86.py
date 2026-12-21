#!/usr/bin/env python3
"""Post-merge Windows release run: pinned tiny-grounder (16ff35e) versus windows-mcp, cua-driver, terminator and agent-desktop, interleaved per task."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys

MAIN = Path("/Users/nhestrompia/Projects/tiny-grounder")
PINNED = Path("/Users/nhestrompia/Projects/tiny-grounder-ab-r80")
PINNED_SHA = "16ff35eebb14e6564dce9db532e2de90859779ee"
ARMS = {"N-16ff35e": "tiny-grounder", "W-windows-mcp": "windows-mcp", "C-cua-driver": "cua-driver", "T-terminator": "terminator", "A-agent-desktop": "agent-desktop"}
TINY = "N-16ff35e"
EXES = {"C-cua-driver": r"C:\bench-tools\cua-driver\cua-driver.exe", "T-terminator": r"C:\bench-tools\terminator\node_modules\terminator-mcp-win32-arm64-msvc\terminator-mcp-agent.exe", "A-agent-desktop": r"C:\bench-tools\agent-desktop\agent-desktop.exe"}
OUT = MAIN / "runs/windows/ab-r86"
BUSY = MAIN / "runs/windows/VM_BUSY.txt"
VM_KEY = MAIN / "runs/windows/utm/ssh/id_ed25519"
TASKS = [
    "v2-calc-to-notepad", "v2-count-write-note", "v2-explorer-copy-two", "v2-explorer-copy-create-two",
    "v2-explorer-count-txt", "v2-explorer-deep-rename", "v2-explorer-move-three", "v2-notepad-code-rename",
    "v2-notepad-merge-lines", "v2-taskmgr-end-worker", "v2-regedit-create-value", "v2-eventviewer-event-id",
    "v2-7zip-extract-nested", "v2-vlc-two-prefs", "v2-libreoffice-calc-sum", "v2-notepad-saveas-nested",
    "v2-paint-resize-canvas", "dev-services-startup-type", "dev-services-status-report", "dev-regedit-create-dword",
    "dev-vlc-playlist-tree",
]
AGENT_ARGS = ["--agent", "claude:claude-haiku-5-5"]

DEPLOY_N = r'''
import hashlib, json, re, subprocess, sys, tempfile
from pathlib import Path
from demo.winapps.vm import VMConfig, ensure_remote_dirs, put, remote_ps, source_tar_bytes
root = Path.cwd()
vm = VMConfig.from_env_or_args(key=sys.argv[1])
ensure_remote_dirs(vm)
with tempfile.TemporaryDirectory(prefix="ab-r86-source-") as temp:
    archive = Path(temp) / "tg-upload.tar.gz"
    archive.write_bytes(source_tar_bytes())
    put(vm, archive, "C:/tg-scratch/tg-upload.tar.gz", timeout=60)
deploy_and_hash = r"""
tar -xzf 'C:\tg-scratch\tg-upload.tar.gz' -C 'C:\tg'
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$paths = @{
  CORE = 'C:\tg\grounder_tool\server\core.py'
  MCP_APP = 'C:\tg\grounder_tool\server\mcp_app.py'
  UIA_SERIALIZATION = 'C:\tg\grounder_tool\server\uia_serialization.py'
  UIA_TEXT_BLOCKS = 'C:\tg\grounder_tool\server\uia_text_blocks.py'
  UIA = 'C:\tg\grounder_tool\server\uia.py'
  UIA_FOCUS = 'C:\tg\grounder_tool\server\uia_focus.py'
}
foreach ($name in $paths.Keys) {
  $hash = (Get-FileHash -LiteralPath $paths[$name] -Algorithm SHA256).Hash
  Write-Output ($name + '=' + $hash)
}
"""
proc = remote_ps(vm, deploy_and_hash, timeout=90)
if proc.returncode:
    print(proc.stderr.decode(errors="replace"), file=sys.stderr)
    raise SystemExit(proc.returncode)
remote_text = proc.stdout.decode(errors="replace") + proc.stderr.decode(errors="replace")
remote_hashes = {k.lower(): v.upper() for k, v in re.findall(r"(?im)^(CORE|MCP_APP|UIA_SERIALIZATION|UIA_TEXT_BLOCKS|UIA_FOCUS|UIA)=([0-9a-f]{64})\s*$", remote_text)}
local_hashes = {
    name: hashlib.sha256((root / relative).read_bytes()).hexdigest().upper()
    for name, relative in {
        "core": "grounder_tool/server/core.py",
        "mcp_app": "grounder_tool/server/mcp_app.py",
        "uia_serialization": "grounder_tool/server/uia_serialization.py",
        "uia_text_blocks": "grounder_tool/server/uia_text_blocks.py",
        "uia": "grounder_tool/server/uia.py",
        "uia_focus": "grounder_tool/server/uia_focus.py",
    }.items()
}
if remote_hashes != local_hashes:
    print(json.dumps({"local_hashes": local_hashes, "remote_hashes": remote_hashes, "output": remote_text[-500:]}), file=sys.stderr)
    raise SystemExit(9)
git_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
print(json.dumps({"git_sha": git_sha, "local_hashes": local_hashes, "remote_hashes": remote_hashes}))
'''

VERIFY_W = r'''
import hashlib, json, re, sys
from demo.winapps.vm import VMConfig, remote_ps
vm = VMConfig.from_env_or_args(key=sys.argv[1])
script = r"""
$root = 'C:\bench-tools\windows-mcp'
if (-not (Test-Path -LiteralPath $root)) { throw 'windows-mcp install directory is missing' }
$files = Get-ChildItem -LiteralPath $root -Recurse -File | Sort-Object FullName
$manifest = @($files | ForEach-Object { $_.FullName.Substring($root.Length).TrimStart('\') + '=' + (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash }) -join "`n"
$bytes = [System.Text.Encoding]::UTF8.GetBytes($manifest)
$hasher = [System.Security.Cryptography.SHA256]::Create()
$sha = $hasher.ComputeHash($bytes)
$digest = ([System.BitConverter]::ToString($sha)).Replace('-', '')
$python = 'C:\Users\claudee\AppData\Local\Programs\Python\Python314\python.exe'
$version = & $python -c "import site,importlib.metadata as m; site.addsitedir(r'C:\bench-tools\windows-mcp'); print(m.version('windows-mcp'))"
Write-Output ('VERSION=' + $version)
Write-Output ('PACKAGE_TREE_SHA256=' + $digest)
"""
proc = remote_ps(vm, script, timeout=90)
if proc.returncode:
    print(proc.stderr.decode(errors="replace"), file=sys.stderr)
    raise SystemExit(proc.returncode)
text = proc.stdout.decode(errors="replace") + proc.stderr.decode(errors="replace")
version = re.search(r"(?m)^VERSION=(.+)$", text)
digest = re.search(r"(?m)^PACKAGE_TREE_SHA256=([0-9A-F]{64})\s*$", text)
if not version or version.group(1).strip() != "0.9.1" or not digest:
    print(text[-1000:], file=sys.stderr)
    raise SystemExit(9)
print(json.dumps({"version": version.group(1).strip(), "package_tree_sha256": digest.group(1)}))
'''

VERIFY_EXE = r'''
import json, re, sys
from demo.winapps.vm import VMConfig, remote_ps
vm = VMConfig.from_env_or_args(key=sys.argv[1])
exe = sys.argv[2]
proc = remote_ps(vm, "Write-Output ('EXE_SHA256=' + (Get-FileHash -LiteralPath '" + exe + "' -Algorithm SHA256).Hash)", timeout=90)
text = proc.stdout.decode(errors="replace") + proc.stderr.decode(errors="replace")
found = re.search(r"(?m)^EXE_SHA256=([0-9A-F]{64})\s*$", text)
if proc.returncode or not found:
    print(text[-1000:], file=sys.stderr)
    raise SystemExit(9)
print(json.dumps({"exe": exe, "exe_sha256": found.group(1)}))
'''

COMMON_DEPLOY = r'''
import sys
from demo.winapps.vm import VMConfig, deploy
vm = VMConfig.from_env_or_args(key=sys.argv[1])
deploy(vm, sync_tiny_source=False)
'''


def run(cmd: list[str], *, cwd: Path, env: dict[str, str] | None = None, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, env=env, text=True, check=False,
                          stdout=subprocess.PIPE if capture else None,
                          stderr=subprocess.PIPE if capture else None)


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def record_paths(arm: str, task: str) -> list[Path]:
    tool = ARMS[arm]
    return [OUT / arm / "logs" / f"claude-claude-haiku-5-5__{tool}__{task}__{repeat}.json" for repeat in range(2)]


def clean_quota_records() -> None:
    for arm in ARMS:
        logs = OUT / arm / "logs"
        if logs.exists():
            for path in logs.glob("*.json"):
                if read_json(path).get("invalid_reason") == "quota_exhausted":
                    path.unlink(missing_ok=True)


def complete(arm: str, task: str) -> bool:
    records = [read_json(path) for path in record_paths(arm, task)]
    return all(r and r.get("valid") is not False and r.get("invalid_reason") != "quota_exhausted" for r in records)


def make_schedule() -> list[tuple[str, str]]:
    tasks = list(TASKS)
    random.Random(68).shuffle(tasks)
    schedule = []
    arms = list(ARMS)
    for i, task in enumerate(tasks):
        rotated = arms[i % len(arms):] + arms[:i % len(arms)]
        schedule.extend((task, arm) for arm in rotated)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "schedule.json").write_text(json.dumps({
        "tasks_seed": 67,
        "tasks": tasks,
        "order": [
            {"task": task, "arm": arm, "repeat_indices": [0, 1]}
            for task, arm in schedule
        ],
        "arm_commits": {"W-windows-mcp": "windows-mcp==0.9.1 wheel sha256 2decd3274276211490c52042ec59b2bd35dd3bc9b43416dff304502df92b4d29", TINY: PINNED_SHA, "C-cua-driver": "cua-driver-rs 0.73.1 (demo/winapps/tools.py pin)", "T-terminator": "terminator-mcp-agent 0.24.28 (pin)", "A-agent-desktop": "agent-desktop 1.4.0 (pin)"},
    }, indent=2) + "\n", encoding="utf-8")
    return schedule


def compile_embedded_scripts() -> None:
    """Catch syntax errors in every Python program passed to `python -c` before a run."""
    scripts = {
        "DEPLOY_N": DEPLOY_N,
        "VERIFY_W": VERIFY_W,
        "VERIFY_W_LAUNCH": "import sys\nfrom demo.winapps.vm import VMConfig\n" + VERIFY_W,
        "COMMON_DEPLOY": COMMON_DEPLOY,
        "VERIFY_EXE": VERIFY_EXE,
    }
    for label, script in scripts.items():
        compile(script, f"<{label}>", "exec")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    dry_run = "--dry-run" in sys.argv
    compile_embedded_scripts()
    busy_lines = BUSY.read_text(encoding="utf-8").splitlines() if BUSY.exists() else []
    if not dry_run and (not busy_lines or busy_lines[-1].strip() != "busy: ab-r86"):
        raise RuntimeError("VM_BUSY.txt must end with 'busy: ab-r86' before launching")
    if PINNED.resolve() in {MAIN.resolve(), Path(__file__).resolve().parents[1]} or subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=PINNED, text=True).strip() != PINNED_SHA:
        raise RuntimeError("N must use the separate pinned r86 checkout")
    schedule = make_schedule()
    env = {**os.environ, "PYTHONPATH": str(PINNED)}
    py = PINNED / ".venv/bin/python"
    if PINNED.joinpath(".venv").is_symlink() or not py.exists():
        raise RuntimeError("pinned N checkout needs a real independent .venv")
    imported = run([str(py), "-c", "import grounder_tool; print(grounder_tool.__file__)"], cwd=PINNED, env=env, capture=True)
    if imported.returncode or PINNED.resolve() not in Path(imported.stdout.strip()).resolve().parents:
        raise RuntimeError("pinned N environment imports code outside its checkout")
    if dry_run:
        print(json.dumps({"tasks": json.loads((OUT / "schedule.json").read_text())["tasks"], "attempts": len(schedule) * 2, "pinned_checkout": str(PINNED), "pinned_sha": PINNED_SHA, "embedded_scripts_compiled": True}, indent=2))
        return 0

    common_marker = OUT / "common-bench-deployed.json"
    if not common_marker.exists():
        result = run([str(py), "-c", COMMON_DEPLOY, str(VM_KEY)], cwd=PINNED, env=env, capture=True)
        if result.returncode:
            print(f"common benchmark asset deployment failed: {result.stderr[-2000:]} {result.stdout[-2000:]}", file=sys.stderr)
            return 3
        common_marker.write_text(json.dumps({"from_commit": PINNED_SHA, "sync_tiny_source": False}) + "\n", encoding="utf-8")

    clean_quota_records()
    deployments = OUT / "deployment.jsonl"
    wheel_sha = "2decd3274276211490c52042ec59b2bd35dd3bc9b43416dff304502df92b4d29"
    for task, arm in schedule:
        if complete(arm, task):
            print(f"SKIP {arm}/{task} already recorded", flush=True)
            continue
        if arm == TINY:
            proof_proc = run([str(py), "-c", DEPLOY_N, str(VM_KEY)], cwd=PINNED, env=env, capture=True)
        elif arm in EXES:
            proof_proc = run([str(py), "-c", VERIFY_EXE, str(VM_KEY), EXES[arm]], cwd=PINNED, env=env, capture=True)
        else:
            verify_w = r'''
import sys
from demo.winapps.vm import VMConfig
''' + VERIFY_W
            proof_proc = run([str(py), "-c", verify_w, str(VM_KEY)], cwd=PINNED, env=env, capture=True)
        if proof_proc.returncode:
            print(f"deployment verification failed for {arm}: {proof_proc.stderr[-1000:]}", file=sys.stderr, flush=True)
            return 3
        try:
            proof = json.loads(proof_proc.stdout.strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError):
            print(f"could not parse {arm} deploy proof: {proof_proc.stdout[-500:]}", file=sys.stderr, flush=True)
            return 3
        if arm in EXES:
            if not proof.get("exe_sha256"):
                print(f"{arm} install proof missing: {proof}", file=sys.stderr, flush=True)
                return 3
        elif arm == TINY:
            if proof.get("git_sha") != PINNED_SHA or proof.get("local_hashes") != proof.get("remote_hashes"):
                print(f"N deployment proof mismatch: {proof}", file=sys.stderr, flush=True)
                return 3
        elif proof.get("version") != "0.9.1" or len(proof.get("package_tree_sha256", "")) != 64:
            print(f"W deployment proof mismatch: {proof}", file=sys.stderr, flush=True)
            return 3
        with deployments.open("a", encoding="utf-8") as f:
            for repeat in range(2):
                f.write(json.dumps({
                    "task": task, "arm": arm, "repeat": repeat,
                    "pinned_wheel_sha256": wheel_sha if arm.startswith("W-") else None,
                    **proof,
                }) + "\n")
        out = OUT / arm
        cmd = [str(py), "-m", "demo.winapps.bench", "--out", str(out), *AGENT_ARGS,
               "--tools", ARMS[arm], "--tasks-file", str(PINNED / "demo/winapps/devset.json"),
               "--tasks", task, "--repeats", "2", "--no-deploy", "--vm-key", str(VM_KEY)]
        print(f"RUN {arm}/{task} x2", flush=True)
        result = run(cmd, cwd=PINNED, env=env)
        if result.returncode == 2:
            clean_quota_records()
            print("agent quota reached; restart wrapper will resume after its cooldown", flush=True)
            return 2
        if result.returncode == 3:
            return 3
        if result.returncode not in (0, 1):
            print(f"benchmark returned unexpected code {result.returncode} for {arm}/{task}", file=sys.stderr)
            return result.returncode
    print("r86 schedule complete", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
