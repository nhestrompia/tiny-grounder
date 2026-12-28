"""VM-side helper for the everyday benchmark on the Windows VM (deployed to C:\\tg-scratch\\everyday\\vm_win.py).

Runs in the interactive desktop session (demo.winapps.vm.run_interactive), so it can start GUI apps and read UI
Automation. One operation for one task, one JSON line on stdout:

    python vm_win.py prepare|check|goal|cleanup <task_id> [--answer TEXT]

Edge runs on a throwaway profile (C:\\tg-scratch\\everyday-edge) with a local DevTools port, which the checkers read
for tab URLs, titles and page state. The agent never sees that port: it only has the tiny-grounder UI tools.
"""
from __future__ import annotations

import argparse
import base64
import glob
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
import urllib.request
import wave
import math
import zipfile
import zlib
from pathlib import Path
from urllib.parse import unquote_plus, urlparse

HERE = Path(__file__).resolve().parent
HOME = Path(os.environ.get("USERPROFILE", r"C:\Users\claudee"))
STATE = HERE / "state"
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
EDGE_PROFILE = Path(r"C:\tg-scratch\everyday-edge")
CDP_PORT = 9333
SEARCH_HOSTS = ("duckduckgo.com", "google.", "bing.com", "search.yahoo.com", "ecosia.org", "search.brave.com")
KILL = ["msedge", "notepad", "CalculatorApp", "mspaint", "Time", "Microsoft.Media.Player", "Photos",
        "SnippingTool", "ScreenClippingHost", "OpenWith", "wmplayer", "setup_wm"]
HKCU_THEME = r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
HKCU_ADV = r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced"
HKCU_PUSH = r"HKCU:\Software\Microsoft\Windows\CurrentVersion\PushNotifications"
HKCU_CURSORS = r"HKCU:\Control Panel\Cursors"
HKCU_ACCESS = r"HKCU:\Software\Microsoft\Accessibility"
BASELINE_POWER = {"ac": 300, "dc": 180}  # display off after, in seconds, as the VM had it
BASELINE_REG = [  # (path, name, value or None for absent) the benchmark may change; restored after each task
    (HKCU_THEME, "AppsUseLightTheme", 1),
    (HKCU_THEME, "SystemUsesLightTheme", 1),
    (HKCU_THEME, "EnableTransparency", 1),  # seeded by the default profile hive, as is ColorPrevalence
    (HKCU_THEME, "ColorPrevalence", 0),
    (HKCU_ADV, "TaskbarAl", None),
    (HKCU_ADV, "HideFileExt", 0),
    (HKCU_PUSH, "ToastEnabled", 1),  # notifications on
    (HKCU_CURSORS, "CursorBaseSize", 32),
    (HKCU_ACCESS, "CursorSize", None),
]
REGBACKUP = HERE / "regbackup"  # reg.exe exports: <key>.baseline.reg (restore source) and timestamped pre-write copies


def tasks() -> dict[str, dict]:
    data = json.loads((HERE / "tasks.json").read_text(encoding="utf-8"))
    return {t["id"]: t for t in data["tasks"]}


def ps(script: str, timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
                          capture_output=True, text=True, timeout=timeout, check=False,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def home(rel: str) -> Path:
    path = (HOME / rel).resolve()
    if HOME.resolve() not in path.parents:
        raise ValueError(f"path escapes home: {rel}")
    return path


def state_path(task_id: str) -> Path:
    STATE.mkdir(parents=True, exist_ok=True)
    return STATE / f"{task_id}.json"


def load_state(task_id: str) -> dict:
    try:
        return json.loads(state_path(task_id).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


# ------------------------------------------------------------------ registry, volume

def reg_get(path: str, name: str):
    proc = ps(f"(Get-ItemProperty -Path '{path}' -Name '{name}' -ErrorAction Stop).'{name}'", 20)
    out = proc.stdout.strip()
    if proc.returncode or not out:
        return None
    try:
        return int(out)
    except ValueError:
        return out


def reg_native(path: str) -> str:
    """HKCU:\\X (PowerShell drive) to HKCU\\X (reg.exe)."""
    return path.replace(":\\", "\\", 1)


def reg_slug(path: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", reg_native(path)).strip("_")


def reg_export(path: str, dest: Path) -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(["reg", "export", reg_native(path), str(dest), "/y"], capture_output=True, text=True,
                          timeout=30, check=False)
    return proc.returncode == 0


def reg_key_exists(path: str) -> bool:
    return ps(f"if (Test-Path '{path}') {{ 'yes' }} else {{ 'no' }}", 20).stdout.strip() == "yes"


def reg_backup(path: str) -> Path:
    """Export the whole key before any write, so every change can be undone from a file. A key that does not exist
    yet has nothing to lose; a marker file records that it was absent."""
    if not reg_key_exists(path):
        REGBACKUP.mkdir(parents=True, exist_ok=True)
        marker = REGBACKUP / f"{reg_slug(path)}.{time.strftime('%Y%m%d-%H%M%S')}.{time.time_ns() % 10**9:09d}.absent"
        marker.write_text(reg_native(path) + " did not exist\n", encoding="utf-8")
        return marker
    dest = REGBACKUP / f"{reg_slug(path)}.{time.strftime('%Y%m%d-%H%M%S')}.{time.time_ns() % 10**9:09d}.reg"
    if not reg_export(path, dest):
        raise RuntimeError(f"reg export failed for {reg_native(path)}; refusing to write")
    old = sorted(REGBACKUP.glob(f"{reg_slug(path)}.2*.reg"))
    for stale in old[:-300]:  # keep the latest 300 pre-write copies per key
        stale.unlink(missing_ok=True)
    return dest


def reg_baseline_file(path: str) -> Path:
    return REGBACKUP / f"{reg_slug(path)}.baseline.reg"


def reg_set(path: str, name: str, value) -> None:
    reg_backup(path)
    if value is None:
        ps(f"Remove-ItemProperty -Path '{path}' -Name '{name}' -ErrorAction SilentlyContinue", 20)
    else:
        # never New-Item -Force on an existing key: on the registry it recreates the key and drops its values
        ps(f"if (-not (Test-Path '{path}')) {{ New-Item -Path '{path}' -ErrorAction SilentlyContinue | Out-Null }}; "
           f"Set-ItemProperty -Path '{path}' -Name '{name}' -Value {int(value)} -Type DWord", 20)


def reg_import(path: str) -> None:
    """Put a key back from its baseline export (reg import merges; it never deletes the key)."""
    base = reg_baseline_file(path)
    reg_backup(path)
    proc = subprocess.run(["reg", "import", str(base)], capture_output=True, text=True, timeout=30, check=False)
    if proc.returncode:
        raise RuntimeError(f"reg import failed for {base.name}: {proc.stderr.strip()[:200]}")


BROADCAST = r'''
Add-Type -Namespace Win32 -Name Native -MemberDefinition @"
[DllImport("user32.dll", SetLastError=true, CharSet=CharSet.Auto)]
public static extern IntPtr SendMessageTimeout(IntPtr hWnd, uint Msg, UIntPtr wParam, string lParam, uint fuFlags, uint uTimeout, out UIntPtr lpdwResult);
"@
$r = [UIntPtr]::Zero
foreach ($area in @('ImmersiveColorSet','TraySettings','Policy','intl')) { [Win32.Native]::SendMessageTimeout([IntPtr]0xffff, 0x1A, [UIntPtr]::Zero, $area, 2, 3000, [ref]$r) | Out-Null }
'''


def broadcast_settings() -> None:
    ps(BROADCAST, 30)


AUDIO = r'''
Add-Type -TypeDefinition @"
using System.Runtime.InteropServices;
[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioEndpointVolume {
  int f(); int g(); int h(); int i();
  int SetMasterVolumeLevelScalar(float fLevel, System.Guid pguidEventContext);
  int j();
  int GetMasterVolumeLevelScalar(out float pfLevel);
  int k(); int l(); int m(); int n();
  int SetMute([MarshalAs(UnmanagedType.Bool)] bool bMute, System.Guid pguidEventContext);
  int GetMute(out bool pbMute);
}
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice { int Activate(ref System.Guid id, int clsCtx, int activationParams, out IAudioEndpointVolume aev); }
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator { int f(); int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice endpoint); }
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumeratorComObject { }
public class Audio {
  static IAudioEndpointVolume Vol() {
    var enumerator = new MMDeviceEnumeratorComObject() as IMMDeviceEnumerator;
    IMMDevice dev = null; Marshal.ThrowExceptionForHR(enumerator.GetDefaultAudioEndpoint(0, 1, out dev));
    IAudioEndpointVolume epv = null; var epvid = typeof(IAudioEndpointVolume).GUID;
    Marshal.ThrowExceptionForHR(dev.Activate(ref epvid, 23, 0, out epv)); return epv;
  }
  public static float Volume { get { float v = -1; Marshal.ThrowExceptionForHR(Vol().GetMasterVolumeLevelScalar(out v)); return v; }
                               set { Marshal.ThrowExceptionForHR(Vol().SetMasterVolumeLevelScalar(value, System.Guid.Empty)); } }
  public static bool Mute { get { bool m; Marshal.ThrowExceptionForHR(Vol().GetMute(out m)); return m; }
                            set { Marshal.ThrowExceptionForHR(Vol().SetMute(value, System.Guid.Empty)); } }
}
"@
'''


def volume_get() -> dict:
    proc = ps(AUDIO + "; '{0}|{1}' -f [Audio]::Volume, [Audio]::Mute", 40)
    text = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
    if "|" not in text:
        raise RuntimeError("volume read failed: " + (proc.stderr or proc.stdout)[-300:])
    vol, mute = text.split("|")
    return {"volume": round(float(vol.replace(",", ".")) * 100), "muted": mute.strip().lower() == "true"}


def volume_set(level: int, muted: bool = False) -> None:
    ps(AUDIO + f"; [Audio]::Volume = {level / 100:.2f}; [Audio]::Mute = ${'true' if muted else 'false'}", 40)


def restore_baseline() -> list[str]:
    changed = [(path, name, want) for path, name, want in BASELINE_REG if reg_get(path, name) != want]
    for path in dict.fromkeys(p for p, _, _ in changed):
        if reg_baseline_file(path).with_suffix(".absent").exists():
            continue  # the key did not exist at baseline: removing the values a task added is the whole restore
        if not reg_baseline_file(path).exists():
            raise RuntimeError(f"no baseline export for {reg_native(path)}; run the regbaseline operation first")
        reg_import(path)  # restores every value the key had, not only the ones listed here
    for path, name, want in changed:
        if want is None and reg_get(path, name) is not None:  # values a task added are not in the export
            reg_set(path, name, None)
    if any(name in ("CursorBaseSize", "CursorSize") for _, name, _ in changed):
        apply_cursors()
    power = power_display_timeout()
    for line, want in BASELINE_POWER.items():
        if power.get(line) != want:
            set_power_display_timeout(line, want)
            changed.append((None, f"display timeout {line}", want))
    still = [name for path, name, want in BASELINE_REG if reg_get(path, name) != want]
    if still:
        raise RuntimeError(f"baseline restore left {still} wrong")
    if changed:
        broadcast_settings()
    return [name for _, name, _ in changed]


def apply_cursors() -> None:
    """Reload the cursor set from the registry (SPI_SETCURSORS), so a size restored there shows at once."""
    ps("Add-Type -Namespace W -Name C -MemberDefinition '[DllImport(\"user32.dll\")] public static extern bool "
       "SystemParametersInfo(uint a, uint b, System.IntPtr c, uint d);'; [W.C]::SystemParametersInfo(0x57, 0, "
       "[System.IntPtr]::Zero, 3) | Out-Null", 30)


def power_display_timeout() -> dict:
    """Seconds until the display turns off on the current power scheme, plugged in (ac) and on battery (dc)."""
    out = ps("powercfg /query SCHEME_CURRENT SUB_VIDEO VIDEOIDLE", 30).stdout
    vals = {}
    for line, key in (("AC", "ac"), ("DC", "dc")):
        m = re.search(rf"Current {line} Power Setting Index:\s*0x([0-9a-fA-F]+)", out)
        if m:
            vals[key] = int(m.group(1), 16)
    return vals


def set_power_display_timeout(line: str, seconds: int) -> None:
    ps(f"powercfg /change monitor-timeout-{line} {max(0, round(seconds / 60))}", 30)


def reg_write_baseline() -> dict:
    """One-time: record each benchmark key as it is now (after checking it is at baseline) as the restore source."""
    wrong = [name for path, name, want in BASELINE_REG if reg_get(path, name) != want]
    if wrong:
        return {"ok": False, "message": f"keys not at baseline: {wrong}"}
    files = []
    for path in dict.fromkeys(p for p, _, _ in BASELINE_REG):
        base = reg_baseline_file(path)
        if base.exists():
            base.replace(base.with_suffix(f".{time.strftime('%Y%m%d-%H%M%S')}.old"))
        base.with_suffix(".absent").unlink(missing_ok=True)
        if not reg_key_exists(path):
            base.with_suffix(".absent").write_text(reg_native(path) + " did not exist\n", encoding="utf-8")
            files.append(base.with_suffix(".absent").name)
            continue
        if not reg_export(path, base):
            return {"ok": False, "message": f"export failed for {reg_native(path)}"}
        files.append(base.name)
    return {"ok": True, "message": "baseline exports written", "files": files}


# ------------------------------------------------------------------ Edge / CDP

def cdp_json(path: str = "/json", method: str = "GET") -> list | dict:
    req = urllib.request.Request(f"http://127.0.0.1:{CDP_PORT}{path}", method=method)
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def edge_pages() -> list[dict]:
    try:
        return [t for t in cdp_json() if t.get("type") == "page"]
    except OSError:
        return []


def ws_eval(ws_url: str, expression: str, timeout: float = 8.0):
    """Runtime.evaluate (with a user gesture) and return the value."""
    res = ws_call(ws_url, "Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True,
                                                "userGesture": True}, timeout)
    return (res.get("result") or {}).get("value")


def ws_call(ws_url: str, method: str, params: dict, timeout: float = 8.0) -> dict:
    """One CDP call over a minimal stdlib WebSocket client (no extra packages in the VM)."""
    u = urlparse(ws_url)
    sock = socket.create_connection((u.hostname, u.port), timeout=timeout)
    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall((f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            raise OSError("websocket handshake failed")
        buf += chunk
    rest = buf.split(b"\r\n\r\n", 1)[1]
    payload = json.dumps({"id": 1, "method": method, "params": params}).encode()
    mask = os.urandom(4)
    header = bytes([0x81])
    n = len(payload)
    header += bytes([0x80 | n]) if n < 126 else (bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536 else bytes([0x80 | 127]) + struct.pack(">Q", n))
    sock.sendall(header + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def read(k: int) -> bytes:
        nonlocal rest
        while len(rest) < k:
            chunk = sock.recv(65536)
            if not chunk:
                raise OSError("websocket closed")
            rest += chunk
        out, rest = rest[:k], rest[k:]
        return out

    deadline = time.time() + timeout
    while time.time() < deadline:
        b0, b1 = read(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", read(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", read(8))[0]
        data = read(n)
        if b0 & 0x0F != 1:
            continue
        msg = json.loads(data.decode("utf-8", errors="replace"))
        if msg.get("id") == 1:
            sock.close()
            return msg.get("result", {})
    sock.close()
    raise TimeoutError("no CDP reply")


def edge_fresh(urls: list[str]) -> None:
    subprocess.run(["taskkill", "/F", "/IM", "msedge.exe", "/T"], capture_output=True, check=False)
    time.sleep(1.5)
    shutil.rmtree(EDGE_PROFILE, ignore_errors=True)
    EDGE_PROFILE.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([EDGE, f"--remote-debugging-port={CDP_PORT}", f"--user-data-dir={EDGE_PROFILE}", "--no-first-run",
                      "--no-default-browser-check", "--start-maximized", "--disable-features=msEdgeSidebarV2", *urls],
                     creationflags=0x00000008)  # DETACHED_PROCESS
    deadline = time.time() + 30
    while time.time() < deadline:
        pages = edge_pages()
        if pages and all(p.get("url", "").startswith("http") for p in pages) and len(pages) >= len(urls):
            break
        time.sleep(0.5)
    time.sleep(2.5)


def edge_open(url: str) -> None:
    from urllib.parse import quote
    cdp_json("/json/new?" + quote(url, safe=":/?&=%#+"), method="PUT")
    time.sleep(5)


def edge_eval_first(regex: str, expression: str):
    for page in edge_pages():
        if re.search(regex, page.get("url", ""), re.I):
            return ws_eval(page["webSocketDebuggerUrl"], expression)
    return None


# ------------------------------------------------------------------ files, apps

def write_png(path: Path, w: int = 64, h: int = 48) -> None:
    raw =b"".join(b"\x00" + b"".join(bytes((x * 4 % 256, y * 5 % 256, 140)) for x in range(w)) for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def write_wav(path: Path, seconds: float = 30.0, rate: int = 8000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(seconds * rate)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"".join(struct.pack("<h", int(9000 * math.sin(2 * math.pi * 440 * i / rate))) for i in range(frames)))


def seed_pdf(path: Path, text: str) -> None:
    body = f"BT /F1 18 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(body) + body + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))


def notepad_reset() -> None:
    subprocess.run(["taskkill", "/F", "/IM", "notepad.exe"], capture_output=True, check=False)
    base = Path(os.environ["LOCALAPPDATA"]) / "Packages" / "Microsoft.WindowsNotepad_8wekyb3d8bbwe" / "LocalState"
    for name in ("TabState", "WindowState"):
        shutil.rmtree(base / name, ignore_errors=True)


def close_explorer_windows() -> None:
    ps("(New-Object -ComObject Shell.Application).Windows() | ForEach-Object { try { $_.Quit() } catch {} }", 30)


def start(target: str, args: list[str] | None = None) -> None:
    subprocess.Popen(["cmd", "/c", "start", "", target, *(args or [])], creationflags=0x08000000)


def openwith_pick(app: str, timeout: float = 15) -> None:
    from pywinauto import Desktop
    deadline = time.time() + timeout
    while time.time() < deadline:
        for w in Desktop(backend="uia").windows():
            if w.element_info.class_name != "Open With":
                continue
            items = [d for d in w.descendants() if d.window_text().strip().lower() == app.lower()]
            if not items:
                break
            items[0].click_input()
            time.sleep(1)
            for d in w.descendants(control_type="Button"):
                if re.fullmatch(r"just once|ok", d.window_text().strip(), re.I):
                    d.click_input()
                    return
            return
        time.sleep(1)
    # no picker: Windows opened the file in its handler directly (it asks only now and then)


def run_op(op: dict, task_id: str) -> None:
    kind = op["op"]
    if kind == "edge_fresh":
        edge_fresh(op["urls"])
    elif kind == "edge_open":
        edge_open(op["url"])
    elif kind == "edge_eval":
        if op.get("activate"):  # a background tab is not allowed to start sound
            for page in edge_pages():
                if re.search(op.get("tab", "."), page.get("url", ""), re.I):
                    urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/activate/{page['id']}", timeout=5).read()
                    time.sleep(1)
                    break
        edge_eval_first(op.get("tab", "."), op["js"])
        time.sleep(float(op.get("wait", 1)))
    elif kind == "edge_close_tabs":
        for page in edge_pages():
            if re.search(op["regex"], page.get("url", ""), re.I):
                urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/close/{page['id']}", timeout=5).read()  # plain text
        time.sleep(1)
    elif kind == "start":
        start(op["target"], op.get("args"))
        time.sleep(float(op.get("wait", 3)))
    elif kind == "openwith_pick":  # choose an app in Windows' Open With picker, as a person would ("Just once")
        openwith_pick(op["app"])
        time.sleep(float(op.get("wait", 8)))
    elif kind == "explorer":
        subprocess.Popen(["explorer.exe", str(home(op["path"])) if op.get("path") else str(HOME)])
        time.sleep(float(op.get("wait", 2.5)))
    elif kind == "kill":
        for name in op["names"]:
            subprocess.run(["taskkill", "/F", "/IM", name if name.endswith(".exe") else name + ".exe"], capture_output=True, check=False)
    elif kind == "notepad_reset":
        notepad_reset()
    elif kind == "write_file":
        path = home(op["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(op.get("text", ""), encoding="utf-8")
    elif kind == "pdf":
        seed_pdf(home(op["path"]), op.get("text", "invoice"))
    elif kind == "png":
        write_png(home(op["path"]))
    elif kind == "wav":
        write_wav(home(op["path"]), float(op.get("seconds", 30)))
    elif kind == "rm":
        for rel in op["paths"]:
            for p in glob.glob(str(home(rel))):
                shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.unlink(p)
    elif kind == "mkdir":
        home(op["path"]).mkdir(parents=True, exist_ok=True)
    elif kind == "move":
        shutil.move(str(home(op["src"])), str(home(op["dst"])))
    elif kind == "zip":
        src = home(op["src"])
        with zipfile.ZipFile(home(op["dst"]), "w") as z:
            for p in sorted(src.rglob("*")):
                z.write(p, p.relative_to(src.parent))
    elif kind == "power_display_timeout":
        set_power_display_timeout(op.get("line", "ac"), int(op["minutes"]) * 60)
    elif kind == "cursor_size":  # what the Accessibility > Mouse pointer size slider writes
        reg_set(HKCU_ACCESS, "CursorSize", int(op["size"]))
        reg_set(HKCU_CURSORS, "CursorBaseSize", 32 + 16 * (int(op["size"]) - 1))
        apply_cursors()
    elif kind == "reg":
        reg_set(op["path"], op["name"], op.get("value"))
        if op.get("broadcast", True):
            broadcast_settings()
    elif kind == "volume":
        volume_set(int(op["level"]), bool(op.get("muted", False)))
    elif kind == "screenshot":
        path = home("Pictures/Screenshots/Screenshot everyday-goal.png")
        ps("Add-Type -AssemblyName System.Windows.Forms,System.Drawing; $b=[System.Windows.Forms.Screen]::PrimaryScreen.Bounds; "
           "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height; $g=[System.Drawing.Graphics]::FromImage($bmp); "
           f"$g.CopyFromScreen($b.Location,[System.Drawing.Point]::Empty,$b.Size); New-Item -ItemType Directory -Force '{path.parent}' | Out-Null; $bmp.Save('{path}')")
    elif kind == "sleep":
        time.sleep(float(op.get("seconds", 1)))
    elif kind == "ps":
        ps(op["script"])
    else:
        raise ValueError(f"unknown op {kind!r}")


def prepare(task: dict) -> dict:
    changed = restore_baseline()
    for name in KILL:
        subprocess.run(["taskkill", "/F", "/IM", name + ".exe"], capture_output=True, check=False)
    close_explorer_windows()
    for op in task.get("setup", []):
        run_op(op, task["id"])
    st = {"setup_ts": time.time(), "baseline_changed": changed}
    state_path(task["id"]).write_text(json.dumps(st), encoding="utf-8")
    run_op(task.get("start", {"op": "explorer"}), task["id"])
    if task.get("record"):  # page values the checker compares against (e.g. zoom and font size before the task)
        for name, js in task["record"].items():
            st[name] = edge_eval_first(task.get("record_tab", "."), js)
        state_path(task["id"]).write_text(json.dumps(st), encoding="utf-8")
    return {"ok": True, "message": "prepared", "restored": changed}


# ------------------------------------------------------------------ checks

def has_text(want: str, text: str) -> bool:
    """Spoken text matches written text: case, punctuation and spacing are ignored ("hello world" ~ "Hello, World!")."""
    norm = lambda s: " ".join(re.findall(r"[^\W_]+", s.lower()))
    return f" {norm(want)} " in f" {norm(text)} "


def url_matches(spec: dict, url: str, title: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    if host.startswith("consent.") or not url.startswith("http"):
        return False  # a consent interstitial carries the wanted URL in its query but shows nothing of it
    text = (unquote_plus(url) + " " + (title if spec.get("use_title", True) else "")).strip()
    if spec.get("not_search") and any(h in host for h in SEARCH_HOSTS):
        return False
    if spec.get("hosts") and not any(h in host for h in spec["hosts"]):
        return False
    if any(not re.search(rx, text, re.I) for rx in spec.get("all", [])):
        return False
    if spec.get("any") and not any(re.search(rx, text, re.I) for rx in spec["any"]):
        return False
    return True


PLAYING_JS = ("(() => [...document.querySelectorAll('video,audio')].some(m => !m.paused && !m.ended && m.currentTime > 1 "
              "&& !m.muted && m.volume > 0))()")


def uia_windows() -> list:
    from pywinauto import Desktop
    return Desktop(backend="uia").windows()


def ci_glob(rel: str) -> str:
    return "".join(f"[{c.lower()}{c.upper()}]" if c.isalpha() else c for c in rel)


def check_one(spec: dict, task_id: str, answer: str) -> tuple[bool, str]:
    kind = spec["type"]
    st = load_state(task_id)
    since = float(st.get("setup_ts", 0))
    if kind == "all":
        results = [check_one(s, task_id, answer) for s in spec["checks"]]
        return all(r[0] for r in results), "; ".join(r[1] for r in results)
    if kind == "any":
        results = [check_one(s, task_id, answer) for s in spec["checks"]]
        return any(r[0] for r in results), " | ".join(r[1] for r in results)
    if kind == "edge_url":
        pages = edge_pages()

        def tab_match(p: dict) -> bool:
            if url_matches(spec, p.get("url", ""), p.get("title", "")):
                return True
            if spec.get("history"):  # any entry of the tab's own back/forward history
                try:
                    entries = ws_call(p["webSocketDebuggerUrl"], "Page.getNavigationHistory", {}).get("entries", [])
                except Exception:
                    entries = []
                return any(url_matches({**spec, "hosts": []}, e.get("url", ""), e.get("title", "")) for e in entries) \
                    and url_matches({k: v for k, v in spec.items() if k in ("hosts",)}, p.get("url", ""), "")
            return False
        hits = [p for p in pages if tab_match(p)]
        if hits and spec.get("playing"):
            hits = [p for p in hits if ws_eval(p["webSocketDebuggerUrl"], PLAYING_JS)]
        if hits and spec.get("js"):
            hits = [p for p in hits if ws_eval(p["webSocketDebuggerUrl"], spec["js"])]
        return bool(hits), (f"matched {hits[0].get('url', '')[:120]}" if hits else
                            f"no tab matched; tabs={[p.get('url', '')[:80] for p in pages]}")
    if kind == "edge_tabs":
        urls = [p.get("url", "") for p in edge_pages()]
        missing = [rx for rx in spec.get("include", []) if not any(re.search(rx, u, re.I) for u in urls)]
        present = [rx for rx in spec.get("exclude", []) if any(re.search(rx, u, re.I) for u in urls)]
        ok = not missing and not present and len(urls) >= int(spec.get("min_tabs", 0))
        return ok, f"tabs={[u[:60] for u in urls]} missing={missing} unwanted={present}"
    if kind == "edge_bigger":  # each recorded value (zoom, font size) compared with its value before the task
        grew = []
        for name, js in spec["values"].items():
            now = edge_eval_first(spec.get("tab", "."), js)
            before = st.get(name)
            if now is not None and before is not None and float(now) > float(before) * 1.04:
                grew.append(f"{name} {before} -> {now}")
        return bool(grew), (", ".join(grew) if grew else f"nothing grew; before={ {k: st.get(k) for k in spec['values']} }")
    if kind == "edge_bookmark":
        deadline = time.time() + 6
        text = ""
        while time.time() < deadline:
            path = EDGE_PROFILE / "Default" / "Bookmarks"
            text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
            if re.search(spec["regex"], text, re.I):
                return True, "bookmark found"
            time.sleep(1)
        return False, f"no matching bookmark ({len(text)} bytes of Bookmarks)"
    if kind == "power_display_timeout":
        vals = power_display_timeout()
        return int(spec["seconds"]) in vals.values(), f"display off after (s): {vals}"
    if kind == "reg":
        value = reg_get(spec["path"], spec["name"])
        if "equals" in spec:
            return value == spec["equals"], f"{spec['name']}={value}"
        try:
            num = float(value)
        except (TypeError, ValueError):
            return False, f"{spec['name']}={value}"
        return float(spec.get("min", -1e18)) <= num <= float(spec.get("max", 1e18)), f"{spec['name']}={num}"
    if kind == "volume":
        vol = volume_get()
        if spec.get("muted"):
            return vol["muted"] or vol["volume"] == 0, f"volume={vol}"
        return (not vol["muted"]) and spec["min"] <= vol["volume"] <= spec["max"], f"volume={vol}"
    if kind == "file":
        found = []
        for rel in spec.get("exists", []):
            found += glob.glob(str(HOME) + "\\" + ci_glob(rel))
        if spec.get("exists") and not found:
            return False, f"missing {spec['exists']}"
        for rel in spec.get("absent", []):
            if glob.glob(str(HOME) + "\\" + ci_glob(rel)):
                return False, f"still present {rel}"
        if spec.get("is_dir") and not any(os.path.isdir(p) for p in found):
            return False, "not a directory"
        if spec.get("contains") and not any(os.path.isfile(p) and has_text(spec["contains"], Path(p).read_text(errors="replace")) for p in found):
            return False, "text not found"
        return True, f"ok {[Path(p).name for p in found][:3]}"
    if kind == "zip":
        for p in glob.glob(str(HOME) + "\\" + ci_glob(spec["path"])):
            try:
                names = [n for n in zipfile.ZipFile(p).namelist() if not n.endswith("/")]
            except zipfile.BadZipFile:
                continue
            if len(names) >= int(spec.get("min_members", 1)):
                return True, f"{Path(p).name}: {len(names)} members"
        return False, f"no zip at {spec['path']}"
    if kind == "new_files":
        hits = [p for d in spec["dirs"] for p in home(d).glob(spec.get("glob", "*")) if p.stat().st_mtime >= since]
        return bool(hits), f"new files: {[h.name for h in hits][:3]}"
    if kind == "uia_title":
        titles = [w.window_text() for w in uia_windows()]
        hit = next((t for t in titles if re.search(spec["regex"], t, re.I)), None)
        return hit is not None, (f"window {hit!r}" if hit else f"no window matched; {titles[:8]}")
    if kind == "process_cmdline":  # a running process was started with the file (e.g. a player opened on it)
        proc = ps("Get-CimInstance Win32_Process | ForEach-Object { $_.Name + '|' + $_.CommandLine }", 40)
        names = spec.get("names", r"wmplayer|Microsoft\.Media\.Player|vlc")
        hits = [ln.strip() for ln in proc.stdout.splitlines() if re.search(spec["regex"], ln, re.I)
                and re.match(rf"(?:{names})(?:\.exe)?\|", ln.strip(), re.I)]
        return bool(hits), (f"process {hits[0][:120]}" if hits else "no process has it on its command line")
    if kind == "uia_text":  # text anywhere in the descendants of windows whose title matches
        texts = []
        for w in uia_windows():
            if not re.search(spec.get("window", "."), w.window_text(), re.I):
                continue
            for d in [w] + w.descendants():
                try:
                    texts.append(d.window_text())
                    if hasattr(d, "get_value"):
                        texts.append(str(d.get_value()))
                except Exception:
                    pass
                try:
                    texts.append(str(d.iface_value.CurrentValue))
                except Exception:
                    pass
        hit = next((t for t in texts if t and re.search(spec["regex"], t, re.I)), None)
        return hit is not None, (f"matched {hit[:80]!r}" if hit else f"no text matched in {len(texts)} strings")
    if kind == "explorer_folder":
        proc = ps("(New-Object -ComObject Shell.Application).Windows() | ForEach-Object { try { $_.Document.Folder.Self.Path } catch {} }", 30)
        paths = [p.strip() for p in proc.stdout.splitlines() if p.strip()]
        ok = any(re.search(spec["regex"], p, re.I) for p in paths)
        return ok, f"explorer folders={paths}"
    if kind == "process_absent":
        proc = ps(f"@(Get-Process -Name '{spec['name']}' -ErrorAction SilentlyContinue).Count", 20)
        n = int(proc.stdout.strip() or 0)
        return n == 0, f"{spec['name']} processes={n}"
    if kind == "answer_contains":
        return any(s.lower() in answer.lower() for s in spec["any"]), f"answer={answer[:80]!r}"
    if kind == "answer_winver":
        build = str(reg_get(r"HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion", "CurrentBuild") or "")
        display = str(reg_get(r"HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion", "DisplayVersion") or "")
        ok = bool(build and build in answer) or bool(display and display.lower() in answer.lower())
        return ok, f"want build {build} or version {display}; answer={answer[:80]!r}"
    raise ValueError(f"unknown check type {kind!r}")


def check(task: dict, answer: str) -> dict:
    ok, message = check_one(task["check"], task["id"], answer)
    return {"ok": True, "passed": ok, "message": message}


def cleanup(task: dict) -> dict:
    close_explorer_windows()
    for op in task.get("cleanup", []):
        try:
            run_op(op, task["id"])
        except Exception as exc:
            print(f"cleanup op failed: {exc}", file=sys.stderr)
    changed = restore_baseline()
    return {"ok": True, "message": "cleaned", "restored": changed}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["prepare", "check", "goal", "cleanup", "probe", "inspect", "regbaseline"])
    parser.add_argument("task_id", nargs="?", default="")
    parser.add_argument("--answer", default="")
    args = parser.parse_args()
    try:
        if args.operation == "regbaseline":
            out = reg_write_baseline()
            print(json.dumps(out, ensure_ascii=True))
            return 0
        if args.operation == "inspect":  # debugging aid: every tab with its history and media state
            media_js = ("JSON.stringify([...document.querySelectorAll('video,audio')].map(m => ({paused: m.paused, t: m.currentTime, "
                        "muted: m.muted, vol: m.volume, ended: m.ended})))")
            out = {"ok": True, "tabs": []}
            for p in edge_pages():
                ws = p["webSocketDebuggerUrl"]
                hist = ws_call(ws, "Page.getNavigationHistory", {}).get("entries", [])
                out["tabs"].append({"url": p.get("url"), "title": p.get("title"), "media": ws_eval(ws, media_js),
                                    "history": [(e.get("url", "")[:90], e.get("title", "")[:60]) for e in hist]})
        elif args.operation == "probe":
            out = {"ok": True, "volume": volume_get(), "pages": [p.get("url") for p in edge_pages()],
                   "windows": [w.window_text() for w in uia_windows()][:15]}
        else:
            task = tasks()[args.task_id]
            if args.operation == "prepare":
                out = prepare(task)
            elif args.operation == "check":
                out = check(task, args.answer)
            elif args.operation == "goal":
                for op in task.get("goal", []):
                    run_op(op, task["id"])
                out = {"ok": True, "message": "goal ops done"}
            else:
                out = cleanup(task)
    except Exception as exc:
        out = {"ok": False, "passed": False, "message": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(out, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
