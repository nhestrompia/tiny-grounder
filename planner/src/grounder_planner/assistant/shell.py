"""Shell commands on the target computer, for what tiny-grounder can't set or read there (v5).

The voice agent acts through tiny-grounder. A few things have no control it can reach: on macOS 26 the volume slider
and the Appearance buttons are not in the accessibility tree, and Windows refuses Win+PrintScreen. Those go through
commands that ship with the OS (osascript, screencapture, open on macOS; PowerShell on Windows), and every one prints
its result back so the step is verified from the readback, never from the command having run.

Where the commands run comes from ``GROUNDER_VOICE_SHELL``:

* ``local`` (the product: the agent runs on the computer it controls): ``bash -c`` on macOS, PowerShell on Windows;
* a command prefix (development on the benchmark VMs): ``python -m tools.vm_shell mac|win``, which runs the script in
  the VM (Windows: in the logged-in desktop session, never an admin shell, nothing left focused);
* unset: no shell; these steps fall back to the UI or say they can't verify.

Nothing here installs anything, and every command only touches the setting or file the request named.
"""
from __future__ import annotations

import asyncio
import os
import re
import shlex
import time
from typing import Any

MAC, WIN = "macos", "windows"


class TargetShell:
    """Runs one script on the target computer: ``argv + [script]``; (exit code, stdout)."""

    def __init__(self, argv: list[str], os_key: str) -> None:
        self.argv, self.os_key = list(argv), os_key
        self.calls = 0
        self.seconds = 0.0

    async def run(self, script: str, timeout: float = 45.0) -> tuple[int, str]:
        self.calls += 1
        started = time.monotonic()
        try:
            proc = await asyncio.create_subprocess_exec(*self.argv, script, stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.DEVNULL)
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), timeout)
            except asyncio.TimeoutError:
                proc.kill()
                return 124, ""
            return proc.returncode or 0, out.decode(errors="replace")
        except OSError:
            return 127, ""
        finally:
            self.seconds += time.monotonic() - started


def shell_from_env(os_key: str, value: str | None = None) -> TargetShell | None:
    value = os.environ.get("GROUNDER_VOICE_SHELL", "") if value is None else value
    value = value.strip()
    if not value:
        return None
    if value == "local":
        argv = ["bash", "-c"] if os_key == MAC else ["powershell", "-NoProfile", "-NonInteractive", "-Command"]
        return TargetShell(argv, os_key)
    return TargetShell(shlex.split(value), os_key)


def parse_kv(out: str) -> dict[str, str]:
    """KEY=value pairs a builder's script printed (the last value of a key wins)."""
    got: dict[str, str] = {}
    for line in (out or "").splitlines():
        whole = re.match(r"\s*(NAMES|CLIP64)=(.*)$", line)  # names with spaces, base64 with "=" padding: the whole line
        if whole:
            got[whole.group(1)] = whole.group(2).strip()
            continue
        for m in re.finditer(r"\b([A-Z_]{2,})=(\S*)", line):
            got[m.group(1)] = m.group(2)
    return got


def _aq(text: str) -> str:
    """An AppleScript string literal."""
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _pq(text: str) -> str:
    """A PowerShell single-quoted literal."""
    return "'" + str(text).replace("'", "''") + "'"


# --------------------------------------------------------------------------- macOS

MAC_READ_VOLUME = ("osascript -e 'set s to get volume settings' -e 'return \"VOL=\" & (output volume of s) & \" MUTED=\" & "
                   "(output muted of s)'")


def mac_volume(value: int | None = None, delta: int | None = None, mute: bool | None = None) -> str:
    """Set the output volume (0-100), change it by ``delta``, or mute/unmute; then print VOL= and MUTED=."""
    lines = []
    if value is not None:
        v = max(0, min(100, int(round(float(value)))))
        lines.append(f"osascript -e 'set volume output volume {v}'")
        if v > 0:
            lines.append("osascript -e 'set volume without output muted'")
    elif delta is not None:
        d = int(round(float(delta)))
        lines.append("osascript -e 'set v to output volume of (get volume settings)' "
                     f"-e 'set n to v + ({d})' -e 'if n < 0 then set n to 0' -e 'if n > 100 then set n to 100' "
                     "-e 'set volume output volume n'")
        if d > 0:
            lines.append("osascript -e 'set volume without output muted'")
    if mute is not None:
        lines.append("osascript -e 'set volume " + ("with" if mute else "without") + " output muted'")
    lines.append(MAC_READ_VOLUME)
    return "\n".join(lines)


def mac_dark(on: bool | None) -> str:
    """Dark mode on/off through System Events (on None: read only); print DARK=true|false."""
    lines = []
    if on is not None:
        lines.append("osascript -e 'tell application \"System Events\" to tell appearance preferences to set dark mode to "
                     + ("true" if on else "false") + "'")
    lines.append("echo DARK=$(osascript -e 'tell application \"System Events\" to tell appearance preferences to get dark mode')")
    return "\n".join(lines)


def mac_maps(place: str = "", origin: str = "", destination: str = "") -> str:
    """Open Apple Maps on a place or a route (maps:// URL); print OPENED=0 on success."""
    from urllib.parse import quote

    if destination:
        url = "maps://?" + (f"saddr={quote(origin)}&" if origin else "") + f"daddr={quote(destination)}"
    else:
        url = f"maps://?q={quote(place)}"
    return f"open {shlex.quote(url)}; echo OPENED=$?"


def mac_screenshot() -> str:
    """A full-screen screenshot saved where macOS saves them (the screencapture location, else the Desktop), named as
    the system names them; print SHOT=<path> SIZE=<bytes>."""
    return "\n".join([
        'dir=$(defaults read com.apple.screencapture location 2>/dev/null); dir=${dir/#\\~/$HOME}; [ -d "$dir" ] || dir="$HOME/Desktop"',
        'f="$dir/Screenshot $(date \'+%Y-%m-%d at %H.%M.%S\').png"',
        'screencapture -x "$f"',
        'if [ -s "$f" ]; then echo "SHOT=$(printf %s "$f" | sed \'s/ /%20/g\') SIZE=$(stat -f %z "$f")"; else echo SHOT= SIZE=0; fi',
    ])


def mac_reminder_state(name: str) -> str:
    """Whether reminders with this exact name are completed; print DONE=<true,...|> (empty: none by that name)."""
    script = f"tell application \"Reminders\" to get completed of every reminder whose name is {_aq(name)}"
    return f"echo DONE=$(osascript -e {shlex.quote(script)} | tr -d ' ')"


def mac_reminder_find(stems: list[str]) -> str:
    """Names of open reminders containing every stem (Reminders' own store, any list); print NAMES=a|b|..."""
    where = " and ".join(["completed is false", *(f"name contains {_aq(s)}" for s in stems)])
    script = (f"set AppleScript's text item delimiters to \"|\"\n"
              f"tell application \"Reminders\" to return (name of every reminder whose {where}) as text")
    return f"echo NAMES=$(osascript -e {shlex.quote(script)})"


def mac_reminder_complete(name: str) -> str:
    """Mark open reminders with this exact name completed, then print DONE= as ``mac_reminder_state`` does."""
    script = (f"tell application \"Reminders\" to set completed of (every reminder whose name is {_aq(name)} "
              f"and completed is false) to true")
    return f"osascript -e {shlex.quote(script)} >/dev/null; " + mac_reminder_state(name)


def mac_file_exists(folder: str, name: str) -> str:
    """Whether ``folder/name`` exists (folder may start with ~); print EXISTS=yes|no."""
    folder = folder if folder.startswith("/") else "$HOME/" + folder.lstrip("~/")
    return f'if [ -e "{folder}"/{shlex.quote(name)} ]; then echo EXISTS=yes; else echo EXISTS=no; fi'


def mac_app_documents(app: str) -> str:
    """The names of the documents ``app`` has open (nothing when it isn't running; it is never launched); print
    NAMES=a|b|... (read-only)."""
    script = (f"set AppleScript's text item delimiters to \"|\"\n"
              f"if application {_aq(app)} is running then tell application {_aq(app)} to return (name of every document) as text")
    return f"echo NAMES=$(osascript -e {shlex.quote(script)} 2>/dev/null)"


def mac_selection_opener() -> str:
    """The app macOS opens Finder's selected file with (its default for that file type: Music, not QuickTime, opens a
    sound on some Macs); print APP=<name> (read-only: Launch Services is asked, nothing is opened)."""
    script = ('ObjC.import("AppKit"); var s = Application("Finder").selection(); '
              'if (!s.length) { "" } else { var u = $.NSWorkspace.sharedWorkspace.URLForApplicationToOpenURL('
              '$.NSURL.URLWithString(s[0].url())); u.isNil() ? "" : u.lastPathComponent.js.replace(/\\.app$/, "") }')
    return f"echo APP=$(osascript -l JavaScript -e {shlex.quote(script)} 2>/dev/null)"


def mac_now_playing(app: str) -> str:
    """The track a music app has loaded (nothing when it isn't running; it is never launched); print NAMES=<name>
    (read-only)."""
    script = (f"if application {_aq(app)} is running then tell application {_aq(app)} to "
              f"if player state is not stopped then return name of current track")
    return f"echo NAMES=$(osascript -e {shlex.quote(script)} 2>/dev/null)"


# --------------------------------------------------------------------------- Windows (the logged-in session, no admin)

WIN_AUDIO = r"""Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioEndpointVolume { int f(); int g(); int h(); int i(); int SetMasterVolumeLevelScalar(float fLevel, Guid ctx); int j(); int GetMasterVolumeLevelScalar(out float pfLevel); int k(); int l(); int m(); int n(); int SetMute([MarshalAs(UnmanagedType.Bool)] bool bMute, Guid ctx); int GetMute(out bool pbMute); }
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice { int Activate(ref Guid id, int clsCtx, IntPtr p, [MarshalAs(UnmanagedType.IUnknown)] out object o); }
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator { int f(); int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice ep); }
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumeratorComObject { }
public static class TgAudio {
  static IAudioEndpointVolume Vol() { var e = new MMDeviceEnumeratorComObject() as IMMDeviceEnumerator; IMMDevice d; Marshal.ThrowExceptionForHR(e.GetDefaultAudioEndpoint(0, 1, out d)); var id = typeof(IAudioEndpointVolume).GUID; object o; Marshal.ThrowExceptionForHR(d.Activate(ref id, 23, IntPtr.Zero, out o)); return o as IAudioEndpointVolume; }
  public static float Get() { float v; Marshal.ThrowExceptionForHR(Vol().GetMasterVolumeLevelScalar(out v)); return v; }
  public static void Set(float v) { Marshal.ThrowExceptionForHR(Vol().SetMasterVolumeLevelScalar(v, Guid.Empty)); }
  public static bool Muted() { bool m; Marshal.ThrowExceptionForHR(Vol().GetMute(out m)); return m; }
  public static void Mute(bool m) { Marshal.ThrowExceptionForHR(Vol().SetMute(m, Guid.Empty)); }
}
'@
"""


def win_volume(value: int | None = None, delta: int | None = None, mute: bool | None = None) -> str:
    """The default output device's volume set (0-100), changed by ``delta``, or muted (Core Audio, no admin); print VOL=
    and MUTED= (true|false)."""
    lines = [WIN_AUDIO]
    if value is not None:
        v = max(0, min(100, int(round(float(value)))))
        lines.append(f"[TgAudio]::Set({v / 100:.2f})")
        if v > 0:
            lines.append("[TgAudio]::Mute($false)")
    elif delta is not None:
        d = int(round(float(delta)))
        lines.append(f"$n = [math]::Max(0, [math]::Min(100, [math]::Round([TgAudio]::Get() * 100) + ({d}))); [TgAudio]::Set($n / 100)")
        if d > 0:
            lines.append("[TgAudio]::Mute($false)")
    if mute is not None:
        lines.append(f"[TgAudio]::Mute(${'true' if mute else 'false'})")
    lines.append("'VOL=' + [math]::Round([TgAudio]::Get() * 100) + ' MUTED=' + ([TgAudio]::Muted().ToString().ToLower())")
    return "\n".join(lines)


WIN_THEME_KEY = r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"


def win_dark(on: bool | None) -> str:
    """Dark mode for apps and the system (the per-user theme values, then the settings-changed broadcast that makes
    open windows follow); print DARK=true|false (both values dark)."""
    lines = []
    if on is not None:
        light = 0 if on else 1
        lines += [f"Set-ItemProperty -Path '{WIN_THEME_KEY}' -Name AppsUseLightTheme -Value {light} -Type DWord",
                  f"Set-ItemProperty -Path '{WIN_THEME_KEY}' -Name SystemUsesLightTheme -Value {light} -Type DWord",
                  "Add-Type -Namespace TgWin -Name Msg -MemberDefinition '[DllImport(\"user32.dll\", CharSet=CharSet.Auto)] "
                  "public static extern IntPtr SendMessageTimeout(IntPtr h, uint m, UIntPtr w, string l, uint f, uint t, out UIntPtr r);'",
                  "$r = [UIntPtr]::Zero; [void][TgWin.Msg]::SendMessageTimeout([IntPtr]0xffff, 0x1A, [UIntPtr]::Zero, "
                  "'ImmersiveColorSet', 2, 3000, [ref]$r)"]
    lines.append(f"$p = Get-ItemProperty -Path '{WIN_THEME_KEY}'; 'DARK=' + (($p.AppsUseLightTheme -eq 0) -and "
                 "($p.SystemUsesLightTheme -eq 0)).ToString().ToLower()")
    return "\n".join(lines)


def win_screenshot() -> str:
    """A full-screen screenshot saved where Windows saves them (Pictures\\Screenshots), named as Windows names them;
    print SHOT=<path> SIZE=<bytes>."""
    return "\n".join([
        "Add-Type -AssemblyName System.Windows.Forms, System.Drawing",
        "$dir = Join-Path ([Environment]::GetFolderPath('MyPictures')) 'Screenshots'; New-Item -ItemType Directory -Force $dir | Out-Null",
        "$f = Join-Path $dir ('Screenshot ' + (Get-Date -Format 'yyyy-MM-dd HHmmss') + '.png')",
        "$b = [System.Windows.Forms.SystemInformation]::VirtualScreen",
        "$bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height; $g = [System.Drawing.Graphics]::FromImage($bmp)",
        "$g.CopyFromScreen($b.Left, $b.Top, 0, 0, $bmp.Size); $bmp.Save($f, [System.Drawing.Imaging.ImageFormat]::Png); $g.Dispose(); $bmp.Dispose()",
        "if (Test-Path $f) { 'SHOT=' + ($f -replace ' ', '%20') + ' SIZE=' + (Get-Item $f).Length } else { 'SHOT= SIZE=0' }",
    ])


def win_file_exists(folder: str, name: str) -> str:
    """Whether ``folder\\name`` exists; folder is a user folder's listed name (Desktop, Documents...) or a path."""
    known = {"desktop": "Desktop", "documents": "MyDocuments", "pictures": "MyPictures", "music": "MyMusic", "videos": "MyVideos"}
    base = (f"[Environment]::GetFolderPath('{known[folder.casefold()]}')" if folder.casefold() in known
            else "(Join-Path $env:USERPROFILE 'Downloads')" if folder.casefold() == "downloads" else _pq(folder))
    return f"if (Test-Path -LiteralPath (Join-Path ({base}) {_pq(name)})) {{ 'EXISTS=yes' }} else {{ 'EXISTS=no' }}"


def win_app_windows(process: str) -> str:
    """The window titles of a process (notepad, mspaint, ...) in the logged-in session; print NAMES=a|b|... (read-only)."""
    return (f"'NAMES=' + ((Get-Process -Name {_pq(process)} -ErrorAction SilentlyContinue | Where-Object {{ $_.MainWindowTitle }} | "
            "ForEach-Object { $_.MainWindowTitle }) -join '|')")


def win_clipboard() -> str:
    """The clipboard's text in the logged-in session, base64 of its UTF-8 (accents kept); print CLIP64=... (read-only)."""
    return ("$t = Get-Clipboard -Raw -ErrorAction SilentlyContinue; if ($null -eq $t) { $t = '' }; "
            "'CLIP64=' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($t))")


def mac_clipboard() -> str:
    """The clipboard's text, base64 of its UTF-8; print CLIP64=... (read-only)."""
    return "echo CLIP64=$(pbpaste 2>/dev/null | base64 | tr -d '\\n')"


def clip_text(got: dict[str, Any] | None) -> str:
    """The decoded CLIP64 readback ("" when none)."""
    import base64
    raw = str((got or {}).get("CLIP64") or "")
    try:
        return base64.b64decode(raw).decode("utf-8", "replace").strip() if raw else ""
    except ValueError:
        return ""


def readback(out: str) -> dict[str, Any]:
    """The builders' printed values, typed: VOL as int, MUTED/DARK as bool, SIZE as int, SHOT as a path."""
    kv = parse_kv(out)
    got: dict[str, Any] = {}
    for k, v in kv.items():
        if k in ("VOL", "SIZE") and re.fullmatch(r"\d+", v):
            got[k] = int(v)
        elif k in ("MUTED", "DARK"):
            got[k] = v.casefold() == "true"
        elif k == "SHOT":
            got[k] = v.replace("%20", " ")
        else:
            got[k] = v
    return got


__all__ = ["TargetShell", "shell_from_env", "parse_kv", "readback", "mac_volume", "mac_dark", "mac_maps", "mac_screenshot",
           "mac_reminder_state", "mac_reminder_find",
           "mac_reminder_complete", "mac_file_exists", "mac_app_documents", "mac_selection_opener", "mac_now_playing", "win_app_windows", "win_clipboard", "mac_clipboard", "clip_text", "win_volume", "win_dark", "win_screenshot", "win_file_exists"]
