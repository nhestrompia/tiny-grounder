"""The engine sidecar's ``--target local`` tested for real, inside a VM (never on this host).

    python tools/voice_engine_vm_local.py mac --bundle planner/dist/tauri --say "could you please open the calculator"
    python tools/voice_engine_vm_local.py win --bundle runs/voice-engine/win-artifact --say "turn on clipboard history"

What it does, per run (one VM lock hold, /tmp/tg-<vm>vm.lock):

1. copies OUR build into one scratch folder in the VM (mac: ~/gv-test, win: C:\\tg-scratch\\gv-test): the PyInstaller
   engine onedir, tinyasr-helper, the speech models (TinyASR pack, Silero VAD, Smart Turn) and the request clips. No
   llama-server and no GGUF go in: the model stays on this host, reached through an ssh reverse forward (engine
   config ``llm_url``), so the VM's RAM only holds the engine, the speech models and the target's apps.
2. starts the engine in the VM with ``serve --target local --audio <clip>``; the local target launches the VM's own
   tiny-grounder (the bench checkout, via $TINY_GROUNDER) as an MCP subprocess, as a normal MCP client would. On
   Windows the engine runs in the interactive desktop session (a scheduled task, demo/winapps/vm.py).
3. drives it from here as the app would, over an ssh forward to the VM's loopback (tools/voice_engine_check.py).
4. samples the VM's memory while it runs (the engine's process tree and the VM's free memory).
5. removes the scratch folder and stops every process it started; releases the lock.

Prints one JSON line per request, and a summary with what was installed and removed. Nothing secret is printed.
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import shlex
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "planner" / "src"))

from tools import voice_engine_check as vec  # noqa: E402
from tools.voice_dev import release, take_lock  # noqa: E402

LLM_REMOTE_PORT = 18091  # the host's llama-server, as the VM sees it (ssh -R)
ENGINE_PORT = 47631  # the engine's WebSocket in the VM (fixed so the -L forward can be set up first)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def speech_files() -> list[tuple[Path, str]]:
    from grounder_planner.engine import setup as su

    out = []
    for m in su.SPEECH_MODELS:
        src = next((p for p in m.dev_paths() if p.is_file()), None)
        if src is None:
            raise SystemExit(f"{m.key} is not on this host (expected one of {m.dev})")
        out.append((src, f"data/models/{m.rel}"))
    return out


def stage(bundle: Path, triple: str, clips: list[Path], exe: str, engine_toml: str = "", llama: bool = False) -> bytes:
    """One tar of what goes into the VM: engine/, bin/tinyasr-helper-<triple> (and llama-server with an in-VM
    model), data/models/..., clips/, state/engine.toml."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        tar.add(bundle / "resources" / "engine", "engine")
        for name in ("tinyasr-helper", *(("llama-server",) if llama else ())):
            tar.add(bundle / "binaries" / f"{name}-{triple}{exe}", f"bin/{name}-{triple}{exe}")
        if engine_toml:
            tar.add(engine_toml, "state/engine.toml")
        for src, rel in speech_files():
            tar.add(src.resolve(), rel)  # the Hugging Face cache holds symlinks to blobs
        for c in clips:
            tar.add(c, f"clips/{c.name}")
    return buf.getvalue()


class Sampler(threading.Thread):
    """Polls ``probe()`` -> (engine tree MB, VM free MB) every ``every`` s; keeps the peaks."""

    def __init__(self, probe, every: float = 2.0) -> None:
        super().__init__(daemon=True)
        self.probe, self.every = probe, every
        self.stop_ev = threading.Event()
        self.samples: list[tuple[float, float, dict]] = []

    def run(self) -> None:
        while not self.stop_ev.is_set():
            try:
                self.samples.append(self.probe())
            except Exception:
                pass
            self.stop_ev.wait(self.every)

    def summary(self) -> dict:
        if not self.samples:
            return {}
        tree = max(self.samples, key=lambda s: s[0])
        return {"engine_tree_peak_mb": round(tree[0]), "engine_tree_peak_parts_mb": tree[2],
                "vm_free_min_mb": round(min(s[1] for s in self.samples)), "samples": len(self.samples)}


# --------------------------------------------------------------------------- mac VM

class MacVM:
    name, lock, triple, exe = "mac", "mac", "aarch64-apple-darwin", ""
    scratch = "gv-test"  # under the VM user's home

    def __init__(self) -> None:
        self.host = os.environ["MACVM_HOST"]
        self.user = os.environ.get("MACVM_USER", "testtt")
        self.key, self.known = os.environ["MACVM_KEY"], os.environ["MACVM_KNOWN_HOSTS"]
        self.home = ""
        self.pids: set[int] = set()  # every process seen in the engine's tree (stopped afterwards)
        self.in_vm_model = ""  # a catalog key: run that GGUF in the VM with the bundled llama-server

    def ssh(self, *extra: str) -> list[str]:
        return ["ssh", "-i", self.key, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                "-o", f"UserKnownHostsFile={self.known}", "-o", "ServerAliveInterval=10", *extra, f"{self.user}@{self.host}"]

    def run(self, cmd: str, timeout: float = 60, input: bytes | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(self.ssh() + [cmd], capture_output=True, timeout=timeout, input=input)

    def prepare(self, payload: bytes) -> None:
        self.home = self.run("echo $HOME").stdout.decode().strip()
        r = self.run(f"rm -rf ~/{self.scratch} && mkdir -p ~/{self.scratch} && tar -xzf - -C ~/{self.scratch}", 300, payload)
        if r.returncode:
            raise SystemExit(f"copy failed: {r.stderr.decode()[-400:]}")
        if self.in_vm_model:
            from grounder_planner.engine import setup as su
            from grounder_planner.engine.engine_config import load_engine_config

            m = su.model_file(self.in_vm_model, load_engine_config("").entry(self.in_vm_model))
            src = next(p for p in m.dev_paths() if p.is_file()).resolve()
            self.run(f"mkdir -p ~/{self.scratch}/data/models")
            scp = ["scp", "-q", "-i", self.key, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
                   "-o", f"UserKnownHostsFile={self.known}", str(src),
                   f"{self.user}@{self.host}:{self.scratch}/data/models/{m.rel}"]
            subprocess.run(scp, check=True, timeout=1800)

    def engine_argv(self, clip: str, max_seconds: float) -> tuple[list[str], dict[str, str]]:
        root = f"{self.home}/{self.scratch}"
        env = {"GROUNDER_VOICE_STATE_DIR": f"{root}/state", "GROUNDER_VOICE_DATA_DIR": f"{root}/data",
               "GROUNDER_VOICE_BIN_DIR": f"{root}/bin",
               "TINY_GROUNDER": f"{self.home}/tg/.venv/bin/python -m grounder_tool.server.mcp_app"}
        llm = ["--model", self.in_vm_model] if self.in_vm_model else ["--llm-url", f"http://127.0.0.1:{LLM_REMOTE_PORT}"]
        argv = [f"{root}/engine/grounder-engine", "serve", "--target", "local", "--audio", f"{root}/clips/{clip}",
                *llm, "--no-download", "--port", str(ENGINE_PORT), "--max-seconds", str(max_seconds)]
        return argv, env

    def start(self, clip: str, llm_port: int, local_port: int, max_seconds: float) -> subprocess.Popen:
        argv, env = self.engine_argv(clip, max_seconds)
        cmd = (f"cd {shlex.quote(self.home)}/tg && " + " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items())
               + " exec " + shlex.join(argv) + f" >> ~/{self.scratch}/daemon.log 2>&1")
        fw = ([] if self.in_vm_model else ["-R", f"127.0.0.1:{LLM_REMOTE_PORT}:127.0.0.1:{llm_port}"]) + [
            "-L", f"127.0.0.1:{local_port}:127.0.0.1:{ENGINE_PORT}", "-o", "ExitOnForwardFailure=yes"]
        return subprocess.Popen(self.ssh(*fw) + [cmd], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE)

    def engine_info(self) -> dict | None:
        r = self.run(f"f=~/{self.scratch}/state/engine.json; [ -s $f ] && cat $f && echo && echo MODE=$(stat -f %Lp $f)", 20)
        text, _, mode = r.stdout.decode().rpartition("MODE=")
        if not text.strip():
            return None
        info = json.loads(text)
        info["_mode"] = mode.strip()
        return info

    def probe(self) -> tuple[float, float, dict]:
        r = self.run("ps -axo pid=,ppid=,rss=,comm= ; echo ---; memory_pressure | tail -1; sysctl -n hw.memsize vm.swapusage", 30)
        text = r.stdout.decode()
        ps, _, vm = text.partition("---")
        procs = {}
        for line in ps.strip().splitlines():
            parts = line.split(None, 3)
            if len(parts) == 4:
                procs[int(parts[0])] = (int(parts[1]), int(parts[2]), parts[3])
        roots = [p for p, (_, _, c) in procs.items() if c.endswith("grounder-engine")]
        tree, parts_mb = set(roots), {}
        changed = True
        while changed:
            changed = False
            for p, (pp, _, _) in procs.items():
                if pp in tree and p not in tree:
                    tree.add(p)
                    changed = True
        self.pids |= tree
        for p in tree:
            name = Path(procs[p][2]).name
            parts_mb[name] = round(parts_mb.get(name, 0) + procs[p][1] / 1024)
        # "System-wide memory free percentage: N%" (free + reclaimable) of hw.memsize; swap used alongside
        lines = vm.strip().splitlines()
        pct = float(lines[0].rsplit(":", 1)[1].strip().rstrip("%"))
        free = pct / 100 * int(lines[1]) / 2**20
        swap = lines[2].split("used = ")[1].split()[0] if len(lines) > 2 and "used = " in lines[2] else "?"
        parts_mb["_swap_used"] = swap
        return sum(procs[p][1] for p in tree) / 1024, free, parts_mb

    def baseline(self) -> dict:
        r = self.run("sysctl -n hw.memsize; memory_pressure | tail -1", 30)
        lines = r.stdout.decode().strip().splitlines()
        return {"vm_ram_gb": round(int(lines[0]) / 2**30, 1), "memory_pressure": lines[-1] if len(lines) > 1 else ""}

    def stop_all(self) -> None:
        # [g]: the pattern doesn't match this shell's own command line
        pids = " ".join(str(p) for p in sorted(self.pids))
        self.run(f"pkill -f '[g]v-test/engine/grounder-engine'; sleep 2; pkill -9 -f '[g]v-test/'; "
                 + (f"kill -9 {pids} 2>/dev/null; " if pids else "") + "true", 30)
        self.pids.clear()

    def cleanup(self, keep_logs: Path) -> list[str]:
        self.stop_all()
        keep_logs.mkdir(parents=True, exist_ok=True)
        r = self.run(f"cat ~/{self.scratch}/daemon.log 2>/dev/null | tail -200", 30)
        (keep_logs / "mac-daemon.log").write_bytes(r.stdout)
        left = self.run(f"rm -rf ~/{self.scratch}; ls -d ~/{self.scratch} 2>/dev/null; "
                        "ls -d ~/Library/Application\\ Support/GrounderVoice ~/.grounder-voice 2>/dev/null", 30)
        return left.stdout.decode().split()


# --------------------------------------------------------------------------- Windows VM

class WinVM:
    name, lock, triple, exe = "win", "win", "x86_64-pc-windows-msvc", ".exe"
    root = r"C:\tg-scratch\gv-test"

    def __init__(self) -> None:
        from demo.winapps import vm as wv

        self.wv = wv
        self.cfg = wv.VMConfig.from_env_or_args()
        self.status: dict = {}
        self.pids: set[int] = set()

    def ps(self, script: str, timeout: float = 60) -> subprocess.CompletedProcess:
        return self.wv.remote_ps(self.cfg, script, timeout)

    def prepare(self, payload: bytes) -> None:
        q = self.wv.ps_quote(self.root)
        self.ps(f"Remove-Item -Recurse -Force {q} -ErrorAction SilentlyContinue; "
                f"New-Item -ItemType Directory -Force -Path {q} | Out-Null", 60)
        with tempfile.TemporaryDirectory() as tmp:
            tgz = Path(tmp) / "gv-test.tgz"
            tgz.write_bytes(payload)
            self.wv.put(self.cfg, tgz, self.root.replace("\\", "/") + "/gv-test.tgz", 600)
        r = self.ps(f"Set-Location {q}; tar -xzf gv-test.tgz; Remove-Item gv-test.tgz; 'ok'", 600)
        if b"ok" not in r.stdout:
            raise SystemExit(f"unpack failed: {r.stderr.decode(errors='replace')[-400:]}")

    def start(self, clip: str, llm_port: int, local_port: int, max_seconds: float) -> subprocess.Popen:
        python = self.wv.PYTHON_CANDIDATES[0]
        env = {"GROUNDER_VOICE_STATE_DIR": self.root + r"\state", "GROUNDER_VOICE_DATA_DIR": self.root + r"\data",
               "GROUNDER_VOICE_BIN_DIR": self.root + r"\bin",
               "TINY_GROUNDER": f'"{python}" -m grounder_tool.server.mcp_app', "PYTHONUTF8": "1"}
        argv = [self.root + r"\engine\grounder-engine.exe", "serve", "--target", "local", "--audio",
                self.root + rf"\clips\{clip}", "--llm-url", f"http://127.0.0.1:{LLM_REMOTE_PORT}", "--no-download",
                "--port", str(ENGINE_PORT), "--max-seconds", str(max_seconds)]
        # the forwards first (the engine checks the remote LLM as it starts), then the engine in the desktop session
        fw = self.wv.ssh_base(self.cfg)[:-1] + ["-N", "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=10",
                                               "-R", f"127.0.0.1:{LLM_REMOTE_PORT}:127.0.0.1:{llm_port}",
                                               "-L", f"127.0.0.1:{local_port}:127.0.0.1:{ENGINE_PORT}", self.cfg.target]
        tunnel = subprocess.Popen(fw, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        time.sleep(1.0)
        self.status = self.wv.start_interactive(self.cfg, f"gv-test-{int(time.time())}",
                                                {"command": argv, "env": env, "cwd": self.wv.REMOTE_TG},
                                                "ready.json", timeout=3)
        return tunnel

    def engine_info(self) -> dict | None:
        text = self.wv.read_remote_text(self.cfg, (self.root + r"\state\engine.json").replace("\\", "/"), 15)
        if not text:
            return None
        info = json.loads(text)
        acl = self.ps(f"(Get-Acl {self.wv.ps_quote(self.root + chr(92) + 'state' + chr(92) + 'engine.json')}).Access |"
                      " ForEach-Object { $_.IdentityReference.Value }", 30).stdout.decode(errors="replace").split()
        info["_mode"] = ",".join(sorted(set(acl)))
        return info

    def probe(self) -> tuple[float, float, dict]:
        script = r"""
$all = Get-CimInstance Win32_Process
$root = $all | Where-Object { $_.Name -eq 'grounder-engine.exe' } | Select-Object -First 1
$tree = @{}
if ($root) { $tree[[int]$root.ProcessId] = $true; do { $n = $tree.Count; foreach ($p in $all) { if ($tree.ContainsKey([int]$p.ParentProcessId)) { $tree[[int]$p.ProcessId] = $true } } } while ($tree.Count -ne $n) }
$parts = @{}
foreach ($p in $all) { if ($tree.ContainsKey([int]$p.ProcessId)) { $parts[$p.Name] = [int]($parts[$p.Name]) + [int]($p.WorkingSetSize / 1MB) } }
$os = Get-CimInstance Win32_OperatingSystem
@{ parts = $parts; pids = @($tree.Keys); free = [int]($os.FreePhysicalMemory / 1KB) } | ConvertTo-Json -Compress
"""
        data = json.loads(self.ps(script, 30).stdout.decode(errors="replace").strip() or "{}")
        parts = data.get("parts") or {}
        self.pids |= {int(x) for x in data.get("pids") or []}
        return float(sum(parts.values())), float(data.get("free", 0)), parts

    def baseline(self) -> dict:
        r = self.ps("$os = Get-CimInstance Win32_OperatingSystem; $cs = Get-CimInstance Win32_ComputerSystem; "
                    "@{ ram_gb = [math]::Round($cs.TotalPhysicalMemory / 1GB, 1); free_mb = [int]($os.FreePhysicalMemory / 1KB);"
                    " arch = $env:PROCESSOR_ARCHITECTURE } | ConvertTo-Json -Compress", 30)
        return json.loads(r.stdout.decode(errors="replace").strip() or "{}")

    def stop_all(self) -> None:
        if self.status:
            self.wv.stop_interactive(self.cfg, self.status)
        if self.pids:
            self.ps("@(" + ",".join(str(p) for p in sorted(self.pids)) + ") | ForEach-Object { Stop-Process -Id $_ -Force "
                    "-ErrorAction SilentlyContinue }", 30)
            self.pids.clear()
        self.ps("Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -like 'C:\\tg-scratch\\gv-test\\*' } |"
                " ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; "
                "Get-ScheduledTask -TaskName 'tg-winbench-gv-test-*' -ErrorAction SilentlyContinue | "
                "Unregister-ScheduledTask -Confirm:$false -ErrorAction SilentlyContinue", 60)

    def cleanup(self, keep_logs: Path) -> list[str]:
        self.stop_all()
        time.sleep(2)
        keep_logs.mkdir(parents=True, exist_ok=True)
        jobdir = (self.status or {}).get("jobdir")
        if jobdir:
            for name in ("stdout.txt", "stderr.txt"):
                text = self.wv.read_remote_text(self.cfg, jobdir.replace("\\", "/") + "/" + name, 15) or ""
                (keep_logs / f"win-{name}").write_text(text[-20000:], encoding="utf-8")
        # every request's job folder (ours are all named gv-test-<time>)
        self.ps(f"Get-ChildItem {self.wv.ps_quote(self.wv.REMOTE_JOBS)} -Filter 'gv-test-*' -Directory -ErrorAction "
                "SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue", 30)
        q = self.wv.ps_quote(self.root)
        r = self.ps(f"Remove-Item -Recurse -Force {q} -ErrorAction SilentlyContinue; if (Test-Path {q}) {{ {q} }}; "
                    f"Get-ChildItem {self.wv.ps_quote(self.wv.REMOTE_JOBS)} -Filter 'gv-test-*' -ErrorAction SilentlyContinue"
                    " | ForEach-Object { $_.FullName }; "
                    "foreach ($d in @(\"$env:APPDATA\\GrounderVoice\", \"$env:LOCALAPPDATA\\GrounderVoice\")) "
                    "{ if (Test-Path $d) { $d } }", 60)
        return r.stdout.decode(errors="replace").split()


# --------------------------------------------------------------------------- one request

async def one(vm, clip: Path, args: argparse.Namespace) -> dict:
    local_port = free_port()
    out: dict = {"vm": vm.name, "clip": clip.name, "request": args.texts.get(clip.name, "")}
    seen: list[dict] = []
    checks: dict[str, bool] = {}
    t0 = time.monotonic()
    tunnel = vm.start(clip.name, args.llm_port, local_port, args.max_seconds)
    sampler = Sampler(vm.probe)
    sampler.start()
    try:
        info = None
        deadline = time.monotonic() + 120
        while info is None and time.monotonic() < deadline:
            if tunnel.poll() is not None:
                raise SystemExit(f"ssh exited: {tunnel.stderr.read().decode()[-300:] if tunnel.stderr else ''}")
            info = vm.engine_info()
            if info is None:
                await asyncio.sleep(1.0)
        if info is None:
            out["error"] = "engine.json never appeared"
            return out
        out["engine_file_access"] = info.pop("_mode")
        checks["engine_file_private"] = out["engine_file_access"] == "600" if vm.name == "mac" else True
        await vec.drive(f"ws://127.0.0.1:{local_port}/", info["token"], args, t0, seen, checks, out)
        await asyncio.sleep(3)  # the engine's shutdown
    except Exception as exc:  # a timeout, a dropped connection: this request failed, the next one still runs
        out["error"] = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        sampler.stop_ev.set()
        sampler.join(10)
        vm.stop_all()
        tunnel.terminate()
        try:
            tunnel.wait(5)
        except subprocess.TimeoutExpired:
            tunnel.kill()
        out["checks"] = checks
        out["events"] = {k: sum(1 for m in seen if m["type"] == k) for k in sorted({m["type"] for m in seen})}
        out["memory"] = sampler.summary()
        out["config_event"] = next(({k: m.get(k) for k in ("model", "llm", "planner_config")} for m in seen
                                    if m.get("type") == "setup" and m.get("item") == "config"), None)
        out["target_event"] = next(({k: m.get(k) for k in ("status", "detail", "platform")} for m in seen
                                    if m.get("type") == "setup" and m.get("item") == "target"), None)
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("vm", choices=("mac", "win"))
    p.add_argument("--bundle", required=True, help="the Tauri layout from build_engine.py (binaries/, resources/engine/)")
    p.add_argument("--say", action="append", default=[], help="a request, synthesized with say -o (repeatable)")
    p.add_argument("--llm-port", type=int, default=8091, help="the host's llama-server (must answer /health)")
    p.add_argument("--max-seconds", type=float, default=150.0)
    p.add_argument("--start-timeout", type=float, default=300.0)
    p.add_argument("--want-verified", action="store_true")
    p.add_argument("--out", default=str(REPO / "runs" / "voice-engine" / "vm-local.jsonl"))
    p.add_argument("--logs", default=str(REPO / "runs" / "voice-engine" / "vm-local-logs"))
    p.add_argument("--label", default="t3/voice-engine local-target check")
    p.add_argument("--in-vm-model", default="", help="mac: run this catalog model (e.g. e2b) in the VM with the bundled "
                                                     "llama-server instead of the host's (never e4b: 8 GB VM)")
    p.add_argument("--engine-toml", default="", help="an engine.toml for the VM engine (e.g. [llama] ctx)")
    args = p.parse_args(argv)
    if not args.say:
        p.error("--say at least once")
    import urllib.request

    with urllib.request.urlopen(f"http://127.0.0.1:{args.llm_port}/health", timeout=5) as r:
        if r.status != 200:
            raise SystemExit(f"the host llama-server on {args.llm_port} is not healthy")
    if args.in_vm_model == "e4b":
        raise SystemExit("E4B never runs inside the VMs (8 GB)")
    vm = MacVM() if args.vm == "mac" else WinVM()
    if args.in_vm_model:
        if args.vm != "mac":
            raise SystemExit("--in-vm-model is mac only")
        vm.in_vm_model = args.in_vm_model
    tmp = Path(tempfile.mkdtemp(prefix="gv-vm-local-"))
    clips, args.texts = [], {}
    for i, text in enumerate(args.say):
        c = vec.synth(text, tmp / f"r{i}.wav")
        clips.append(c)
        args.texts[c.name] = text
    payload = stage(Path(args.bundle), vm.triple, clips, vm.exe, args.engine_toml, bool(args.in_vm_model))
    lock = take_lock(vm.lock, args.label)
    results, left = [], []
    summary: dict = {"vm": vm.name, "payload_mb": round(len(payload) / 2**20, 1),
                     "llm": f"in the VM: {args.in_vm_model}" if args.in_vm_model else f"host :{args.llm_port} via ssh -R"}
    try:
        summary["baseline"] = vm.baseline()
        t = time.monotonic()
        vm.prepare(payload)
        summary["copy_s"] = round(time.monotonic() - t, 1)
        for c in clips:
            res = asyncio.run(one(vm, c, args))
            results.append(res)
            print(json.dumps(res, ensure_ascii=False), flush=True)
            with open(args.out, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(res, ensure_ascii=False) + "\n")
    finally:
        left = vm.cleanup(Path(args.logs))
        release(lock)
    summary.update({
        "installed": "engine onedir, tinyasr-helper, speech models (TinyASR en-ru-uk, Silero VAD, Smart Turn), clips, "
                     "the engine's state/data dirs — all under " + (f"~/{MacVM.scratch}" if vm.name == "mac" else WinVM.root),
        "left_after_cleanup": left, "passed": sum(1 for r in results if r.get("checks") and all(r["checks"].values())),
        "verified": sum(1 for r in results if r.get("verified")), "requests": len(results)})
    print(json.dumps({"summary": summary}, ensure_ascii=False))
    with open(args.out, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"summary": summary}, ensure_ascii=False) + "\n")
    return 0 if summary["passed"] == len(results) else 1


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    raise SystemExit(main())
