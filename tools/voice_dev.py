"""Run the voice-v0 desktop dev split (tools/voice_dev_tasks.json) on the VMs, one task per VM lock hold.

    python -m tools.voice_dev run OUT [--platform mac|win] [--config CFG] [--tasks FILE[,FILE2]] [--keep-browser] [--only ID ...]
    python -m tools.voice_dev report OUT [OUT2]

Per task: take /tmp/tg-<vm>vm.lock (owner "<label> <date>"), set up its scratch folder (and any app state) in the VM,
run the voice planner with ``tools.vm_mcp --no-lock`` as its server, check the outcome with the task's own command,
clean up, release the lock. VM settings come from the environment (MACVM_*, WINVM_*); nothing secret is printed.
Only the VMs are touched. A task's result is ``compiled`` when the step compiler handled it end to end (no hand-over to
the E2B planner).

Spoken requests (``VOICE_DEV_CLIPS=DIR`` with ``DIR/<id>.wav``, tools/voice_dev_clips.py): after setup, the clip goes
through the recognizer (``VOICE_DEV_ASR=tinyasr|parakeet``) and the agent's repair path (assistant/heard.py) with the
on-screen names (the task's scratch-folder names and the VM's windowed apps), and the agent runs on what was heard.
``VOICE_DEV_ARMS=parakeet,tinyasr``: both recognizers per task, back to back (the order alternates by task), into
OUT/<arm>/. The row keeps ``heard``, ``spoken`` (the request acted on), ``asr_ms`` and ``misheard``.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shlex
import signal
import statistics
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TASKS = REPO / "tools" / "voice_dev_tasks.json"
LOCKS = {"mac": Path("/tmp/tg-macvm.lock"), "win": Path("/tmp/tg-winvm.lock")}
HEALTH = "http://127.0.0.1:8091/health"
DEAD_SERVER = ("llama-server request failed", "ConnectError", "Connection refused")


def healthy() -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(HEALTH, timeout=3) as r:
            return b"ok" in r.read()
    except Exception:
        return False


def wait_healthy(limit: float = 300.0) -> bool:
    """The local model server answers /health (the run-local keeper restarts it under the llama lock if it died)."""
    end = time.time() + limit
    while time.time() < end:
        if healthy():
            return True
        time.sleep(5)
    return False


def wait_load() -> float:
    """VOICE_DEV_LOAD_GATE=N: before a task, wait until the host's 1-minute load is under N (timings are compared across
    runs; another job's build can make every act several times slower). The load the task started at."""
    gate = float(os.environ.get("VOICE_DEV_LOAD_GATE") or 0)
    while True:
        load = os.getloadavg()[0]
        if not gate or load < gate:
            return round(load, 2)
        time.sleep(15)


def take_lock(kind: str, label: str, wait: float = 1800.0) -> Path:
    lock, end = LOCKS[kind], time.time() + wait
    while True:
        try:
            lock.mkdir()
            break
        except FileExistsError:
            from tools.vm_mcp import reclaim_if_dead

            if reclaim_if_dead(lock):
                continue
            if time.time() > end:
                raise SystemExit(f"{lock} still held after {wait:.0f}s")
            time.sleep(5)
    from tools.vm_mcp import owner_line

    (lock / "owner").write_text(owner_line(label), encoding="utf-8")
    return lock


def release(lock: Path) -> None:
    (lock / "owner").unlink(missing_ok=True)
    try:
        lock.rmdir()
    except OSError:
        pass


# ------------------------------------------------------------------ macOS

def mac_dir(t: dict) -> str:
    return f'"$HOME/VoiceDev/{t["id"]}"'


def mac_sh(vm, script: str, timeout: float = 60.0) -> subprocess.CompletedProcess:
    from demo.macapps.vm import run_vm
    return run_vm(vm, ["bash", "-c", script], timeout=timeout)


def mac_setup(vm, t: dict) -> None:
    lines = [f"D={mac_dir(t)}", 'rm -rf "$D"', 'mkdir -p "$D"']
    lines += [f'mkdir -p "$D/{d}"' for d in t.get("dirs", [])]
    for name, text in t.get("files", {}).items():
        b64 = base64.b64encode(text.encode()).decode()
        lines += [f'mkdir -p "$(dirname "$D/{name}")"', f'echo {b64} | base64 -D > "$D/{name}"']
    if t.get("pre"):
        lines.append(t["pre"])
    if t.get("finder"):
        # the same window state the Mac bench gives Finder tasks: frontmost, list view, fixed on-screen bounds
        lines += ["osascript -e 'tell application \"Finder\" to close every window' >/dev/null 2>&1", 'open "$D"', "sleep 1.5",
                  "osascript -e 'tell application \"Finder\" to activate' "
                  "-e 'tell application \"Finder\" to set current view of front Finder window to list view' "
                  "-e 'tell application \"Finder\" to set bounds of front window to {40, 40, 1240, 860}' >/dev/null 2>&1",
                  "sleep 0.5"]
    mac_sh(vm, "\n".join(lines))


def mac_check(vm, t: dict) -> bool:
    if t.get("app_text_check"):
        app, pattern = t["app_text_check"]
        seen = mac_app_text(app)
        t["_seen"] = seen[:200]
        return bool(re.search(pattern, seen, re.I))
    if t.get("title_check"):
        seen = mac_front_title(t["title_app"])
        t["_seen"] = seen
        return bool(re.search(t["title_check"], seen, re.I))
    return mac_sh(vm, f"D={mac_dir(t)}\n{t['check']}").returncode == 0


def mac_front_title(app: str) -> str:
    """"<front window title> | <address field value>" of ``app`` as tiny-grounder reads it (read-only: open brings the running app forward).
    For apps whose Apple events an ssh shell may not send (Safari: -1743), this is the only outside view."""
    import asyncio
    sys.path.insert(0, str(REPO / "planner" / "src"))
    from grounder_planner.client import GrounderClient

    async def look() -> str:
        cmd = [sys.executable, "-m", "tools.vm_mcp", "mac", "--no-lock", "--label", "t3/voice-v0 dev check"]
        async with GrounderClient(cmd, cwd=str(REPO)) as c:
            r = await c.call("open", {"destination": {"app": app}})
            await asyncio.sleep(1.5)
            r = await c.call("snapshot", {}) if r.ok else r
            if not isinstance(r.data, dict):
                return ""
            from grounder_planner.assistant.session import address_value
            surf = r.data.get("surface") or {}
            # a browser's window title can lag its page; its address field is current
            addr = address_value(r)
            if not addr:
                # Safari's address field shows its URL only while focused: focus it, read the value back, then Escape
                f = await c.call("find", {"text": "Smart Search Field", "k": 3})
                ref = next((m.get("ref") for m in (f.data or {}).get("matches", []) if m.get("ref")), None) \
                    if f.ok and isinstance(f.data, dict) else None
                if ref:
                    x = await c.call("act", {"actions": [{"op": "focus", "ref": ref}]})
                    m = re.search(r'"value":\s*"((?:https?://|[a-z0-9-]+\.)[^"]*)"', json.dumps(x.data))
                    addr = m.group(1) if m else ""
                    await c.call("act", {"actions": [{"op": "key", "chord": "ESCAPE"}]})
            return f"{surf.get('title') or r.data.get('title') or ''} | {addr}"
    try:
        return asyncio.run(look())
    except Exception as e:  # a failed look is a failed check
        return f"<no title: {e}>"


def mac_app_text(app: str) -> str:
    """The front window title and every label of ``app`` as tiny-grounder reads them (read-only: the running app is
    brought forward and walked, nothing is clicked)."""
    import asyncio
    sys.path.insert(0, str(REPO / "planner" / "src"))
    from grounder_planner.client import GrounderClient
    from grounder_planner.procedures.macros import elem_label, elements_of

    async def look() -> str:
        cmd = [sys.executable, "-m", "tools.vm_mcp", "mac", "--no-lock", "--label", "t3/voice-v0 dev check"]
        async with GrounderClient(cmd, cwd=str(REPO)) as c:
            r = await c.call("open", {"destination": {"app": app}})
            await asyncio.sleep(1.0)
            r = await c.call("snapshot", {"budget": 4000}) if r.ok else r
            surf = (r.data or {}).get("surface") or {} if isinstance(r.data, dict) else {}
            return " | ".join([str(surf.get("title") or ""), *(elem_label(e) for e in elements_of(r))])
    try:
        return asyncio.run(look())
    except Exception as e:  # a failed look is a failed check
        return f"<no text: {e}>"


def mac_cleanup(vm, t: dict) -> None:
    mac_sh(vm, f"D={mac_dir(t)}\nrm -rf \"$D\"\n{t.get('cleanup', '')}\ntrue")


# ------------------------------------------------------------------ Windows

def win_prelude(t: dict) -> str:
    return (f"$D = Join-Path $env:USERPROFILE 'VoiceDev\\{t['id']}'; $Desk = [Environment]::GetFolderPath('Desktop'); "
            "$Docs = [Environment]::GetFolderPath('MyDocuments'); ")


def win_ps(vm, script: str, timeout: float = 60.0) -> str:
    from demo.winapps.vm import remote_ps
    return remote_ps(vm, script, timeout).stdout.decode(errors="replace")


def win_gui(vm, t: dict, script: str, timeout: float = 60.0) -> str:
    from demo.winapps.vm import run_interactive
    spec = {"command": ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", win_prelude(t) + script]}
    return str(run_interactive(vm, f"voicedev-{t['id']}", spec, timeout).get("stdout") or "")


KEEP_BROWSER = False  # --keep-browser: web requests after the first keep Edge as the last one left it (a sequence)
KEPT: list[str] = []


def win_setup(vm, t: dict) -> None:
    s = [win_prelude(t), "Remove-Item -Recurse -Force $D -ErrorAction SilentlyContinue; New-Item -ItemType Directory -Force $D | Out-Null;"]
    s += [f"New-Item -ItemType Directory -Force (Join-Path $D '{d}') | Out-Null;" for d in t.get("dirs", [])]
    for name, text in t.get("files", {}).items():
        win_name = name.replace("/", "\\")
        s.append(f"$p = Join-Path $D '{win_name}'; New-Item -ItemType Directory -Force (Split-Path $p) | Out-Null; "
                 f"[IO.File]::WriteAllText($p, '{text.replace(chr(39), chr(39) * 2)}');")
    if t.get("pre"):
        s.append(t["pre"] + ";")
    win_ps(vm, " ".join(s))
    gui = []
    if t.get("family", "").startswith("web") and not t.get("pre_gui") and not (KEEP_BROWSER and KEPT):
        # one Edge window with one tab per web request (tabs left from earlier requests slow every UIA call)
        gui += ["Get-Process msedge -ErrorAction SilentlyContinue | ForEach-Object { [void]$_.CloseMainWindow() };",
                "for ($i = 0; $i -lt 16 -and (Get-Process msedge -ErrorAction SilentlyContinue); $i++) { Start-Sleep -Milliseconds 500 };",
                "Get-Process msedge -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue; Start-Sleep 1;",
                # a forced stop makes Edge offer "Restore pages" in a window of its own: the flag keeps it away
                "Start-Process msedge '--hide-crash-restore-bubble','https://example.com/'; Start-Sleep 5;"]
    if t.get("family", "").startswith("web"):
        KEPT.append(t["id"])  # --keep-browser: only the run's first web request starts from a clean Edge
    if t.get("explorer"):
        gui += ["@((New-Object -ComObject Shell.Application).Windows()) | ForEach-Object { try { $_.Quit() } catch {} };",
                "Start-Sleep 1; Start-Process explorer.exe $D; Start-Sleep 3;"]
    if t.get("pre_gui"):
        gui.append(t["pre_gui"] + ";")
    if gui:
        win_gui(vm, t, " ".join(gui))


def win_toggle_checked(uri: str, label: str) -> str:
    """A Windows Settings toggle's state as tiny-grounder reads it (read-only: the page is opened by its URI, the
    toggle is found, nothing is clicked). For settings whose state is in no registry value the shell can read."""
    import asyncio
    sys.path.insert(0, str(REPO / "planner" / "src"))
    from grounder_planner.client import GrounderClient

    async def look() -> str:
        cmd = [sys.executable, "-m", "tools.vm_mcp", "win", "--no-lock", "--label", "t3/voice-v0 dev check"]
        async with GrounderClient(cmd, cwd=str(REPO)) as c:
            await c.call("open", {"destination": {"document": uri}})
            await asyncio.sleep(2.0)
            r = await c.call("find", {"text": label, "k": 10})
            m = re.search(rf'(?:button|checkbox|toggle)\s+"{re.escape(label)}"\s+\{{[^}}\n]*"checked":\s*(true|false)', r.text or "", re.I)
            return m.group(1).lower() if m else "unknown"
    try:
        return asyncio.run(look())
    except Exception as e:  # a failed look is a failed check
        return f"<no state: {e}>"


def win_check(vm, t: dict) -> bool:
    if t.get("toggle_check"):
        uri, label, want = t["toggle_check"]
        t["_seen"] = win_toggle_checked(uri, label)
        return t["_seen"] == want
    if t.get("title_check") or t.get("answer_check"):
        # web dev requests: Edge's window title in the logged-in session (read-only); the answer is checked by the caller
        out = win_gui(vm, t, "Get-Process msedge -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowTitle } | "
                             "ForEach-Object { 'TITLE: ' + $_.MainWindowTitle }")
        seen = " | ".join(ln[7:].strip() for ln in out.splitlines() if ln.startswith("TITLE: "))
        t["_seen"] = seen
        return bool(re.search(t["title_check"], seen, re.I)) if t.get("title_check") else True
    script = f"if ({t['check']}) {{ 'VOICEDEV_PASS' }} else {{ 'VOICEDEV_FAIL' }}"
    out = win_gui(vm, t, script) if t.get("gui_check") else win_ps(vm, win_prelude(t) + script)
    return "VOICEDEV_PASS" in out


def win_cleanup(vm, t: dict) -> None:
    win_ps(vm, win_prelude(t) + f"Remove-Item -Recurse -Force $D -ErrorAction SilentlyContinue; {t.get('cleanup', '')}")
    if t.get("cleanup_gui"):  # per-user state (HKCU) is restored in the logged-in session, not the ssh one
        win_gui(vm, t, t["cleanup_gui"])


# ------------------------------------------------------------------ run

def run_task(t: dict, out: Path, config: str, label: str) -> dict:
    kind = t["platform"]
    res, trace = out / f"{t['id']}.result.json", out / f"{t['id']}.jsonl"
    if (out / f"{t['id']}.row.json").exists():
        return json.loads((out / f"{t['id']}.row.json").read_text())
    if kind == "mac":
        from demo.macapps.vm import VMConfig
        vm, setup, check, cleanup = VMConfig.from_env_or_args(), mac_setup, mac_check, mac_cleanup
    else:
        from demo.winapps.vm import VMConfig
        vm, setup, check, cleanup = VMConfig.from_env_or_args(), win_setup, win_check, win_cleanup
    if not wait_healthy():
        raise SystemExit("the local model server is down (no /health for 5 min): stopping the run")
    load = wait_load()
    lock = take_lock(kind, f"{label} {t['id']}")
    row: dict = {"id": t["id"], "platform": kind, "family": t["family"], "request": t["request"], "load1": load}
    goal = t["request"]
    try:
        setup(vm, t)
        if os.environ.get("VOICE_DEV_CLIPS"):
            heard = hear_clip(t, vm, kind)
            row.update(heard)
            goal = heard["spoken"] or "(nothing heard)"
        server = f"{shlex.quote(sys.executable)} -m tools.vm_mcp {kind} --no-lock --label {shlex.quote(label)}"
        # the agent's shell steps run in the same VM, under this request's lock (planner assistant/shell.py)
        shell_env = {**os.environ, "GROUNDER_VOICE_SHELL": shlex.join(
            ["sh", "-c", f"cd {shlex.quote(str(REPO))} && exec {shlex.quote(sys.executable)} -m tools.vm_shell {kind} \"$1\"", "vm_shell"])}
        if os.environ.get("VOICE_DEV_NO_SHELL"):
            shell_env.pop("GROUNDER_VOICE_SHELL")
        started = time.time()
        if row.get("ask"):
            # the heard check asks before acting (grounder-voice says the question and waits): nothing runs
            res.write_text(json.dumps({"answer": {"blocked": row["ask"]}, "voice": {"plan_path": "heard-ask", "steps": []}}))
            (out / f"{t['id']}.out").write_text(f"heard check asks: {row['ask']}\n")
        else:
            with open(out / f"{t['id']}.out", "w") as fh:
                # VOICE_DEV_PLANNER: another checkout's planner (the frozen v4 worktree) under this harness's setup and checks
                planner_bin = os.environ.get("VOICE_DEV_PLANNER") or str(REPO / "planner/.venv/bin/grounder-planner")
                subprocess.run(["perl", "-e", "alarm shift; exec @ARGV", "200", planner_bin, "run",
                                "--config", config, "--platform", "windows" if kind == "win" else "desktop", "--goal", f"Goal: {goal}",
                                "--server-command", server, "--trace", str(trace), "--result-json", str(res),
                                "--max-wall-seconds", "150"], cwd=REPO, stdout=fh, stderr=subprocess.STDOUT, env=shell_env)
        row["wall"] = round(time.time() - started, 1)
        row["passed"] = check(vm, t)
        if t.get("_seen"):
            row["seen"] = t["_seen"]
        if t.get("reset_request"):
            # a setting whose state no shell command can restore is put back by the agent itself (not measured)
            with open(out / f"{t['id']}.reset.out", "w") as fh:
                subprocess.run(["perl", "-e", "alarm shift; exec @ARGV", "200", str(REPO / "planner/.venv/bin/grounder-planner"), "run",
                                "--config", config, "--platform", "windows" if kind == "win" else "desktop",
                                "--goal", f"Goal: {t['reset_request']}", "--server-command", server,
                                "--trace", str(out / f"{t['id']}.reset.jsonl"), "--max-wall-seconds", "150"],
                               cwd=REPO, stdout=fh, stderr=subprocess.STDOUT, env=shell_env)
    finally:
        try:
            cleanup(vm, t)
        finally:
            release(lock)
    d = json.loads(res.read_text()) if res.exists() else {}
    voice = d.get("voice") if isinstance(d.get("voice"), dict) else {}
    paths = [s.get("path") for s in voice.get("steps", []) if isinstance(s, dict)]
    answer = d.get("answer")
    if isinstance(answer, str) and answer.strip():
        answer = {"answered": answer}  # the result's answer is the answered value itself
    row.update(claimed=isinstance(answer, dict) and bool(answer.get("completed") or answer.get("answered")),
               answer=answer, model_calls=voice.get("model_calls"), plan=voice.get("plan_path"), source=voice.get("plan_source"), replans=voice.get("replans"), paths=paths,
               compiled=bool(voice.get("plan_path")) and "planner" not in paths,
               steps=[f"{(s.get('step') or {}).get('type')}/{s.get('path')}/{'V' if s.get('verified') else 'x'}"
                      for s in voice.get("steps", []) if isinstance(s, dict)])
    if t.get("answer_check"):
        got = str((answer or {}).get("answered") or "") if isinstance(answer, dict) else ""
        row["passed"] = bool(row["passed"] and re.search(t["answer_check"], got, re.I))
    if t.get("expect_ask"):
        # the right outcome is a question (several matches, or none): the blocked text must ask it, with no claim
        got = str((answer or {}).get("blocked") or "") if isinstance(answer, dict) else ""
        row["passed"] = bool(row["passed"] and not row["claimed"] and re.search(t["expect_ask"], got, re.I))
    row["false_success"] = bool(row["claimed"] and not row["passed"])
    # a question instead of an action (the heard check's "Did you mean Yelp?", an out-of-range level): no claim
    row["asked"] = bool(isinstance(answer, dict) and str(answer.get("blocked") or "").rstrip().endswith("?") and not row["passed"])
    out_text = (out / f"{t['id']}.out").read_text(errors="replace") if (out / f"{t['id']}.out").exists() else ""
    # a task that hit a dead model server says nothing about the agent: INVALID, and the caller reruns it once
    row["invalid"] = any(x in out_text for x in DEAD_SERVER) or not healthy()
    (out / f"{t['id']}.row.json").write_text(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    return row


def screen_names(t: dict, vm, kind: str) -> list[str]:
    """What is on screen for a spoken dev task: its scratch folder's names, then the VM's windowed apps."""
    from grounder_planner.assistant.heard import MAC_APPS, WIN_APPS, parse_win_apps
    from grounder_planner.speech.context import dedupe, parse_lsappinfo

    names = [d.split("/")[-1] for d in t.get("dirs", [])] + [f.split("/")[-1] for f in t.get("files", {})]
    names += [f.split("/")[0] for f in t.get("files", {}) if "/" in f]
    try:
        if kind == "mac":
            out = mac_sh(vm, MAC_APPS, timeout=30).stdout
            names += parse_lsappinfo(out if isinstance(out, str) else (out or b"").decode(errors="replace"))
        else:
            names += parse_win_apps(win_gui(vm, t, WIN_APPS, timeout=30))  # the desktop session: window titles
    except Exception:
        pass
    return dedupe(names)[:64]


def hear_clip(t: dict, vm, kind: str) -> dict:
    """The task's clip through the recognizer and the agent's repair path, in the planner's environment."""
    from grounder_planner.assistant.cleanup import clean
    from grounder_planner.speech.scoring import edit_distance, normalize

    clip = Path(os.environ["VOICE_DEV_CLIPS"]) / f"{t['id']}.wav"
    asr = os.environ.get("VOICE_DEV_ASR", "tinyasr")
    names = screen_names(t, vm, kind)
    py = REPO / "planner/.venv/bin/python"
    p = subprocess.run([str(py), "-m", "grounder_planner.assistant.heard", "--asr", asr, "--names-json", json.dumps(names), str(clip)],
                       cwd=REPO, capture_output=True, text=True, timeout=180)
    rows = [json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]
    if not rows:
        return {"asr": asr, "heard": "", "spoken": "", "asr_ms": None, "asr_error": p.stderr[-300:], "misheard": True, "names": len(names)}
    r = rows[0]
    ref, hyp = normalize(clean(t["request"])), normalize(r["request"])
    errs = edit_distance(ref, hyp)
    return {"asr": asr, "heard": r["heard"], "spoken": r["request"], "asr_ms": r["asr_ms"], "asr_load_s": r.get("load_s"),
            "names": len(names), "word_errors": errs, "misheard": errs > 0, "ask": r.get("ask", ""),
            "offer": r.get("offer", ""), "fixes": r.get("fixes", []), "unsure": r.get("unsure", [])}


def report(dirs: list[Path]) -> None:
    for d in dirs:
        rows = [r for r in (json.loads(p.read_text()) for p in sorted(d.glob("*.row.json"))) if not r.get("invalid")]
        reruns = len((d / "invalid.log").read_text().split()) if (d / "invalid.log").exists() else 0
        print(f"## {d.name}  (tasks rerun after a dead model server: {reruns})")
        for plat in ("mac", "win"):
            rs = [r for r in rows if r["platform"] == plat]
            if not rs:
                continue
            print(f"   {plat}: pass {sum(r['passed'] for r in rs)}/{len(rs)}, false successes {sum(r['false_success'] for r in rs)}, "
                  f"asked {sum(bool(r.get('asked')) for r in rs)}, "
                  f"compiled {sum(r['compiled'] for r in rs)}/{len(rs)}, model calls {sum(r.get('model_calls') or 0 for r in rs)}, "
                  f"median {statistics.median([r.get('wall') or 0 for r in rs]):.1f}s")
            for r in rs:
                print(f"     {r['id']:14} {'PASS' if r['passed'] else ('FALSE' if r['false_success'] else 'fail'):5} "
                      f"{'C' if r['compiled'] else '-'} m={r.get('model_calls')} {r.get('wall')}s {' '.join(r.get('steps', []))}")


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("run", "report"):
        print(__doc__)
        return 2
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so a stopped run still cleans up and releases its lock
    if argv[0] == "report":
        report([Path(a) for a in argv[1:]])
        return 0
    out = Path(argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    plat = argv[argv.index("--platform") + 1] if "--platform" in argv else ""
    only = argv[argv.index("--only") + 1:] if "--only" in argv else []
    config = argv[argv.index("--config") + 1] if "--config" in argv else "planner/configs/voice-v0.toml"
    spec = argv[argv.index("--tasks") + 1] if "--tasks" in argv else str(TASKS)
    only = [a for a in only if a not in ("--tasks", spec, "--keep-browser")]
    # --tasks a.json,b.json: several task files (a sequence can mix their ids)
    every = [t for f in spec.split(",") for t in json.loads(Path(f).read_text())["tasks"]]
    tasks = [t for t in every if (not plat or t["platform"] == plat) and (not only or t["id"] in only)]
    global KEEP_BROWSER
    if "--keep-browser" in argv:
        # a sequence: the requests run in the order --only names them, one Edge for all of them
        KEEP_BROWSER = True
        tasks.sort(key=lambda t: only.index(t["id"]) if t["id"] in only else len(only))
    try:
        run_all(tasks, out, config)
    finally:
        if any(t["platform"] == "win" for t in tasks) and not os.environ.get("VOICE_DEV_NO_SHELL"):
            # the run's resident PowerShell and its ssh master (tools/win_shell_server.py), under the VM lock
            lock = take_lock("win", "t3/voice-v0 dev resident shell stop")
            try:
                subprocess.run([sys.executable, "-m", "tools.vm_shell", "win", "--stop"], cwd=REPO, timeout=60, check=False)
            finally:
                release(lock)
    return 0


def run_all(tasks: list[dict], out: Path, config: str) -> None:
    arms = [a for a in os.environ.get("VOICE_DEV_ARMS", "").split(",") if a]
    if arms:
        # both recognizers per task, back to back, the order alternating, each arm into its own folder
        for i, t in enumerate(tasks):
            for arm in (arms if i % 2 == 0 else arms[::-1]):
                os.environ["VOICE_DEV_ASR"] = arm
                (out / arm).mkdir(parents=True, exist_ok=True)
                run_all_one(t, out / arm, config)
        return
    for t in tasks:
        run_all_one(t, out, config)


def run_all_one(t: dict, out: Path, config: str) -> None:
    label = os.environ.get("VOICE_DEV_LABEL") or "t3/voice-v0 dev"  # the lock owner names the run
    try:
        row = run_task(t, out, config, label)
    except subprocess.TimeoutExpired as exc:  # a VM setup/check/cleanup command hung: retry the task once, then skip it
        print(json.dumps({"id": t["id"], "retry": f"timeout: {str(exc.cmd)[:80]}"}), flush=True)
        try:
            row = run_task(t, out, config, label)
        except subprocess.TimeoutExpired:
            print(json.dumps({"id": t["id"], "skipped": "VM command timed out twice"}), flush=True)
            (out / "skipped.log").open("a").write(t["id"] + "\n")
            return
    if row.get("invalid"):
        print(json.dumps({"id": t["id"], "invalid": "dead model server; rerunning once"}), flush=True)
        (out / "invalid.log").open("a").write(t["id"] + "\n")
        for f in out.glob(f"{t['id']}.*"):
            f.rename(f.with_name(f.name + ".invalid"))
        row = run_task(t, out, config, label)
    keys = ("id", "asr", "spoken", "asr_ms", "passed", "false_success", "compiled", "source", "replans", "model_calls", "wall", "steps")
    print(json.dumps({k: row.get(k) for k in keys if k in row}, ensure_ascii=False, default=str), flush=True)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
