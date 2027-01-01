"""Windows real-window check of our own installer build, in the Windows VM.

    uv run --extra demo python app/e2e/vm/check_win.py install   SETUP.exe   # lock, install, launch with --mock-engine
    uv run --extra demo python app/e2e/vm/check_win.py hotkey                 # hotkey → island expands, focus stays
    uv run --extra demo python app/e2e/vm/check_win.py click X Y              # click an island control, focus stays
    uv run --extra demo python app/e2e/vm/check_win.py escesc                 # Esc Esc stops a task
    uv run --extra demo python app/e2e/vm/check_win.py shot NAME              # full-screen capture (shell, read-only)
    uv run --extra demo python app/e2e/vm/check_win.py cleanup                # quit, uninstall, remove app data

Each step holds the Windows VM lock for its duration (tools/vm_mcp). Input goes through tiny-grounder in the VM.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vmkit import OUT, REPO, Report, grounder, sh  # noqa: E402

LIB = (Path(__file__).resolve().parent / "winlib.ps1").read_text(encoding="utf-8")
TMP = r"C:\Users\claudee\AppData\Local\Temp\gv-test"
EXE = r"$env:LOCALAPPDATA\Grounder Voice\grounder-voice-app.exe"
rep = Report("windows")


def ps(script: str) -> str:
    return sh("win", LIB + "\n" + script)


def info(title: str) -> dict:
    out = ps(f"[GV]::Info('{title}')")
    m = re.search(r"\{.*\}", out)
    return json.loads(m.group(0)) if m else {"found": False, "raw": out[-300:]}


def foreground() -> str:
    out = ps("Foreground").strip()
    return out.splitlines()[-1] if out else ""


def shot(name: str) -> Path:
    from demo.winapps.vm import VMConfig, get

    remote = f"{TMP}\\{name}.png"
    ps(f"New-Item -ItemType Directory -Force '{TMP}' | Out-Null; Shot '{remote}'")
    OUT.mkdir(parents=True, exist_ok=True)
    local = OUT / f"win-{name}.png"
    get(VMConfig.from_env_or_args(), remote.replace("\\", "/"), local, timeout=60)
    return local


def surface_of(receipt: str) -> tuple[str, int]:
    try:
        d = json.loads(receipt)
        return d.get("surface", ""), int(d.get("revision", 0))
    except Exception:
        m = re.search(r'"surface":\s*"([^"]+)".*?"revision":\s*(\d+)', receipt, re.S)
        return (m.group(1), int(m.group(2))) if m else ("", 0)


FRONT_APP = "notepad"


async def open_notepad(g) -> tuple[str, int]:
    """Bring a normal app to the front through tiny-grounder."""
    r = await g.call("open", {"destination": {"app": FRONT_APP}, "platform": "desktop"})
    return surface_of(r)


async def step_install(setup: str) -> None:
    from demo.winapps.vm import VMConfig, put

    async with grounder("win", "t3/voice-app ui check") as g:
        ps(f"New-Item -ItemType Directory -Force '{TMP}' | Out-Null")
        put(VMConfig.from_env_or_args(), Path(setup), f"{TMP}\\setup.exe".replace("\\", "/"), timeout=120)
        out = ps(f"$p = Start-Process -Wait -PassThru '{TMP}\\setup.exe' -ArgumentList '/S'; $p.ExitCode; Test-Path \"{EXE}\"")
        rep.check("silent per-user install (/S), no admin prompt", out.strip().endswith("True"), out.strip().replace("\n", " "))
        ps(f"$env:GROUNDER_VOICE_ALLOW_CAPTURE='1'; Start-Process \"{EXE}\" -ArgumentList '--mock-engine'")
        time.sleep(6)
        isl = info("Grounder island")
        rep.check("island window exists and is visible", isl.get("found") and isl.get("visible"), json.dumps(isl))
        rep.check("island is WS_EX_NOACTIVATE + WS_EX_TOOLWINDOW + topmost, not APPWINDOW (no Alt-Tab/taskbar)",
                  isl.get("noactivate") and isl.get("toolwindow") and isl.get("topmost") and not isl.get("appwindow"))
        rep.check("capture exclusion off under GROUNDER_VOICE_ALLOW_CAPTURE=1 (affinity 0)", isl.get("affinity") == 0)
        setup_w = info("Set up Grounder Voice")
        rep.check("first-run window opens on first launch", setup_w.get("found") and setup_w.get("visible"), json.dumps(setup_w))
        shot("1-first-run")
        print(ps("Get-Process grounder-voice-app | Select-Object Id,MainWindowTitle | Format-List | Out-String"))
    rep.write()


async def step_hotkey() -> None:
    async with grounder("win", "t3/voice-app ui check") as g:
        surf, rev = await open_notepad(g)
        time.sleep(1)
        before = foreground()
        rep.check("Notepad is in front before the hotkey", "Notepad" in before, before)
        r = await g.call("act", {"surface": surf, "revision": rev, "action": {"op": "key", "chord": "ctrl+alt+space"}})
        time.sleep(4.5)  # mock: listening → hearing → plan → acting → ask
        after = foreground()
        rep.check("the front app keeps focus after the hotkey", after == before, f"{before!r} → {after!r}")
        isl = info("Grounder island")
        print("island", isl, "act", r[:300])
        shot("2-hotkey-ask")
    rep.write()


async def step_click(x: int, y: int, bring_front: bool = True) -> None:
    async with grounder("win", "t3/voice-app ui check") as g:
        surf, rev = await open_notepad(g) if bring_front else ("", 0)
        before = foreground()
        await g.call("act", {"surface": surf, "revision": rev, "action": {"op": "click_at", "x": x, "y": y}})
        time.sleep(0.8)
        after = foreground()
        rep.check("clicking an island control does not take focus", after == before, f"{before!r} → {after!r}")
        time.sleep(1.5)
        shot("3-after-click")
    rep.write()


async def step_rawclick(x: int, y: int) -> None:
    """Click without checking focus (e.g. a button in our own First-run window)."""
    async with grounder("win", "t3/voice-app ui check") as g:
        surf, rev = await open_notepad(g)
        r = await g.call("act", {"surface": surf, "revision": rev, "action": {"op": "click_at", "x": x, "y": y}})
        time.sleep(1)
        print(r[:300], foreground(), info("Set up Grounder Voice"))


async def step_setup_later() -> None:
    """Close First-run with its Later button, through UIA (checks the window is reachable by assistive tech)."""
    async with grounder("win", "t3/voice-app ui check") as g:
        r = await g.call("open", {"destination": {"app": "Set up Grounder Voice"}, "platform": "desktop"})
        surf, rev = surface_of(r)
        f = await g.call("find", {"text": "Later", "surface": surf, "platform": "desktop"})
        m = re.search(r'"ref":\s*"([^"]+)"[^}]*?Later|Later[^}]*?"ref":\s*"([^"]+)"', f)
        ref = (m.group(1) or m.group(2)) if m else ""
        rep.check("First-run is reachable by UIA (Later button found)", bool(ref), f[:200])
        if ref:
            f_surf, f_rev = surface_of(f)
            await g.call("act", {"surface": f_surf or surf, "revision": f_rev or rev, "action": {"op": "click", "ref": ref}})
            time.sleep(1)
        rep.check("Later closes First-run", not info("Set up Grounder Voice").get("found"))
    rep.write()


async def step_second_launch() -> None:
    """A second launch must not start a second app; it opens Settings instead (single instance)."""
    async with grounder("win", "t3/voice-app ui check") as g:
        ps(f"Start-Process \"{EXE}\"")
        time.sleep(4)
        n = ps("(Get-Process grounder-voice-app).Count").strip().splitlines()[-1]
        rep.check("second launch keeps one app process", n == "1", f"processes: {n}")
        st = info("Grounder Voice Settings")
        rep.check("second launch opens Settings", st.get("found") and st.get("visible"), json.dumps(st))
        shot("6-settings")
    rep.write()


async def step_privacy() -> None:
    """First-run's microphone button opens Windows Settings → Privacy → Microphone."""
    async with grounder("win", "t3/voice-app ui check") as g:
        # First-run is not an `open` target by title; close Settings (in front) so First-run is the front surface.
        if info("Grounder Voice Settings").get("found"):
            f0 = await g.call("find", {"text": "Settings", "platform": "desktop"})
            s0, r0 = surface_of(f0)
            await g.call("act", {"surface": s0, "revision": r0, "action": {"op": "key", "chord": "alt+f4"}})
            time.sleep(1)
        f = await g.call("find", {"text": "Open privacy settings", "platform": "desktop"})
        m = re.search(r'matches:\s*(\S+)\s+button', f)
        surf, rev = surface_of(f)
        if m:
            await g.call("act", {"surface": surf, "revision": rev, "action": {"op": "click", "ref": m.group(1)}})
        time.sleep(3)
        fg = foreground()
        rep.check("microphone button opens Windows privacy settings", "Settings" in fg and "Grounder" not in fg, fg)
        page = ps("Get-Process SystemSettings -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty MainWindowTitle")
        shot("8-privacy")
        print("page", page.strip())
    rep.write()


async def step_escesc() -> None:
    async with grounder("win", "t3/voice-app ui check") as g:
        surf, rev = await open_notepad(g)
        if "--no-hotkey" not in sys.argv:  # a task is already running (e.g. after `hotkey`, waiting on the ask)
            await g.call("act", {"surface": surf, "revision": rev, "action": {"op": "key", "chord": "ctrl+alt+space"}})
            time.sleep(3.0)
        shot("4-before-escesc")
        surf, rev = await open_notepad(g)
        await g.call("act", {"surface": surf, "revision": rev, "action": {"op": "key", "chord": "Escape"}})
        await g.call("act", {"surface": surf, "revision": rev + 1, "action": {"op": "key", "chord": "Escape"}})
        time.sleep(0.8)
        shot("5-after-escesc")
    rep.write()


async def step_shot(name: str) -> None:
    async with grounder("win", "t3/voice-app ui check") as g:
        print(shot(name), foreground())


async def step_cleanup() -> None:
    async with grounder("win", "t3/voice-app ui check") as g:
        out = ps(
            "Stop-Process -Name grounder-voice-app -Force -ErrorAction SilentlyContinue; Start-Sleep 1;"
            "$u = \"$env:LOCALAPPDATA\\Grounder Voice\\uninstall.exe\";"
            "if (Test-Path $u) { Start-Process -Wait $u -ArgumentList '/S' }; Start-Sleep 2;"
            f"Remove-Item -Recurse -Force \"$env:APPDATA\\dev.tinygrounder.voice\",\"$env:LOCALAPPDATA\\dev.tinygrounder.voice\",'{TMP}' -ErrorAction SilentlyContinue;"
            "Get-Process notepad -ErrorAction SilentlyContinue | Stop-Process -Force;"
            "'left: ' + (Test-Path \"$env:LOCALAPPDATA\\Grounder Voice\") + ' ' + (Test-Path \"$env:APPDATA\\dev.tinygrounder.voice\") + ' ' + [bool](Get-Process grounder-voice-app -ErrorAction SilentlyContinue)"
        )
        rep.check("uninstalled; no app files, data or process left", "left: False False False" in out, out.strip()[-120:])
    rep.write()


if __name__ == "__main__":
    cmd, rest = sys.argv[1], sys.argv[2:]
    fn = {"install": lambda: step_install(rest[0]), "hotkey": step_hotkey, "click": lambda: step_click(int(rest[0]), int(rest[1])),
          "rawclick": lambda: step_rawclick(int(rest[0]), int(rest[1])),
          "escesc": step_escesc, "later": step_setup_later, "second": step_second_launch, "privacy": step_privacy, "shot": lambda: step_shot(rest[0]), "cleanup": step_cleanup}[cmd]
    asyncio.run(fn())
