#!/usr/bin/env python3
"""Interleaved same-window Windows UIA A/B run for ef91b75 versus addc845."""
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
ARMS = {
    "A-ef91b75": (Path("/Users/nhestrompia/Projects/tiny-grounder-ab-a"), "ef91b7500cde841bf276de6131ffe14684109a25"),
    "B-addc845": (Path("/Users/nhestrompia/Projects/tiny-grounder-ab-b"), "addc84564a1bd37d0f29ce55b5fefe0a8ebcc68e"),
}
OUT = MAIN / "runs/windows/ab-r59"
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
AGENT_ARGS = ["--agent", "claude:claude-haiku-5-5", "--tools", "tiny-grounder"]
DEPLOY_SOURCE = r'''
import hashlib, json, re, subprocess, sys, tempfile
from pathlib import Path
from demo.winapps.vm import VMConfig, ensure_remote_dirs, put, remote_ps, source_tar_bytes
root = Path.cwd()
vm = VMConfig.from_env_or_args(key=sys.argv[1])
ensure_remote_dirs(vm)
with tempfile.TemporaryDirectory(prefix="ab-r59-source-") as temp:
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
remote_hashes = {k.lower(): v.upper() for k, v in re.findall(r"(?im)^(CORE|MCP_APP|UIA_SERIALIZATION)=([0-9a-f]{64})\s*$", remote_text)}
local_hashes = {
    name: hashlib.sha256((root / relative).read_bytes()).hexdigest().upper()
    for name, relative in {
        "core": "grounder_tool/server/core.py",
        "mcp_app": "grounder_tool/server/mcp_app.py",
        "uia_serialization": "grounder_tool/server/uia_serialization.py",
    }.items()
}
if remote_hashes != local_hashes:
    print(json.dumps({"local_hashes": local_hashes, "remote_hashes": remote_hashes, "output": remote_text[-500:]}), file=sys.stderr)
    raise SystemExit(9)
git_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
print(json.dumps({"git_sha": git_sha, "local_hashes": local_hashes, "remote_hashes": remote_hashes}))
'''
COMMON_DEPLOY = r'''
import sys
from demo.winapps.vm import VMConfig, deploy
vm = VMConfig.from_env_or_args(key=sys.argv[1])
deploy(vm, sync_tiny_source=False)
'''


def run(cmd: list[str], *, cwd: Path, env: dict[str, str] | None = None, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, cwd=cwd, env=env, text=True, check=False,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )


def git_head(root: Path) -> str:
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def record_paths(arm: str, task: str) -> list[Path]:
    out = OUT / arm / "logs"
    return [out / f"claude-claude-haiku-5-5__tiny-grounder__{task}__{repeat}.json" for repeat in range(2)]


def clean_quota_records() -> None:
    for arm in ARMS:
        logs = OUT / arm / "logs"
        if not logs.exists():
            continue
        for path in logs.glob("*.json"):
            record = read_json(path)
            if record.get("invalid_reason") == "quota_exhausted":
                path.unlink(missing_ok=True)


def complete(arm: str, task: str) -> bool:
    paths = record_paths(arm, task)
    records = [read_json(path) for path in paths]
    return all(r and r.get("valid") is not False and r.get("invalid_reason") != "quota_exhausted" for r in records)


def write_schedule() -> list[tuple[str, str]]:
    tasks = list(TASKS)
    random.Random(59).shuffle(tasks)
    schedule: list[tuple[str, str]] = []
    for i, task in enumerate(tasks):
        first = list(ARMS)[i % 2]
        second = list(ARMS)[(i + 1) % 2]
        schedule.extend((task, arm) for arm in (first, second))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "schedule.json").write_text(json.dumps({
        "tasks_seed": 59,
        "tasks": tasks,
        "order": [{"task": task, "arm": arm, "repeats": 2} for task, arm in schedule],
        "arm_commits": {arm: sha for arm, (_, sha) in ARMS.items()},
    }, indent=2) + "\n", encoding="utf-8")
    return schedule


def verify_local_arm(arm: str, root: Path, expected_sha: str) -> None:
    actual = git_head(root)
    if actual != expected_sha:
        raise RuntimeError(f"{arm} worktree at {actual}; expected {expected_sha}")
    py = root / ".venv/bin/python"
    probe = run([str(py), "-c", "import grounder_tool; print(grounder_tool.__file__)"], cwd=root, env={**os.environ, "PYTHONPATH": str(root)}, capture=True)
    if probe.returncode:
        raise RuntimeError(f"{arm} environment import probe failed")
    imported = Path(probe.stdout.strip()).resolve()
    if root.resolve() not in imported.parents:
        raise RuntimeError(f"{arm} imports {imported}, outside its worktree {root}")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    dry_run = "--dry-run" in sys.argv
    if not dry_run and BUSY.read_text(encoding="utf-8").splitlines()[-1].strip() != "busy: ab-r59":
        raise RuntimeError("VM_BUSY.txt must end with 'busy: ab-r59' before launching")
    schedule = write_schedule()
    for arm, (root, expected_sha) in ARMS.items():
        verify_local_arm(arm, root, expected_sha)
        other = ARMS["B-addc845"][0] if arm == "A-ef91b75" else ARMS["A-ef91b75"][0]
        if hashlib.sha256((root / "demo/winapps/devset.json").read_bytes()).digest() != hashlib.sha256((other / "demo/winapps/devset.json").read_bytes()).digest():
            raise RuntimeError("A/B devset.json differs")
    if dry_run:
        print(json.dumps({"tasks": json.loads((OUT / "schedule.json").read_text())["tasks"], "attempts": len(schedule) * 2}, indent=2))
        return 0

    common_marker = OUT / "common-bench-deployed.json"
    if not common_marker.exists():
        root = ARMS["B-addc845"][0]
        py = root / ".venv/bin/python"
        result = run([str(py), "-c", COMMON_DEPLOY, str(VM_KEY)], cwd=root, env={**os.environ, "PYTHONPATH": str(root)}, capture=True)
        if result.returncode:
            print("common benchmark asset deployment failed", file=sys.stderr)
            return 3
        common_marker.write_text(json.dumps({"from_commit": git_head(root), "sync_tiny_source": False}) + "\n", encoding="utf-8")

    clean_quota_records()
    deployments = OUT / "deployment.jsonl"
    for task, arm in schedule:
        if complete(arm, task):
            print(f"SKIP {arm}/{task} already recorded", flush=True)
            continue
        root, expected_sha = ARMS[arm]
        py = root / ".venv/bin/python"
        env = {**os.environ, "PYTHONPATH": str(root)}
        deployed = run([str(py), "-c", DEPLOY_SOURCE, str(VM_KEY)], cwd=root, env=env, capture=True)
        if deployed.returncode:
            print(f"deployment verification failed for {arm}: {deployed.stderr[-1000:]}", file=sys.stderr, flush=True)
            return 3
        try:
            proof = json.loads(deployed.stdout.strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError):
            print(f"could not parse {arm} deploy proof: {deployed.stdout[-500:]}", file=sys.stderr, flush=True)
            return 3
        if proof.get("git_sha") != expected_sha or proof.get("local_hashes") != proof.get("remote_hashes"):
            print(f"deployment proof mismatch for {arm}: {proof}", file=sys.stderr, flush=True)
            return 3
        with deployments.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"task": task, "arm": arm, **proof}) + "\n")
        out = OUT / arm
        cmd = [str(py), "-m", "demo.winapps.bench", "--out", str(out), *AGENT_ARGS,
               "--tasks-file", str(root / "demo/winapps/devset.json"), "--tasks", task,
               "--repeats", "2", "--no-deploy", "--vm-key", str(VM_KEY)]
        print(f"RUN {arm}/{task} x2 source={proof['git_sha']}", flush=True)
        result = run(cmd, cwd=root, env=env)
        if result.returncode == 2:
            clean_quota_records()
            print("agent quota reached; restart wrapper will resume after its cooldown", flush=True)
            return 2
        if result.returncode == 3:
            return 3
        if result.returncode not in (0, 1):
            print(f"benchmark returned unexpected code {result.returncode} for {arm}/{task}", file=sys.stderr)
            return result.returncode
    print("A/B schedule complete", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
