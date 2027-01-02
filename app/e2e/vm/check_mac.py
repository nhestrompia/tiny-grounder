"""macOS real-window check of our own .app build, in the Mac VM (8 GB: mock engine only, no models).

    uv run --extra demo python app/e2e/vm/check_mac.py install APP.zip   # lock, copy to ~/gv-test, launch --mock-engine
    uv run --extra demo python app/e2e/vm/check_mac.py hotkey             # ⌥Space with TextEdit in front
    uv run --extra demo python app/e2e/vm/check_mac.py answer iCloud       # press an ask option on the island (AX)
    uv run --extra demo python app/e2e/vm/check_mac.py escesc
    uv run --extra demo python app/e2e/vm/check_mac.py cleanup            # quit, delete ~/gv-test and app data

Input goes through tiny-grounder in the VM; the shell only copies, launches our app, reads window state and cleans up.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vmkit import OUT, Report, grounder, sh  # noqa: E402

APP = "$HOME/gv-test/Grounder Voice.app"
rep = Report("macos")

# Window list through CoreGraphics (read-only), via JXA: the ssh login session is the VM's GUI session.
WINLIST = r'''
cat > /tmp/gvwin.js <<'JS'
ObjC.import('CoreGraphics'); ObjC.import('Foundation');
const arr = ObjC.castRefToObject($.CGWindowListCopyWindowInfo($.kCGWindowListOptionOnScreenOnly, 0));
const out = [];
for (let i = 0; i < arr.count; i++) {
  const w = ObjC.deepUnwrap(arr.objectAtIndex(i));
  if ((w.kCGWindowOwnerName || '').startsWith('Grounder'))
    out.push({owner: w.kCGWindowOwnerName, name: w.kCGWindowName || null, layer: w.kCGWindowLayer, bounds: w.kCGWindowBounds,
              sharing: w.kCGWindowSharingState, pid: w.kCGWindowOwnerPID});
}
JSON.stringify(out)
JS
osascript -l JavaScript /tmp/gvwin.js
'''
AXDUMP = "$HOME/tg/grounder/extract/macos/.build/release/axdump"


def windows() -> list[dict]:
    out = sh("mac", WINLIST)
    m = re.search(r"\[.*\]", out, re.S)
    return json.loads(m.group(0)) if m else []


def front_app() -> str:
    """The frontmost app as Accessibility reports it (the same helper tiny-grounder uses)."""
    out = sh("mac", f'{AXDUMP} --frontmost --max-elements 1 2>/dev/null | head -c 200')
    m = re.search(r'"app":"([^"]*)"', out)
    return m.group(1) if m else "?"


def shot(name: str) -> Path:
    from demo.macapps.vm import VMConfig, get

    sh("mac", f"mkdir -p $HOME/gv-test && screencapture -x $HOME/gv-test/{name}.png")
    OUT.mkdir(parents=True, exist_ok=True)
    local = OUT / f"mac-{name}.png"
    get(VMConfig.from_env_or_args(), f"gv-test/{name}.png", local, timeout=60, missing_ok=True)
    return local


def surface_of(receipt: str) -> tuple[str, int]:
    try:
        d = json.loads(receipt.split("\n", 1)[0])
        return d.get("surface", ""), int(d.get("revision", 0))
    except Exception:
        m = re.search(r'"surface":\s*"([^"]+)".*?"revision":\s*(\d+)', receipt, re.S)
        return (m.group(1), int(m.group(2))) if m else ("", 0)


async def textedit(g) -> tuple[str, int]:
    r = await g.call("open", {"destination": {"app": "TextEdit"}, "platform": "desktop"})
    return surface_of(r)


async def step_install(zip_path: str) -> None:
    from demo.macapps.vm import VMConfig, put

    async with grounder("mac", "t3/voice-app ui check") as g:
        sh("mac", "rm -rf $HOME/gv-test && mkdir -p $HOME/gv-test")
        put(VMConfig.from_env_or_args(), Path(zip_path), "gv-test/app.zip", timeout=120)
        out = sh("mac", f'cd $HOME/gv-test && ditto -x -k app.zip . && rm app.zip && ls -d "{APP}" && '
                        f'open -n "{APP}" --env GROUNDER_VOICE_ALLOW_CAPTURE=1 --args --mock-engine; echo rc=$?')
        rep.check("our .app copied to ~/gv-test and launched with --mock-engine", "rc=0" in out, out.strip()[-160:])
        time.sleep(6)
        ws = windows()
        print(json.dumps(ws, indent=1))
        island = next((w for w in ws if w.get("name") == "Grounder island" or (w["bounds"]["Width"] == 480 and w["bounds"]["Height"] == 240)), None)
        rep.check("island window on screen", island is not None, json.dumps(island))
        if island:
            rep.check("island at status-window level (25), above normal windows", island["layer"] == 25, f"layer {island['layer']}")
            # No notch in the VM: the shape hangs from the top-centre of the menu bar.
            sw = float(sh("mac", """osascript -l JavaScript -e 'ObjC.import("AppKit"); $.NSScreen.screens.objectAtIndex(0).frame.size.width'""").strip() or 0)
            b = island["bounds"]
            rep.check("island window flush with the top of the screen, over the menu bar", b["Y"] == 0, json.dumps(b))
            rep.check("island window centred on the screen (no notch)", abs(b["X"] + b["Width"] / 2 - sw / 2) <= 1, f"screen {sw}, {json.dumps(b)}")
        setup_w = next((w for w in ws if w.get("name") == "Set up Grounder Voice"), None)
        rep.check("first-run window opens on first launch", setup_w is not None)
        print("front", front_app())
        shot("1-first-run")
    rep.write()


def front_title() -> str:
    out = sh("mac", f'{AXDUMP} --frontmost --max-elements 1 2>/dev/null | head -c 4000')
    m = re.search(r'"title":"([^"]*)"', out)
    return m.group(1) if m else "?"


def ref_of(receipt: str, label: str) -> str:
    m = re.search(r'\{"label":"' + re.escape(label) + r'","ref":"([^"]+)","role":"button"', receipt)
    return m.group(1) if m else ""


async def step_setup() -> None:
    """First-run window: the Accessibility button opens the right System Settings pane; Later closes the window."""
    async with grounder("mac", "t3/voice-app ui check") as g:
        r = await g.call("open", {"destination": {"window": "Grounder Voice::Set up Grounder Voice"}, "platform": "desktop"})
        surf, rev = surface_of(r)
        btn = ref_of(r, "Open Settings")
        rep.check("first-run window reachable through Accessibility", bool(btn), surf)
        if btn:
            await g.call("act", {"surface": surf, "revision": rev, "action": {"op": "select", "ref": btn}})
            time.sleep(3)
            app, title = front_app(), front_title()
            shot("1b-privacy-pane")
            rep.check("Accessibility button opens System Settings → Accessibility", app == "System Settings" and "ccessib" in title,
                      f"{app} / {title}")
            sh("mac", 'pkill -x "System Settings"; true')
            time.sleep(1)
        r = await g.call("open", {"destination": {"window": "Grounder Voice::Set up Grounder Voice"}, "platform": "desktop"})
        surf, rev = surface_of(r)
        later = ref_of(r, "Later")
        if later:
            await g.call("act", {"surface": surf, "revision": rev, "action": {"op": "select", "ref": later}})
            time.sleep(1.5)
        left = [w for w in windows() if w.get("name") == "Set up Grounder Voice"]
        rep.check("Later closes the first-run window", bool(later) and not left)
    rep.write()


async def step_perms() -> None:
    """Allow → Screen Recording in First-run: the app itself calls CGRequestScreenCaptureAccess, which must add
    Grounder Voice to System Settings → Privacy & Security → Screen & System Audio Recording."""
    async with grounder("mac", "t3/voice-app ui check") as g:
        r = await g.call("open", {"destination": {"window": "Grounder Voice::Set up Grounder Voice"}, "platform": "desktop"})
        surf, rev = surface_of(r)
        allows = re.findall(r'\{"label":"Allow","ref":"([^"]+)","role":"button"', r)
        rep.check("First-run shows Allow for the permissions not yet given", len(allows) >= 2, f"{len(allows)} Allow buttons")
        if allows:
            # Rows are microphone, accessibility, screen recording: the last Allow is Screen Recording.
            await g.call("act", {"surface": surf, "revision": rev, "action": {"op": "select", "ref": allows[-1]}})
            time.sleep(4)
            ws = sh("mac", WINLIST.replace("startsWith('Grounder')", "length >= 0"))
            prompt = any(k in ws for k in ("universalAccessAuthWarn", "Screen Recording", "record this computer"))
            shot("8-screen-request")
            r2 = await g.call("open", {"destination": {"app": "System Settings"}, "platform": "desktop"})
            listed = "Grounder Voice" in r2
            shot("9-screen-recording-pane")
            rep.check("Screen & System Audio Recording lists Grounder Voice after Allow", listed,
                      ("system prompt seen; " if prompt else "") + re.sub(r"\s+", " ", r2[:240]))
            sh("mac", 'pkill -x "System Settings"; pkill -f universalAccessAuthWarn; true')
    rep.write()


async def island_text(g) -> str:
    """The island's visible text, read through Accessibility (this activates nothing; run it last in a step)."""
    r = await g.call("open", {"destination": {"window": "Grounder Voice::Grounder island"}, "platform": "desktop"})
    return r


async def step_hotkey() -> None:
    async with grounder("mac", "t3/voice-app ui check") as g:
        surf, rev = await textedit(g)
        time.sleep(1)
        before = front_app()
        rep.check("TextEdit in front before the hotkey", before == "TextEdit", before)
        r = await g.call("act", {"surface": surf, "revision": rev, "action": {"op": "key", "chord": "alt+space"}})
        print("act", r[:300])
        time.sleep(4.5)
        after = front_app()
        rep.check("TextEdit keeps focus after ⌥Space", after == before, f"{before} → {after}")
        shot("2-hotkey")
        txt = await island_text(g)
        rep.check("island expanded by the hotkey (mock task text visible)", '"Stop"' in txt or "Stop" in txt, txt[:200])
    rep.write()


async def step_answer(option: str) -> None:
    """Answer the ask by pressing an option button through Accessibility (tiny-grounder refuses click_at on a pixel
    that another window covers, so a raw click on the island can't be sent from a window frame)."""
    async with grounder("mac", "t3/voice-app ui check") as g:
        await textedit(g)
        before = front_app()
        txt = await island_text(g)
        surf, rev = surface_of(txt)
        m = re.search(r'\{"label":"([^"]*' + re.escape(option) + r'[^"]*)","ref":"([^"]+)"', txt)
        rep.check(f"ask option '{option}' exposed to Accessibility", m is not None, m.group(1) if m else txt[:200])
        if m:
            r = await g.call("act", {"surface": surf, "revision": rev, "action": {"op": "select", "ref": m.group(2)}})
            rep.check("option pressed", '"error"' not in r[:200], r[:160])
            time.sleep(1.0)
            after = front_app()
            rep.check("answering on the island leaves TextEdit in front", after == before, f"{before} → {after}")
            time.sleep(1.0)
            shot("3-after-answer")
            txt = await island_text(g)
            rep.check("the ask is answered (option buttons gone)", f"{option}\"" not in txt and option not in txt, txt[:300])
    rep.write()


async def step_escesc() -> None:
    async with grounder("mac", "t3/voice-app ui check") as g:
        surf, rev = await textedit(g)
        if "--no-hotkey" not in sys.argv:
            await g.call("act", {"surface": surf, "revision": rev, "action": {"op": "key", "chord": "alt+space"}})
            time.sleep(3.0)
        shot("4-before-escesc")
        surf, rev = await textedit(g)
        await g.call("act", {"surface": surf, "revision": rev, "action": [{"op": "key", "chord": "Escape"}, {"op": "key", "chord": "Escape"}]})
        time.sleep(0.8)
        shot("5-after-escesc")
        txt = await island_text(g)
        rep.check("Esc Esc stopped the task (no Stop button left)", "Stop" not in txt, txt[:300])
    rep.write()


async def step_shot(name: str) -> None:
    async with grounder("mac", "t3/voice-app ui check"):
        print(shot(name), front_app(), json.dumps(windows()))


async def step_cleanup() -> None:
    async with grounder("mac", "t3/voice-app ui check"):
        out = sh("mac", 'pkill -f "gv-test/Grounder Voice.app" ; sleep 1; rm -rf "$HOME/gv-test" '
                        '"$HOME/Library/Application Support/dev.tinygrounder.voice" "$HOME/Library/Caches/dev.tinygrounder.voice" '
                        '"$HOME/Library/WebKit/dev.tinygrounder.voice" "$HOME/Library/Saved Application State/dev.tinygrounder.voice.savedState" '
                        '"$HOME/Library/LaunchAgents/Grounder Voice.plist" /tmp/gvwin.js; '
                        'tccutil reset ScreenCapture dev.tinygrounder.voice >/dev/null 2>&1; '
                        'tccutil reset Accessibility dev.tinygrounder.voice >/dev/null 2>&1; '
                        'tccutil reset Microphone dev.tinygrounder.voice >/dev/null 2>&1; rm -f /tmp/gvwin2.js /tmp/gvfull.png /tmp/ta.plist; '
                        'echo left: $(ls -d "$HOME/gv-test" "$HOME/Library/Application Support/dev.tinygrounder.voice" 2>/dev/null | wc -l) '
                        '$(pgrep -f "Grounder Voice.app" | wc -l)')
        rep.check("app, its data and process removed", re.search(r"left:\s*0\s+0", out) is not None, out.strip()[-80:])
    rep.write()


if __name__ == "__main__":
    cmd, rest = sys.argv[1], sys.argv[2:]
    fn = {"install": lambda: step_install(rest[0]), "setup": step_setup, "hotkey": step_hotkey, "answer": lambda: step_answer(rest[0]),
          "escesc": step_escesc, "perms": step_perms, "shot": lambda: step_shot(rest[0]), "cleanup": step_cleanup}[cmd]
    asyncio.run(fn())
