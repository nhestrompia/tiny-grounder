"""Windows UI Automation desktop adapter.

The pywinauto dependency is confined to the live Windows adapter. The action dispatcher itself is
duck-typed and unit-tested on every platform with fakes, so non-Windows tests exercise validation and
pattern-selection logic without importing pywinauto.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import math
import ntpath
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, ClassVar, NoReturn

from grounder.extract.uia import (
    dump_focused_window,
    is_included_uia_node,
    live_uia_elements_by_node_id,
    page_from_tree,
    serialize_uia_element,
    serialize_uia_element_cached,
    serialize_uia_element_lazy,
    shallow_current_uia_element,
    shallow_uia_element,
    uia_element_node_id,
)
from grounder.extract.explorer_identity import NameInventory, RowIndex, identities, normalize, row_signature
from grounder.records import Element, Page
from grounder_tool.server.adapter import AdapterError, DesktopAdapter
from grounder_tool.server.desktop import (
    coordinate_target,
    enforce_coordinate_safety,
    enforce_desktop_safety,
    frame_screen_point,
    resolve_declared_app,
)
from grounder_tool.server.safety import CreatedDocumentRegistry, SafetyPolicy
from grounder_tool.server.visual import load_window_png, ocr_lines_in_frame_units
from grounder_tool.server.waits import wait_until

# Windows OCR through the WinRT OcrEngine in inbox PowerShell: zero-install, hardware-accelerated,
# and the same engine the OS uses for its own text extraction. The async-await incantation is the
# standard System.Runtime.WindowsRuntime AsTask bridge — PowerShell cannot await WinRT IAsyncOperation
# directly. Output is one JSON document with line text and image-pixel bounding boxes.
UIA_OCR_POWERSHELL = r"""
param([Parameter(Mandatory=$true)][string]$Path, [Parameter(Mandatory=$true)][string]$OutPath)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime | Out-Null
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.FileAccessMode,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine,Windows.Media.Ocr,ContentType=WindowsRuntime] | Out-Null
$methods = [System.WindowsRuntimeSystemExtensions].GetMethods()
$asTask = ($methods | Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 })[0]
function Await-Op($op, $resultType) {
    $generic = $asTask.MakeGenericMethod($resultType)
    $task = $generic.Invoke($null, @($op))
    $task.Wait()
    return $task.Result
}
$file = Await-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Path)) ([Windows.Storage.StorageFile])
$stream = Await-Op ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await-Op ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { throw 'no OCR engine available for the user profile languages' }
$result = Await-Op ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$lines = @()
foreach ($line in $result.Lines) {
    $text = $line.Text
    $minX = [double]::MaxValue; $minY = [double]::MaxValue; $maxX = 0.0; $maxY = 0.0
    foreach ($word in $line.Words) {
        $r = $word.BoundingRect
        if ($r.X -lt $minX) { $minX = $r.X }
        if ($r.Y -lt $minY) { $minY = $r.Y }
        if (($r.X + $r.Width) -gt $maxX) { $maxX = $r.X + $r.Width }
        if (($r.Y + $r.Height) -gt $maxY) { $maxY = $r.Y + $r.Height }
    }
    if ($minX -lt [double]::MaxValue) {
        $lines += @{ text = $text; box = @([double]$minX, [double]$minY, [double]($maxX - $minX), [double]($maxY - $minY)) }
    }
}
$json = @{ lines = @($lines) } | ConvertTo-Json -Depth 4 -Compress
if ($null -eq $json) { $json = '{"lines":[]}' }
[System.IO.File]::WriteAllText($OutPath, $json, (New-Object System.Text.UTF8Encoding($false)))
"""

def _capture_is_uniform(png: bytes) -> bool:
    """A GPU-composited or protected window captures as one flat color; a uniform capture means no
    text will ever read out of it, however often the engine retries."""
    try:
        from io import BytesIO

        from PIL import Image

        with Image.open(BytesIO(png)) as image:
            gray = image.convert("L").resize((64, 64))
            extrema = gray.getextrema()
        return bool(extrema) and (extrema[1] - extrema[0]) <= 4
    except Exception:
        return False


def _upscale_png(png: bytes, factor: float) -> bytes | None:
    """Small UI text sits under the OCR engine's legibility floor at native pixels; one Lanczos
    upscale is cheap and rescues borderline sizes. Returns None when the image cannot be decoded."""
    try:
        from io import BytesIO

        from PIL import Image

        with Image.open(BytesIO(png)) as image:
            rgb = image.convert("RGB")
            scaled = rgb.resize((max(1, int(rgb.width * factor)), max(1, int(rgb.height * factor))), Image.Resampling.LANCZOS)
            out = BytesIO()
            scaled.save(out, format="PNG")
            return out.getvalue()
    except Exception:
        return None


def _run_winrt_ocr(png: bytes) -> dict[str, Any]:
    """One PowerShell WinRT OCR pass over in-memory image bytes; errors raise AdapterError."""
    fd, ocr_path = tempfile.mkstemp(suffix=".png", prefix="grounder-ocr-")
    script_path = None
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(png)
        sfd, script_path = tempfile.mkstemp(suffix=".ps1", prefix="grounder-ocr-")
        with os.fdopen(sfd, "w", encoding="utf-8") as handle:
            handle.write(UIA_OCR_POWERSHELL)
        ofd, json_path = tempfile.mkstemp(suffix=".json", prefix="grounder-ocr-")
        os.close(ofd)
        try:
            os.unlink(json_path)  # the helper creates it atomically; an absent file means failure
            try:
                proc = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script_path, "-Path", ocr_path, "-OutPath", json_path],
                    capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=25,
                )
            except subprocess.TimeoutExpired as exc:
                raise AdapterError("timeout", "the WinRT OCR helper did not finish within 25s") from exc
            if proc.returncode != 0:
                raise AdapterError("action_failed", f"WinRT OCR failed: {(proc.stderr or proc.stdout).strip()[:300] or proc.returncode}")
            # The JSON travels by UTF-8 file, not stdout: PowerShell console pipes re-encode and
            # line-wrap long output, which corrupted roughly one OCR call in six when read here.
            try:
                with open(json_path, "r", encoding="utf-8-sig") as handle:
                    payload = json.loads(handle.read() or "{}")
            except (OSError, json.JSONDecodeError) as exc:
                raise AdapterError("action_failed", "the WinRT OCR helper returned malformed output") from exc
            if not isinstance(payload, dict):
                payload = {}
            lines = payload.get("lines")
            if isinstance(lines, dict):
                # PowerShell serializes a one-element array as the bare element.
                lines = [lines]
            if not isinstance(lines, list):
                lines = []
            payload["lines"] = [line for line in lines if isinstance(line, dict)]
            return payload
        finally:
            try:
                os.unlink(json_path)
            except OSError:
                pass
    finally:
        for path in (ocr_path, script_path):
            if path is None:
                continue
            try:
                os.unlink(path)
            except OSError:
                pass


UIA_CAPABILITIES: dict[str, bool] = {
    "surfaces": True,
    "open_app": True,
    "open_document": True,
    "open_window": True,
    "open_menu": True,
    "open_surface": True,
    "extract": True,
    "screenshot": True,
    "ocr": True,
    "click": True,
    "type": True,
    "select_option": True,
    "set_checked": True,
    "select": True,
    "expand": True,
    "menu": True,
    "context_menu": True,
    "focus": True,
    "key": True,
    "back": False,
    "scroll": True,
    "click_at": False,
    "drag": True,
    "replace_text": True,
    "read_text": True,
    "rename": True,
    "new_folder": True,
    "select_files": True,
    "move_files": True,
    "copy_files": True,
    "wait": True,
    "modal_ownership": False,
    "window_switch": True,
    "crop_bounds": True,
}

UIA_SURFACE_POLL_INTERVAL_SECONDS = 0.05

UWP_FRAME_EXE_NAMES = {"applicationframehost.exe"}
UWP_FRAME_CLASS_NAMES = {"applicationframewindow"}
UWP_CORE_CLASS_NAMES = {"windows.ui.core.corewindow"}
UIA_SURFACE_REPLACEMENT_OVERLAP_SECONDS = 2.5
UIA_SURFACE_REPLACEMENT_WAIT_SECONDS = 0.75
UIA_SURFACE_METADATA_RETENTION_SECONDS = 15.0

UIA_CAPABILITY_NOTES: dict[str, str] = {
    "click_at": "coordinate input is gated behind the allow_desktop_click_at safety policy",
    "modal_ownership": "UIA modal ownership is not normalised yet",
}

UIA_PUNCTUATION_KEYS = set(",./;'[]-`=") | {"\\"}
UIA_KEY_MODIFIERS = {
    "CTRL": "^",
    "CONTROL": "^",
    "CONTROLORMETA": "^",
    "ALT": "%",
    "OPTION": "%",
    "SHIFT": "+",
}

UIA_NAMED_KEYS = {
    "ENTER": "{ENTER}",
    "RETURN": "{ENTER}",
    "TAB": "{TAB}",
    "ESC": "{ESC}",
    "ESCAPE": "{ESC}",
    "SPACE": "{SPACE}",
    "BACKSPACE": "{BACKSPACE}",
    "DELETE": "{DELETE}",
    "DEL": "{DELETE}",
    "INSERT": "{INSERT}",
    "HOME": "{HOME}",
    "END": "{END}",
    "PGUP": "{PGUP}",
    "PGDN": "{PGDN}",
    "PAGEUP": "{PGUP}",
    "PAGEDOWN": "{PGDN}",
    "UP": "{UP}",
    "DOWN": "{DOWN}",
    "LEFT": "{LEFT}",
    "RIGHT": "{RIGHT}",
    **{f"F{index}": f"{{F{index}}}" for index in range(1, 13)},
}


UIA_WIN_KEY_TOKENS = {"WIN", "WINDOWS", "LWIN", "META", "SUPER"}
UIA_MAC_COMMAND_TOKENS = {"CMD", "COMMAND"}
# Windows-key chords that only open shell UI a user reaches by clicking the taskbar. The value names the
# surface so receipts and refusals can say what each chord does. Anything that locks, signs out, opens
# the power menu or the Run dialog (an arbitrary program launcher) stays refused.
UIA_SHELL_CHORDS: dict[str, str] = {
    "WIN": "Start",
    "WIN+E": "File Explorer",
    "WIN+I": "Settings",
    "WIN+S": "Search",
    "WIN+D": "show desktop",
    "WIN+A": "quick settings",
    "WIN+N": "notifications",
}
UIA_SHELL_CHORDS_OPENING_WINDOWS = {"WIN+E", "WIN+I"}
UIA_SHELL_CHORD_ALTERNATIVES = (
    "use WIN+E to open File Explorer, WIN+I for Settings, WIN+S for Search, WIN or CTRL+ESC for Start, "
    "WIN+D for the desktop, or the Taskbar surface"
)
UIA_WIN_KEY_SEQUENCE = "{VK_LWIN}"


def uia_shell_chord(chord: Any) -> str | None:
    """The canonical allowed Windows-key chord ("WIN", "WIN+E", ...) a key chord names, else None.

    Ctrl+Esc is the keyboard alias of the Windows key and canonicalises to "WIN". Refused or malformed
    chords also return None; uia_key_sequence is the authority that explains a refusal."""
    tokens = [token.strip().upper() for token in str(chord or "").split("+")]
    if not tokens or any(not token for token in tokens):
        return None
    if len(tokens) == 2 and tokens[0] in {"CTRL", "CONTROL", "CONTROLORMETA"} and tokens[1] in {"ESC", "ESCAPE"}:
        return "WIN"
    if not any(token in UIA_WIN_KEY_TOKENS for token in tokens):
        return None
    rest = [token for token in tokens if token not in UIA_WIN_KEY_TOKENS]
    if len(tokens) - len(rest) != 1 or tokens[0] not in UIA_WIN_KEY_TOKENS:
        return None
    canonical = "+".join(["WIN", *rest])
    return canonical if canonical in UIA_SHELL_CHORDS else None


def _uia_shell_chord_sequence(canonical: str) -> str:
    if canonical == "WIN":
        return UIA_WIN_KEY_SEQUENCE
    letter = canonical.split("+", 1)[1].lower()
    return "{VK_LWIN down}" + letter + "{VK_LWIN up}"


def uia_key_strokes(chord: Any) -> list[str]:
    """Split a key chord into its strokes: whitespace separates strokes, '+' (with optional spaces
    around it) joins one stroke's keys. A lone space is the space key, one stroke."""
    text = str(chord or "")
    if not text.strip():
        return [text]
    joined = re.sub(r"\s*\+\s*", "+", text.strip())
    return joined.split()


def uia_key_sequence(chord: str) -> str:
    """Translate one key chord into a pywinauto type_keys sequence, refusing focus-global input.

    Modifiers map to pywinauto's ^/%/+ prefixes; literals are single ASCII letters/digits or explicitly
    named keys. The Windows key is generated only for the shell chords in UIA_SHELL_CHORDS (Ctrl+Esc is
    its alias); Win+L/X/R and every other Windows-key chord, Alt+Tab, Alt+Escape and Ctrl+Alt+Delete are
    refused with the allowed alternatives named.

    A space-separated sequence of chords ("CTRL+K CTRL+S") is a multi-stroke shortcut: each stroke is
    validated by the same rules and the strokes are sent in order as one key action. Shell chords stay
    single-stroke.
    """
    strokes = uia_key_strokes(chord)
    if len(strokes) > 1:
        if len(strokes) > 4:
            raise AdapterError("invalid_argument", f"key sequence {chord!r} has more than 4 strokes")
        sequences = []
        for stroke in strokes:
            if uia_shell_chord(stroke) is not None:
                raise AdapterError("invalid_argument", f"shell chord {stroke!r} cannot be part of a multi-stroke sequence; send it alone")
            sequences.append(uia_key_sequence(stroke))
        return "".join(sequences)
    tokens = [token.strip().upper() for token in str(chord or "").split("+")]
    if not tokens or any(not token for token in tokens):
        raise AdapterError("invalid_argument", f"malformed key chord {chord!r}")
    shell = uia_shell_chord(chord)
    if shell is not None:
        return _uia_shell_chord_sequence(shell)
    if any(token in UIA_WIN_KEY_TOKENS for token in tokens):
        shown = "+".join("WIN" if token in UIA_WIN_KEY_TOKENS else token for token in tokens)
        reason = {
            "WIN+L": "locks the session",
            "WIN+X": "opens the power-user and shut-down menu",
            "WIN+R": "opens the Run dialog, which launches arbitrary programs",
        }.get(shown, "is not an allowed Windows-key chord")
        raise AdapterError("invalid_argument", f"{shown} {reason} and is refused; {UIA_SHELL_CHORD_ALTERNATIVES}")
    if any(token in UIA_MAC_COMMAND_TOKENS for token in tokens):
        raise AdapterError(
            "invalid_argument",
            f"CMD is a macOS modifier; on Windows use CTRL for app shortcuts (CTRL+S, CTRL+C); for shell UI {UIA_SHELL_CHORD_ALTERNATIVES}",
        )
    modifiers: list[str] = []
    seen_modifiers: set[str] = set()
    key_parts: list[str] = []
    for token in tokens:
        if token in UIA_KEY_MODIFIERS:
            if key_parts:
                raise AdapterError("invalid_argument", f"modifier {token!r} must precede the key in {chord!r}")
            canonical = UIA_KEY_MODIFIERS[token]
            if canonical in seen_modifiers:
                raise AdapterError("invalid_argument", f"duplicate modifier in key chord {chord!r}")
            seen_modifiers.add(canonical)
            modifiers.append(canonical)
            continue
        if len(token) == 1 and token.isascii() and token.isalnum():
            key_parts.append(token.lower())
        elif len(token) == 1 and token in UIA_PUNCTUATION_KEYS:
            # Punctuation keys (Ctrl+, or Ctrl+. are real application shortcuts, and zoom chords end in
            # '-'/'=') type as bare literals; type_keys control characters stay unsupported because a
            # bare '+', '^', '%', '~', '(', ')' or brace would be read as syntax instead of a keypress.
            key_parts.append(token)
        elif token in UIA_NAMED_KEYS:
            key_parts.append(UIA_NAMED_KEYS[token])
        else:
            raise AdapterError("invalid_argument", f"unsupported key token {token!r} in chord {chord!r}")
    if len(key_parts) != 1:
        raise AdapterError("invalid_argument", f"key chord {chord!r} must end in exactly one key")
    key = key_parts[0]
    if "%" in seen_modifiers and key in {"{TAB}", "{ESC}"}:
        raise AdapterError(
            "invalid_argument",
            "Alt+Tab and Alt+Escape switch global focus and are refused; open a listed window by its title "
            f"or surface id, or {UIA_SHELL_CHORD_ALTERNATIVES}",
        )
    if "^" in seen_modifiers and key == "{ESC}":
        raise AdapterError("invalid_argument", f"Ctrl+Esc with other modifiers is refused; {UIA_SHELL_CHORD_ALTERNATIVES}")
    if "^" in seen_modifiers and "%" in seen_modifiers and key == "{DELETE}":
        raise AdapterError("invalid_argument", "Ctrl+Alt+Delete opens the secure sign-out screen and is refused")
    return "".join(modifiers) + key


# Shell surfaces `open` resolves before treating a name as an executable on PATH. Deliberately small and
# fixed: OS shell surfaces and the user's known folders, never Start-menu or AppsFolder app launching.
UIA_SHELL_APP_TARGETS: dict[str, dict[str, Any]] = {
    "settings": {"startfile": "ms-settings:", "label": "Settings"},
    "windows settings": {"startfile": "ms-settings:", "label": "Settings"},
    "file explorer": {"argv": ["explorer.exe"], "label": "File Explorer"},
    "windows explorer": {"argv": ["explorer.exe"], "label": "File Explorer"},
    "explorer": {"argv": ["explorer.exe"], "label": "File Explorer"},
}
# name -> (KNOWNFOLDERID, shell: fallback name)
UIA_KNOWN_FOLDERS: dict[str, tuple[str, str]] = {
    "documents": ("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}", "shell:Personal"),
    "downloads": ("{374DE290-123F-4565-9164-39C4925E467B}", "shell:Downloads"),
    "desktop": ("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}", "shell:Desktop"),
    "pictures": ("{33E28130-4E1E-4676-835A-98395C3BC3BB}", "shell:My Pictures"),
    "music": ("{4BD8D571-6D19-48D3-BE97-422220080E43}", "shell:My Music"),
    "videos": ("{18989B1D-99B5-455B-841C-AB7C74E4DDFC}", "shell:My Video"),
}
UIA_OPEN_TARGET_HINT = (
    "open takes a program on PATH (notepad), Settings, File Explorer, a known folder "
    "(Documents, Downloads, Desktop, Pictures, Music, Videos) or a listed window title"
)


def _known_folder_path(folder_id: str) -> str | None:
    """SHGetKnownFolderPath for one KNOWNFOLDERID; None off-Windows or on failure."""
    try:
        import ctypes
        import uuid

        guid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(folder_id).bytes_le)
        path = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(path)) != 0:
            return None
        try:
            return str(path.value or "") or None
        finally:
            ctypes.windll.ole32.CoTaskMemFree(path)
    except Exception:
        return None


def uia_shell_launch(kind: str, target: Any, *, known_folder_path: Any = None) -> dict[str, Any] | None:
    """The launch plan for an OS shell surface or known folder `target` names, else None.

    Returns {"argv": [...]} for subprocess.Popen or {"startfile": uri} for os.startfile, plus "label".
    App names resolve Settings and File Explorer; app and document names both resolve the user's known
    folders, which open in File Explorer at their real (possibly redirected) path.
    """
    if kind not in {"app", "document"}:
        return None
    name = " ".join(str(target or "").casefold().split())
    if not name:
        return None
    if kind == "app" and name in UIA_SHELL_APP_TARGETS:
        plan = UIA_SHELL_APP_TARGETS[name]
        return {key: (list(value) if isinstance(value, list) else value) for key, value in plan.items()}
    folder = UIA_KNOWN_FOLDERS.get(name)
    if folder is None:
        return None
    folder_id, shell_name = folder
    resolve = known_folder_path or _known_folder_path
    path = resolve(folder_id) or shell_name
    return {"argv": ["explorer.exe", str(path)], "label": name.capitalize()}


def uia_open_failure_detail(target: Any, exc: BaseException) -> str:
    return f"could not launch {str(target)!r}: {exc}; {UIA_OPEN_TARGET_HINT}"


UIA_SHELL_WINDOW_CLASSES = {"progman", "workerw", "shell_traywnd", "shell_secondarytraywnd"}


def uia_refuse_shell_window_chord(sequence: str, class_name: str) -> None:
    """Alt+F4 on the desktop or taskbar opens the Shut Down Windows dialog; refuse it there."""
    if sequence.upper() == "%{F4}" and str(class_name or "").casefold() in UIA_SHELL_WINDOW_CLASSES:
        raise AdapterError(
            "invalid_argument",
            "Alt+F4 on the desktop or taskbar opens the shut-down dialog and is refused; close app windows on their own surface",
        )


def foreground_window_handle() -> int | None:
    """The current Win32 foreground window handle, isolated for tests to patch."""
    try:
        import win32gui

        return int(win32gui.GetForegroundWindow())
    except Exception:
        return None


def window_from_point_ancestor(point: tuple[int, int]) -> int | None:
    """The GA_ROOT ancestor of whatever window covers one screen point, isolated for tests to patch."""
    try:
        import win32gui

        return int(win32gui.GetAncestor(win32gui.WindowFromPoint(point), 2))
    except Exception:
        return None


def _pattern(control: Any, name: str) -> Any:
    try:
        return getattr(control, name)
    except Exception as exc:
        raise AdapterError("not_actionable", f"the target does not expose UIA pattern {name.removeprefix('iface_')}") from exc


def _numeric(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _toggle_state(control: Any) -> int | None:
    try:
        return int(control.iface_toggle.CurrentToggleState)
    except Exception:
        return None


def _selected_state(control: Any) -> bool | None:
    try:
        return bool(control.iface_selection_item.CurrentIsSelected)
    except Exception:
        return None


def _is_uia_timeout(exc: BaseException) -> bool:
    text = str(exc).casefold()
    return "-2146233083" in text or "0x80131505" in text or "timed out" in text or "timeout" in text


def _control_is_alive(control: Any) -> bool:
    try:
        element = getattr(getattr(control, "element_info", None), "element", None)
        if element is not None:
            element.CurrentControlType
            return True
        control.rectangle()
        return True
    except Exception:
        return False


def _modal_or_transition_for_window(window: Any) -> bool:
    """Whether a same-process foreground/owned dialog appeared after a provider-side Invoke timeout."""
    owner = _window_handle(window)
    if owner is None:
        return False
    try:
        import win32gui
        import win32process

        pid = int(win32process.GetWindowThreadProcessId(owner)[1])
        foreground = win32gui.GetForegroundWindow()
        if foreground and foreground != owner:
            try:
                if int(win32process.GetWindowThreadProcessId(foreground)[1]) == pid:
                    return True
            except Exception:
                pass
        matches: list[int] = []

        def enum_proc(hwnd: int, extra: list[int]) -> bool:
            try:
                if hwnd != owner and win32gui.IsWindowVisible(hwnd) and int(win32gui.GetWindow(hwnd, 4)) == owner:
                    extra.append(hwnd)
            except Exception:
                pass
            return True

        win32gui.EnumWindows(enum_proc, matches)
        return bool(matches)
    except Exception:
        foreground = foreground_window_handle()
        return bool(foreground and foreground != owner)


# Ops whose handler can open a modal confirmation (Folder Options' "Warning", "Replace file?").
UIA_MODAL_TOLERANT_OPS = frozenset({"click", "set_checked", "select", "select_option", "expand", "toggle", "check"})
_COM_ERROR_DETAIL_RE = re.compile(r"^\s*\(\s*-?\d{6,}\s*,")


def _is_com_error(exc: BaseException) -> bool:
    """A COM/UIA provider error (HRESULT tuple), as opposed to an adapter-level refusal."""
    if type(exc).__name__ == "COMError":
        return True
    text = str(getattr(exc, "detail", None) or exc)
    return bool(_COM_ERROR_DETAIL_RE.match(text))


def _process_window_handles(window: Any) -> set[int] | None:
    """Visible top-level windows of the target window's process (None when unknowable)."""
    owner = _window_handle(window)
    if owner is None:
        return None
    try:
        import win32gui
        import win32process

        pid = int(win32process.GetWindowThreadProcessId(owner)[1])
        found: list[int] = []

        def enum_proc(hwnd: int, extra: list[int]) -> bool:
            try:
                if win32gui.IsWindowVisible(hwnd) and int(win32process.GetWindowThreadProcessId(hwnd)[1]) == pid:
                    extra.append(int(hwnd))
            except Exception:
                pass
            return True

        win32gui.EnumWindows(enum_proc, found)
        return set(found)
    except Exception:
        return None


def _modal_opened_during_com_error(window: Any, before: set[int] | None, exc: BaseException, op: str) -> dict[str, Any] | None:
    """Treat a provider COM error as a dispatched action when the action raised a modal dialog.

    A pattern call whose handler opens a modal (a confirmation "Warning") commonly fails on the
    provider side — the element turns disabled under the modal — after the action already took
    effect. Report it as dispatched; the receipt names the new dialog so the next step answers it.
    """
    if before is None or not _is_com_error(exc):
        return None
    deadline = time.monotonic() + 0.6
    while True:
        after = _process_window_handles(window)
        opened = sorted((after or set()) - before)
        if opened:
            title = ""
            try:
                import win32gui

                title = str(win32gui.GetWindowText(opened[-1]) or "")
            except Exception:
                pass
            return {
                "method": f"{op} (provider error while a dialog opened)",
                "dispatched": True,
                "dialog_opened": title or "dialog",
            }
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.1)


def _guarded_provider_call(window: Any, control: Any, method: str, call: Any) -> dict[str, Any]:
    """Run one synchronous UIA pattern call without letting a blocking provider wedge the session.

    UIA providers commonly implement modal-opening or refresh-triggering actions synchronously: the
    action starts, then the COM call remains until the modal closes or the provider settles (or COM
    reports a timeout). The invocation itself is still dispatched, so cap the synchronous wait and
    treat a still-running provider call as asynchronous input rather than freezing every subsequent
    extraction and remediation step. The worker is disposable: in the multithreaded apartment its
    COM calls execute on its own thread, so abandoning it strands nothing else.
    """
    outcome: dict[str, Any] = {}
    finished = threading.Event()

    def worker() -> None:
        try:
            try:
                import pythoncom

                pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
            except Exception:
                pass
            call()
            outcome["ok"] = True
        except Exception as exc:  # propagated in the controlling thread below
            outcome["error"] = exc
        finally:
            try:
                import pythoncom

                pythoncom.CoUninitialize()
            except Exception:
                pass
            finished.set()

    thread = threading.Thread(target=worker, name="grounder-uia-provider-call", daemon=True)
    thread.start()
    if finished.wait(0.75):
        error = outcome.get("error")
        if error is None:
            return {"method": method}
        if _is_uia_timeout(error) and (_modal_or_transition_for_window(window) or not _control_is_alive(control)):
            return {"method": method, "timeout_tolerated": True}
        raise error
    return {"method": method, "async": True}


def _invoke_control(window: Any, control: Any) -> dict[str, Any]:
    """Invoke a control through the guarded provider-call path (modal-proof by construction)."""
    iface = _pattern(control, "iface_invoke")
    return _guarded_provider_call(window, control, "Invoke", iface.Invoke)


def _popup_window_class(name: str) -> bool:
    """Win32 menu popups (#32768) and Qt popup/menu top-levels. Matches the extraction-side grafting."""
    return name == "#32768" or "QWindowMenu" in name or "QWindowPopup" in name or "QPopupMenu" in name


def _window_combo_values(window: Any) -> dict[str, str]:
    """label -> displayed value for every combobox in the window; cheap UIA reads used to verify
    that a popup option select actually committed somewhere."""
    values: dict[str, str] = {}
    try:
        for combo in window.descendants(control_type="ComboBox"):
            try:
                label = str(combo.window_text() or getattr(combo.element_info, "name", "") or "")
            except Exception:
                label = ""
            try:
                value = str(combo.iface_value.CurrentValue or "")
            except Exception:
                try:
                    value = str(combo.window_text() or "")
                except Exception:
                    value = ""
            values[label or f"combo-{len(values)}"] = value
    except Exception:
        pass
    return values


# XAML popups (Windows 11 context menus, command-bar flyouts) are hosted in their own top-level
# windows; class names differ between system XAML and WinUI, and the shell titles them "PopupHost".
UIA_XAML_POPUP_CLASS_MARKERS = ("popupwindowsitebridge", "xaml_windowedpopupclass", "popuphost")


def uia_is_popup_window(class_name: Any, title: Any = "") -> bool:
    """Whether a top-level window is a transient menu/flyout popup rather than an application window."""
    name = str(class_name or "")
    if _popup_window_class(name):
        return True
    folded = name.casefold()
    if any(marker in folded for marker in UIA_XAML_POPUP_CLASS_MARKERS):
        return True
    return " ".join(str(title or "").split()).casefold() == "popuphost"


def _control_lives_in_popup(control: Any) -> bool:
    """Whether the control's top-level window is a menu/combo/flyout popup.

    Activating the owning application window before input — correct for ordinary controls — is
    exactly what dismisses an open popup: the click then lands where the menu used to be and the
    selection never commits (Qt comboboxes being the measured case).
    """
    try:
        top = control.top_level_parent()
        try:
            title = top.window_text()
        except Exception:
            title = ""
        return uia_is_popup_window(str(top.class_name() or ""), title)
    except Exception:
        return False


def _foreground_owned_popup(window: Any) -> tuple[int, tuple[int, int, int, int]] | None:
    """The foreground popup window of the target window's process, with its screen rectangle.

    While such a popup is open it holds foreground on purpose. Activating the owning window — the
    usual pre-input step — dismisses it, so input meant for the popup must be sent without it.
    """
    owner = _window_handle(window)
    if owner is None:
        return None
    try:
        import win32gui
        import win32process

        foreground = int(win32gui.GetForegroundWindow() or 0)
        if not foreground or foreground == owner:
            return None
        if int(win32process.GetWindowThreadProcessId(foreground)[1]) != int(win32process.GetWindowThreadProcessId(owner)[1]):
            return None
        if not uia_is_popup_window(win32gui.GetClassName(foreground), win32gui.GetWindowText(foreground)):
            return None
        left, top, right, bottom = (int(value) for value in win32gui.GetWindowRect(foreground))
        return foreground, (left, top, right, bottom)
    except Exception:
        return None


def uia_owned_modal_handle(owner: int, foreground: int, facts: Any) -> int | None:
    """The foreground dialog that the owner window is waiting on, from plain Win32 facts.

    facts exposes pid(hwnd), owner_of(hwnd), enabled(hwnd), visible(hwnd), class_name(hwnd) and
    title(hwnd). A dialog qualifies when it holds foreground, is visible, is not a popup menu, the
    window is disabled (the modal state), and the dialog is owned by the window or shares its process.
    A modeless owned window (the owner stays enabled) does not qualify.
    """
    if not owner or not foreground or foreground == owner:
        return None
    try:
        if not facts.visible(foreground) or facts.enabled(owner):
            return None
        if uia_is_popup_window(facts.class_name(foreground), facts.title(foreground)):
            return None
        if int(facts.owner_of(foreground) or 0) == int(owner) or int(facts.pid(foreground)) == int(facts.pid(owner)):
            return int(foreground)
    except Exception:
        return None
    return None


class _Win32WindowFacts:
    def __init__(self) -> None:
        import win32gui
        import win32process

        self._gui, self._process = win32gui, win32process

    def pid(self, hwnd: int) -> int:
        return int(self._process.GetWindowThreadProcessId(hwnd)[1])

    def owner_of(self, hwnd: int) -> int:
        return int(self._gui.GetWindow(hwnd, 4) or 0)  # GW_OWNER

    def enabled(self, hwnd: int) -> bool:
        return bool(self._gui.IsWindowEnabled(hwnd))

    def visible(self, hwnd: int) -> bool:
        return bool(self._gui.IsWindowVisible(hwnd))

    def class_name(self, hwnd: int) -> str:
        return str(self._gui.GetClassName(hwnd) or "")

    def title(self, hwnd: int) -> str:
        return str(self._gui.GetWindowText(hwnd) or "")


def _foreground_owned_modal(window: Any) -> tuple[int, str] | None:
    """(handle, title) of the dialog this window is blocked on while it holds foreground, if any."""
    owner = _window_handle(window)
    foreground = foreground_window_handle()
    if owner is None or not foreground:
        return None
    try:
        facts = _Win32WindowFacts()
    except Exception:
        return None
    handle = uia_owned_modal_handle(int(owner), int(foreground), facts)
    if handle is None:
        return None
    try:
        return handle, facts.title(handle)
    except Exception:
        return handle, ""


def _point_in_owned_popup(window: Any, point: tuple[int, int] | None) -> bool:
    """Whether a screen point lies on the target process's open foreground popup."""
    popup = _foreground_owned_popup(window)
    if popup is None:
        return False
    if point is None:
        return True
    left, top, right, bottom = popup[1]
    return left <= int(point[0]) < right and top <= int(point[1]) < bottom


def _mouse_click_at_point(center: tuple[int, int], *, button: str = "left", clicks: int = 1) -> None:
    """Physical mouse click of the requested flavor at one screen point."""
    from pywinauto import mouse

    if clicks >= 2:
        mouse.double_click(button=button, coords=center)
    elif button == "right":
        mouse.right_click(coords=center)
    elif button == "middle":
        mouse.click(button="middle", coords=center)
    else:
        mouse.click(button="left", coords=center)


def _input_click_control(control: Any, window: Any = None, additive: bool = False, button: str = "left", clicks: int = 1) -> dict[str, Any] | None:
    """Occlusion-guarded physical click for a visible element.

    The reference has already been re-resolved and label-safety checked by the adapter. This is not the
    free-form coordinate escape hatch: the click point is derived from that validated element's own frame.
    Because input lands on whatever is topmost at the point, the owning window is raised first so a
    covered control is not misclicked through another window.
    """
    try:
        rect = control.rectangle()
        if int(rect.right) <= int(rect.left) or int(rect.bottom) <= int(rect.top):
            return None
        center = (int((int(rect.left) + int(rect.right)) / 2), int((int(rect.top) + int(rect.bottom)) / 2))
        if window is not None and not _control_lives_in_popup(control) and not _point_in_owned_popup(window, center):
            try:
                handle = _window_handle(window)
                if not handle or foreground_window_handle() != handle or window_from_point_ancestor(center) != handle:
                    activate_uia_window(window)
            except Exception:
                pass
        if button != "left" or clicks != 1:
            x = int((int(rect.left) + int(rect.right)) / 2)
            y = int((int(rect.top) + int(rect.bottom)) / 2)
            _mouse_click_at_point((x, y), button=button, clicks=clicks)
            flavor = ("double " if clicks >= 2 else "") + (button + " " if button != "left" else "")
            return {"method": f"SendInput element {flavor}click".replace("  ", " ")}
        if additive:
            try:
                control.click_input(pressed="ctrl")
            except TypeError:
                # Older pywinauto without modifier support: hold CTRL around the click manually.
                import pywinauto.keyboard as _kbd
                _kbd.send_keys("{VK_CONTROL down}", pause=0)
                try:
                    control.click_input()
                finally:
                    _kbd.send_keys("{VK_CONTROL up}", pause=0)
        else:
            control.click_input()
        return {"method": "SendInput element ctrl+click" if additive else "SendInput element click"}
    except Exception:
        return None


def _native_window_handle(control: Any) -> int | None:
    try:
        element = getattr(getattr(control, "element_info", None), "element", None)
        value = getattr(element, "CurrentNativeWindowHandle", 0) if element is not None else 0
        return int(value) if value else None
    except Exception:
        return None


def _uia_runtime_id(control: Any) -> tuple[int, ...] | None:
    try:
        element = control.element_info.element
        runtime_id = element.GetRuntimeId()
        return tuple(int(part) for part in runtime_id) if runtime_id else None
    except Exception:
        return None


def _combo_has_keyboard_focus(control: Any, wanted: str | None = None) -> bool:
    """Fail closed unless system focus identifies this combo, its in-place edit child, or its open popup.

    An open Qt popup takes keyboard focus into its own top-level list window. That window counts only
    when it is owned by the combo's process and lists the wanted option, so another combo's popup
    (for example a language list) never receives the keys.
    """
    try:
        from grounder_tool.server.uia_focus import focused_uia_readback

        focused = focused_uia_readback()
    except Exception:
        return False
    if not isinstance(focused, dict):
        return False
    if wanted and focused.get("_top_handle"):
        item = _owned_option_popup_item(control, wanted)
        if item is not None:
            try:
                popup_handle = int(getattr(item.top_level_parent(), "handle", 0) or 0)
            except Exception:
                popup_handle = 0
            if popup_handle and focused.get("_top_handle") == popup_handle:
                return True
    target_runtime_id = _uia_runtime_id(control)
    if target_runtime_id is not None and focused.get("_runtime_id") == target_runtime_id:
        return True
    try:
        target_rect = control.rectangle()
        bounds = [int(target_rect.left), int(target_rect.top), int(target_rect.right), int(target_rect.bottom)]
    except Exception:
        bounds = []
    target_handle = _native_window_handle(control)
    focus_handle = focused.get("_handle")
    try:
        top_handle = _window_handle(control.top_level_parent())
    except Exception:
        top_handle = None
    same_top = bool(top_handle and focused.get("_top_handle") == top_handle)
    role = str(focused.get("role") or "").casefold().replace(" ", "")
    same_named_combo = (
        role in {"combobox", "combo"}
        and " ".join(str(focused.get("name") or "").split()).casefold()
        == " ".join(str(control.window_text() or getattr(control.element_info, "name", "")).split()).casefold()
    )
    if same_top and target_handle and focus_handle == target_handle and same_named_combo:
        return True
    if same_top and role in {"edit", "textbox"} and len(bounds) == 4:
        rect = focused.get("_rect")
        if isinstance(rect, (list, tuple)) and len(rect) == 4:
            try:
                left, top, right, bottom = (int(value) for value in rect)
                if bounds[0] <= left <= right <= bounds[2] and bounds[1] <= top <= bottom <= bounds[3]:
                    return True
            except (TypeError, ValueError):
                pass
    return False


def _send_message_timeout(hwnd: int, message: int, wparam: int, lparam: int, timeout_ms: int) -> bool:
    """Isolated Win32 SendMessageTimeout call; tests patch this rather than exposing a Windows dependency."""
    import ctypes

    result = ctypes.c_ulong()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    # No SMTO_ABORTIFHUNG: a modal click handler legitimately remains busy after dispatching the click.
    sent = user32.SendMessageTimeoutW(int(hwnd), int(message), int(wparam), int(lparam), 0, int(timeout_ms), ctypes.byref(result))
    return bool(sent) or ctypes.get_last_error() == 1460  # ERROR_TIMEOUT means the receiver is still executing the click.


def _native_button_click(control: Any) -> dict[str, Any] | None:
    """Asynchronously activate an HWND-backed button with BM_CLICK.

    Unlike a synchronous UIA Invoke provider call, a window-message click returns to the normal message
    loop before a click handler opens a modal dialog. A timeout therefore still means the click was
    delivered; the mandatory post-action extraction supplies the outcome evidence.
    """
    hwnd = _native_window_handle(control)
    if hwnd is None:
        return None
    try:
        if not _send_message_timeout(hwnd, 0x00F5, 0, 0, 180):  # BM_CLICK
            return None
        return {"method": "BM_CLICK", "windowed": True}
    except Exception:
        return None


def _menu_label(text: Any) -> str:
    """Canonical visible menu-item label: mnemonics, ellipsis and accelerators are display details."""
    value = str(text or "").split("\t", 1)[0]
    value = value.replace("&", "").rstrip().rstrip(".…").rstrip()
    return " ".join(value.split()).casefold()


def _menu_items(window: Any) -> list[Any]:
    try:
        items = list(window.descendants(control_type="MenuItem"))
    except Exception:
        items = []
    if items:
        return items
    try:
        return [
            item for item in window.descendants()
            if _control_type_name(item) == "menuitem"
            or str(getattr(getattr(item, "element_info", None), "class_name", "")).casefold() == "menuitem"
        ]
    except Exception:
        return []


def _find_menu_item(window: Any, label: str, timeout: float = 0.8) -> Any | None:
    wanted = _menu_label(label)
    deadline = time.monotonic() + timeout
    while True:
        for item in _menu_items(window):
            try:
                if _menu_label(item.window_text() or getattr(item.element_info, "name", "")) == wanted:
                    return item
            except Exception:
                continue
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.04)


def _activate_leaf_menu_item(window: Any, item: Any) -> dict[str, Any]:
    """Activate the final menu item without letting a modal-opening handler wedge the automation thread.

    A synchronous UIA Invoke on a menu item whose handler opens a modal dialog does not return until the
    dialog closes, and because the Invoke is marshalled into the worker's COM apartment every later use of
    those cached proxies blocks behind it. Menus are topmost while open, so a physical click at the item's
    own frame is not occlusion-sensitive here and returns to the message loop immediately; Invoke remains
    only as the fallback for items without a usable frame.
    """
    try:
        rect = item.rectangle()
        if int(rect.right) > int(rect.left) and int(rect.bottom) > int(rect.top):
            from pywinauto import mouse

            mouse.click(coords=(int((int(rect.left) + int(rect.right)) / 2), int((int(rect.top) + int(rect.bottom)) / 2)))
            outcome = {"method": "SendInput menuitem click"}
            outcome.update(_focused_editor_receipt())
            return outcome
    except Exception:
        pass
    outcome = _invoke_control(window, item)
    result = {"method": "UIA menuitem Invoke" if outcome["method"] == "Invoke" else outcome["method"]}
    result.update(_focused_editor_receipt())
    return result


def _focused_editor_receipt() -> dict[str, Any]:
    try:
        from grounder_tool.server.uia_focus import focused_uia_readback

        readback = focused_uia_readback()
        if isinstance(readback, dict) and str(readback.get("role") or "").casefold() == "edit":
            return {"focused_editor": {"role": "edit", "value": str(readback.get("value") or "")[:120]}}
    except Exception:
        pass
    return {}


def _open_menu_item(item: Any) -> None:
    """Open one menu item using the strongest pattern it exposes, with input only as a fallback."""
    try:
        expand = getattr(item, "iface_expand_collapse")
        expand.Expand()
        return
    except Exception:
        pass
    try:
        invoke = getattr(item, "iface_invoke")
        invoke.Invoke()
        return
    except Exception:
        pass
    item.click_input()


def _perform_uia_menu(window: Any, path: list[Any]) -> dict[str, Any]:
    """Traverse menu items exposed through UIA rather than assuming a Win32 HMENU-backed menu bar.

    Menubars drawn by the application itself (Chromium/Electron, Qt, LibreOffice's VCL) often expose no
    UIA MenuItem for the bar, or realize popup items late and in a separate same-process window. When the
    UIA walk cannot find a level, the path is walked by keyboard from the menubar instead
    (_keyboard_menu_walk), matching items by their accessible names.
    """
    parts = [str(part) for part in path if str(part).strip()]
    if not parts:
        raise AdapterError("invalid_argument", "menu requires a non-empty path")
    traversed: list[str] = []
    owners: list[Any] = [window]
    for depth, part in enumerate(parts):
        # The first level is present while closed. Popup items materialize only after the parent opens,
        # so each later lookup waits briefly for the provider to realize them, in any same-process popup.
        item = _find_menu_item(window, part, timeout=0.15 if depth == 0 else 0.8)
        if item is None and depth > 0:
            item, owners = _await_menu_item(window, owners, part, 0.7, refresh=True)
        if item is None:
            if depth > 0:
                try:
                    _send_key_sequence(window, "{ESC}" * depth, vk_packet=False)
                except Exception:
                    pass
            return _keyboard_menu_fallback(window, parts, uia_missing=part, uia_traversed=traversed)
        if depth == len(parts) - 1:
            return _activate_leaf_menu_item(window, item)
        try:
            _open_menu_item(item)
        except Exception as exc:
            raise AdapterError("not_found", f"menu path item {part!r} could not be opened: {exc}") from exc
        traversed.append(part)
    raise AdapterError("invalid_argument", "menu requires a non-empty path")


UIA_MENU_WALK_MAX_STEPS = 40


def _keyboard_menu_walk(
    parts: list[str],
    send: Any,
    focused_name: Any,
    *,
    open_keys: tuple[str, ...] = ("{VK_MENU}", "{F10}"),
    max_steps: int = UIA_MENU_WALK_MAX_STEPS,
) -> dict[str, Any]:
    """Walk a menu path by keyboard, matching the focused item's accessible name at every level.

    send(keys) presses pywinauto key syntax; focused_name() reads the name of the control holding
    keyboard focus. Alt (then F10) puts focus on the menubar; Right moves along the bar and Down/Enter
    opens the matching top-level menu; inside a popup Down moves and Right opens a submenu, Enter
    activates the leaf. A level whose item never takes focus within one full cycle is missing: the names
    seen at that level are reported. Alt+<first letter> is the last resort for an unreachable top level.
    Returns {"method", "walked"} on success, {"missing", "depth", "seen"} when a segment is missing.
    """
    def read() -> tuple[str, str]:
        try:
            raw = " ".join(str(focused_name() or "").split("\t", 1)[0].replace("&", "").split())
        except Exception:
            raw = ""
        return _menu_label(raw), raw

    def cycle(wanted: str, step_key: str) -> tuple[bool, list[str]]:
        seen: list[str] = []
        keys: list[str] = []
        blank = 0
        current, raw = read()
        for _ in range(max_steps):
            if current == wanted:
                return True, seen
            if current:
                blank = 0
                if keys and current == keys[0]:
                    break  # wrapped around once: the item is not in this menu
                if current not in keys:
                    keys.append(current)
                    seen.append(raw)
            else:
                blank += 1
                if blank >= 3:
                    break  # focus is unreadable here: walking further is blind
            send(step_key)
            time.sleep(0.05)
            current, raw = read()
        return current == wanted, seen

    seen_top: list[str] = []
    found = False
    used_key = ""
    for key in open_keys:
        send(key)
        time.sleep(0.12)
        found, seen = cycle(_menu_label(parts[0]), "{RIGHT}")
        seen_top = seen_top or seen
        used_key = key
        if found:
            break
        send("{ESC}")
        time.sleep(0.05)
    if not found:
        letter = next((ch for ch in str(parts[0]).replace("&", "") if ch.isascii() and ch.isalnum()), "")
        if not letter:
            return {"missing": parts[0], "depth": 0, "seen": seen_top}
        send("%" + letter.lower())
        time.sleep(0.2)
        if len(parts) == 1:
            return {"method": f"keyboard Alt+{letter.upper()}", "walked": parts[:1], "unverified": True}
        found_below, seen = cycle(_menu_label(parts[1]), "{DOWN}")
        if not found_below:
            send("{ESC}{ESC}")
            return {"missing": parts[0], "depth": 0, "seen": seen_top}
        used_key = "mnemonic"
        start = 1
    else:
        if len(parts) == 1:
            send("{ENTER}")
            return {"method": "keyboard menubar", "walked": parts[:1]}
        send("{DOWN}")
        time.sleep(0.15)
        start = 1
    walked = [parts[0]]
    for depth in range(start, len(parts)):
        wanted = _menu_label(parts[depth])
        found, seen = cycle(wanted, "{DOWN}")
        if not found:
            send("{ESC}" * (depth + 1))
            return {"missing": parts[depth], "depth": depth, "seen": seen, "walked": walked}
        walked.append(parts[depth])
        if depth == len(parts) - 1:
            send("{ENTER}")
            break
        send("{RIGHT}")
        time.sleep(0.15)
    return {"method": "keyboard menubar" if used_key != "mnemonic" else "keyboard mnemonic", "walked": walked}


def _keyboard_menu_fallback(window: Any, parts: list[str], *, uia_missing: str, uia_traversed: list[str]) -> dict[str, Any]:
    """Run _keyboard_menu_walk against the live window; report the menu's items when a segment is missing."""
    handle = _window_handle(window)
    if handle is None or foreground_window_handle() != handle:
        try:
            activate_uia_window(window)
        except Exception:
            pass
    if handle is not None and foreground_window_handle() != handle:
        raise AdapterError(
            "not_found",
            f"menu path item {uia_missing!r} was not found after {'->'.join(uia_traversed)!r} and the window "
            "did not take focus for a keyboard menu walk",
        )

    def send(keys: str) -> None:
        _send_key_sequence(window, keys, vk_packet=False)

    def focused_name() -> str:
        control = _focused_uia_control()
        return _control_label(control) if control is not None else ""

    outcome = _keyboard_menu_walk(parts, send, focused_name)
    if "missing" in outcome:
        seen = ", ".join(outcome.get("seen") or []) or "none readable"
        after = "->".join(outcome.get("walked") or [])
        where = f" under {after!r}" if after else " on the menubar"
        raise AdapterError(
            "not_found",
            f"menu path item {outcome['missing']!r} was not found{where}; items there: {seen}",
        )
    result = {"method": outcome["method"], "menu_walk": "keyboard", "path": outcome["walked"]}
    if outcome.get("unverified"):
        result["unverified"] = True
    result.update(_focused_editor_receipt())
    return result


def _menu_owner_windows(window: Any) -> list[Any]:
    """Windows that can host a context menu owned by the target window's process.

    Win32 applications render context menus as popup windows inside the owning process while WinForms/XAML
    hosts often expose the items as descendants of the main window, so the owning window comes first and
    same-process popups follow. Menu items of other applications must never match, so the desktop is not
    searched beyond the owning process.
    """
    windows = [window]
    try:
        pid = int(window.element_info.element.CurrentProcessId)
    except Exception:
        try:
            pid = int(window.process_id())
        except Exception:
            pid = 0
    if not pid:
        return windows
    try:
        from pywinauto import Desktop

        for candidate in Desktop(backend="uia").windows():
            try:
                if candidate is window:
                    continue
                handle = getattr(getattr(candidate, "element_info", None), "handle", None)
                if handle is not None and handle == getattr(getattr(window, "element_info", None), "handle", None):
                    continue
                if int(candidate.process_id()) == pid:
                    windows.append(candidate)
            except Exception:
                continue
        # Native HMENU popups are separate #32768 HWNDs and some UIA desktop enumerations
        # omit them even though the owning app's tree cannot see their menu items.
        try:
            native_windows = Desktop(backend="win32").windows()
        except Exception:
            native_windows = []
        for candidate in native_windows:
            try:
                class_name = str(candidate.class_name() or "")
                if class_name != "#32768" or int(candidate.process_id()) != pid:
                    continue
                if all(getattr(getattr(existing, "element_info", None), "handle", None) != getattr(getattr(candidate, "element_info", None), "handle", None) for existing in windows):
                    windows.append(candidate)
            except Exception:
                continue
    except Exception:
        pass
    return windows


def _in_menu_bar(item: Any) -> bool:
    """True for items hosted by a window's permanent menu bar, which is not an open popup menu."""
    try:
        parent = item.parent()
        return str(getattr(parent.element_info, "control_type", "") or "") == "MenuBar"
    except Exception:
        return False


def _popup_menu_items(owners: list[Any]) -> list[Any]:
    return [item for owner in owners for item in _menu_items(owner) if not _in_menu_bar(item)]


def _uia_screen_size() -> tuple[int, int]:
    import ctypes

    return int(ctypes.windll.user32.GetSystemMetrics(0)), int(ctypes.windll.user32.GetSystemMetrics(1))


def _pointer_click_control(control: Any) -> dict[str, Any] | None:
    """Last-resort activation for a visible UIA target with no usable action pattern."""
    try:
        rect = control.rectangle()
        left, top, right, bottom = map(int, (rect.left, rect.top, rect.right, rect.bottom))
        if left < 0 or top < 0 or right <= left or bottom <= top:
            return None
        try:
            screen_width, screen_height = _uia_screen_size()
            if screen_width <= 0 or screen_height <= 0 or right > screen_width or bottom > screen_height:
                return None
        except Exception:
            return None
        from pywinauto import mouse

        point = ((left + right) // 2, (top + bottom) // 2)
        mouse.click(coords=point)
        return {"method": "pointer", "point": list(point)}
    except Exception:
        return None


def _dismiss_open_context_menu(window: Any, *, max_escapes: int = 2) -> bool:
    """Dismiss a previously exposed same-process context menu before path traversal.

    The owning window's menu bar is always present and is not an open menu, so only popup items count.
    """
    owners = _menu_owner_windows(window)
    for _ in range(max(0, min(int(max_escapes), 2))):
        if not _popup_menu_items(owners):
            return True
        _send_key_sequence(window, "{ESC}")
        time.sleep(0.03)
    return not _popup_menu_items(owners)


def _menu_item_in(windows: list[Any], label: str) -> Any | None:
    wanted = _menu_label(label)
    for owner in windows:
        for item in _menu_items(owner):
            try:
                if _menu_label(item.window_text() or getattr(item.element_info, "name", "")) == wanted:
                    return item
            except Exception:
                continue
    return None


MORE_OPTIONS_MENU_LABELS = ("show more options",)


def _is_more_options_label(label: Any) -> bool:
    """The Windows 11 compact context menu's entry that opens the classic (full) menu."""
    return _menu_label(label) in MORE_OPTIONS_MENU_LABELS


def _await_menu_item(window: Any, owners: list[Any], label: str, timeout: float, *, refresh: bool) -> tuple[Any | None, list[Any]]:
    """Poll for one menu item, re-enumerating same-process popup windows when a new menu level is expected."""
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        if refresh:
            try:
                owners = _menu_owner_windows(window)
            except Exception:
                pass
        item = _menu_item_in(owners, label)
        if item is not None or time.monotonic() >= deadline:
            return item, owners
        time.sleep(0.05)


def _visible_menu_item_entries(owners: list[Any], limit: int = 20) -> list[dict[str, Any]]:
    """Top-level items of the open popup menu in screen order: name, submenu and enabled flags."""
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    all_menu_items = _popup_menu_items(owners)
    ordered: list[tuple[int, int, Any, str]] = []
    for menu_item in all_menu_items:
        try:
            label = str(menu_item.window_text() or getattr(menu_item.element_info, "name", "") or "").strip()
            rect = menu_item.rectangle()
            if not label or int(rect.right) <= int(rect.left) or int(rect.bottom) <= int(rect.top):
                continue
            try:
                parent = menu_item.parent()
                if any(_same_uia_control(parent, candidate) for candidate in all_menu_items):
                    continue
            except Exception:
                pass
            ordered.append((int(rect.top), int(rect.left), menu_item, label))
        except Exception:
            continue
    for _top, _left, menu_item, label in sorted(ordered, key=lambda row: (row[0], row[1])):
        if label.casefold() in seen:
            continue
        seen.add(label.casefold())
        entry: dict[str, Any] = {"name": label}
        try:
            info = menu_item.element_info
            if bool(getattr(info, "has_submenu", False)):
                entry["has_submenu"] = True
            if not bool(getattr(info, "enabled", True)):
                entry["enabled"] = False
        except Exception:
            pass
        items.append(entry)
        if len(items) >= limit:
            break
    return items


def _perform_uia_context_menu(window: Any, control: Any, path: list[Any]) -> dict[str, Any]:
    """Open the target's context menu with a real right-click, prove a menu appeared, then traverse it.

    UIA exposes no context-menu invocation pattern, so physical input opens the menu the way a user does.
    A right-click that produces no menu is reported instead of silently guessing at keyboard shortcuts,
    and every later path level is verified against the realized menu items before activation.
    """
    parts = [str(part) for part in path if str(part).strip()]
    center = _control_center(control)
    owners: list[Any] = []
    open_method = "right-click"

    # A previous context_menu act may have deliberately left its popup open so the caller
    # could inspect it. Path traversal starts from a clean menu state, then opens the target.
    if parts:
        if not _dismiss_open_context_menu(window):
            raise AdapterError("action_failed", "an existing context menu stayed open after two Escape keys")

    def keyboard_context_menu() -> bool:
        try:
            control.set_focus()
            handle = _window_handle(window)
            if handle is None or foreground_window_handle() != handle:
                activate_uia_window(window)
            if handle is None or foreground_window_handle() != handle:
                return False
            focused = _focused_uia_control()
            if focused is None or not (_same_uia_control(focused, control) or _uia_is_descendant(focused, control)):
                return False
            _send_key_sequence(control, uia_key_sequence("SHIFT+F10"), vk_packet=False)
            owners[:] = _menu_owner_windows(window)
            deadline = time.monotonic() + 1.2
            while time.monotonic() < deadline:
                if _popup_menu_items(owners):
                    return True
                time.sleep(0.05)
        except Exception:
            return False
        return False

    if center is None:
        if not keyboard_context_menu():
            raise AdapterError("invalid_bounds", "the context-menu target has no visible frame and keyboard focus could not open its menu")
        menu_seen = True
        open_method = "keyboard"
    else:
        menu_seen = False
    try:
        if center is not None:
            from pywinauto import mouse

            mouse.right_click(coords=center)
    except Exception as exc:
        if not keyboard_context_menu():
            raise AdapterError("action_failed", str(exc)) from exc
        menu_seen = True
        open_method = "keyboard"
    if center is not None and not menu_seen:
        owners = _menu_owner_windows(window)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if _popup_menu_items(owners):
                menu_seen = True
                break
            time.sleep(0.1)
        if not menu_seen and keyboard_context_menu():
            menu_seen = True
            open_method = "keyboard"
    if not menu_seen:
        raise AdapterError("not_actionable", "right-click did not open a context menu")
    if not parts:
        # Return compact, actionable metadata for the realized top-level menu. The menu remains
        # open, and the next path call first dismisses it before reopening the requested path.
        items = _visible_menu_item_entries(owners)
        return {"method": open_method + " context menu open", "menu_items": items,
                "structure_mutating": False}
    traversed: list[str] = []
    classic_menu = False
    try:
        for depth, part in enumerate(parts):
            # Depth-zero items realize asynchronously while the menu animates in; slow modern menus
            # (Explorer) can take most of a second before UIA exposes their items at all. Deeper levels
            # (submenus, and the classic menu behind the compact one) are new popup windows, so the
            # owner list is re-enumerated while waiting for them.
            item, owners = _await_menu_item(window, owners, part, 1.2 if depth == 0 else 1.0, refresh=depth > 0 or classic_menu)
            if item is None and not classic_menu and not _is_more_options_label(part):
                # Windows 11 compact menus hide most verbs behind "Show more options", which replaces the
                # compact menu with the classic one. A path naming a classic-only verb continues there.
                more = _menu_item_in(owners, next(iter(MORE_OPTIONS_MENU_LABELS)))
                if more is not None:
                    try:
                        _open_menu_item(more)
                    except Exception as exc:
                        raise AdapterError("not_found", f"context-menu item 'Show more options' could not be opened: {exc}") from exc
                    classic_menu = True
                    item, owners = _await_menu_item(window, owners, part, 1.5, refresh=True)
            if item is None:
                listed = _visible_menu_item_entries(owners)
                names = [entry["name"] for entry in listed if entry.get("enabled") is not False]
                detail = f"context-menu item {part!r} was not found after {'->'.join(traversed)!r}"
                if names:
                    detail += "; the open menu lists " + ", ".join(repr(name) for name in names[:20])
                raise AdapterError("not_found", detail, recovery={
                    "menu_items": listed,
                    "action": "retry context_menu with a path built from menu_items; do not snapshot to look for them",
                })
            if _is_more_options_label(part):
                classic_menu = True
            if depth == len(parts) - 1:
                outcome = _activate_leaf_menu_item(window, item)
                result = {**outcome, "method": open_method + " context menu " + outcome["method"]}
                if classic_menu and not _is_more_options_label(part):
                    result["classic_menu"] = True
                return result
            try:
                _open_menu_item(item)
            except Exception as exc:
                raise AdapterError("not_found", f"context-menu item {part!r} could not be opened: {exc}") from exc
            traversed.append(part)
    except Exception:
        # Best-effort cleanup: a stranded open menu would swallow the next attempt's input.
        try:
            _send_key_sequence(window, "{ESC}")
        except Exception:
            pass
        raise
    raise AdapterError("invalid_argument", "context_menu requires a non-empty item path")


def _scrollable_candidates(control: Any | None, window: Any) -> list[Any]:
    candidates: list[Any] = []
    current = control
    for _depth in range(9):
        if current is None:
            break
        candidates.append(current)
        try:
            current = current.parent()
        except Exception:
            current = None
    candidates.append(window)
    out = []
    seen = set()
    for candidate in candidates:
        identity = id(candidate)
        if identity not in seen:
            seen.add(identity)
            out.append(candidate)
    return out


def _scroll_pattern_usable(candidate: Any, direction: str) -> bool:
    try:
        iface = candidate.iface_scroll
    except Exception:
        return False
    try:
        if direction in {"up", "down"}:
            return bool(iface.CurrentVerticallyScrollable)
        return bool(iface.CurrentHorizontallyScrollable)
    except Exception:
        return False


def _scroll_center(control: Any) -> tuple[int, int] | None:
    try:
        rect = control.rectangle()
        return int((rect.left + rect.right) / 2), int((rect.top + rect.bottom) / 2)
    except Exception:
        return None


def _fat_listview_hwnds(window_hwnd: int) -> frozenset[int]:
    """Win32 pre-scan for direct-readable list views whose UIA materialization is pathological.

    MMC legacy consoles (services.msc, eventvwr, compmgmt) expose every list row as a full UIA
    element subtree; a few hundred rows already mean tens of thousands of nodes and minutes inside
    the provider's cache serialization. The row count is one cheap window message, so this scan
    costs milliseconds and decides whether extraction must take the bounded lazy walk instead of
    the single-batch subtree cache. Returns empty off Windows or on any failure.
    """
    if not window_hwnd:
        return frozenset()
    try:
        import win32gui  # type: ignore
    except Exception:
        return frozenset()
    try:
        from grounder.extract.win32_listview import is_listview_class, send_message_result
    except Exception:
        return frozenset()
    import ctypes

    fat: set[int] = set()
    children: list[int] = []

    def collect(hwnd: int, _extra: Any) -> bool:
        children.append(hwnd)
        return True

    try:
        win32gui.EnumChildWindows(int(window_hwnd), collect, None)
    except Exception:
        return frozenset()
    try:
        user32 = ctypes.windll.user32
        from grounder.extract.win32_listview import _bind_winapi

        _bind_winapi(user32, ctypes.windll.kernel32)
    except Exception:
        return frozenset()
    from grounder.extract.win32_listview import LVM_GETITEMCOUNT

    for hwnd in children:
        try:
            class_name = str(win32gui.GetClassName(hwnd) or "")
        except Exception:
            continue
        if not is_listview_class(class_name):
            continue
        try:
            count = send_message_result(user32, hwnd, LVM_GETITEMCOUNT, 0, 0, 120)
        except Exception:
            count = None
        # Beyond roughly a hundred rows the UIA row-subtree cost dominates everything else in the
        # window; below it the subtree cache stays the faster and richer path.
        if count is not None and count > 100:
            fat.add(int(hwnd))
    return frozenset(fat)


def _win32_direct_row_provider(window_hwnd: int = 0, registry: list[dict[str, Any]] | None = None) -> Any:
    """Row provider for page_from_tree: direct SysListView32 reads for classic Win32 list views.

    Returns None off Windows or when the node is not a direct-readable list view, so extraction
    silently falls back to the UIA path. Only list/table nodes with a real window handle are
    probed, keeping the class lookup cost bounded.
    """
    try:
        import win32gui  # type: ignore
    except Exception:
        return None

    def provide(node: dict[str, Any]) -> dict[str, Any] | None:
        ctype = str(node.get("control_type") or "").casefold()
        if ctype not in {"list", "table", "datagrid"}:
            return None
        try:
            hwnd = int(node.get("native_window_handle") or 0)
        except (TypeError, ValueError):
            return None
        if not hwnd:
            # Windowless DirectUI items views carry no handle of their own; the owning window
            # still identifies an Explorer folder whose rows the shell channel can serve.
            if window_hwnd:
                try:
                    root_class = str(win32gui.GetClassName(int(window_hwnd)) or "")
                except Exception:
                    root_class = ""
                if root_class in {"CabinetWClass", "ExploreWClass"} and ctype in {"list", "table", "datagrid"}:
                    return explorer_shell_rows(int(window_hwnd), realized_names=_node_row_names(node))
            return None
        try:
            class_name = str(win32gui.GetClassName(hwnd) or "")
        except Exception:
            return None
        try:
            from grounder.extract.win32_listview import is_listview_class, read_listview_rows
        except Exception:
            return None
        if is_listview_class(class_name):
            provided = read_listview_rows(hwnd)
            if provided is not None and registry is not None:
                registry.append({"label": str(node.get("name") or ""), "hwnd": hwnd})
            return provided
        # Explorer's virtualized DirectUI items view: the root window class decides whether the
        # shell folder channel can answer for this list.
        try:
            root = int(win32gui.GetAncestor(hwnd, 2) or 0)  # GA_ROOT
            root_class = str(win32gui.GetClassName(root) or "") if root else ""
        except Exception:
            root, root_class = 0, ""
        if root and root_class in {"CabinetWClass", "ExploreWClass"}:
            return explorer_shell_rows(root, realized_names=_node_row_names(node))
        return None

    return provide


def _perform_uia_scroll(window: Any, control: Any | None, action: dict[str, Any]) -> dict[str, Any]:
    """Scroll through the nearest usable owner, then ScrollItem, then wheel input over the target."""
    direction = str(action.get("direction", "down")).casefold()
    pages = max(1, round(float(action.get("pages", 1))))
    candidates = _scrollable_candidates(control, window)
    for candidate in candidates:
        try:
            candidate.iface_scroll
            pattern_known = True
        except Exception:
            pattern_known = False
        if pattern_known and not _scroll_pattern_usable(candidate, direction):
            continue
        try:
            candidate.scroll(direction, "page", count=pages, retry_interval=0)
            return {"method": "Scroll", "target": "nearest-scrollable-owner"}
        except (AttributeError, TypeError):
            continue
        except Exception:
            continue
    if control is not None:
        try:
            _pattern(control, "iface_scroll_item").ScrollIntoView()
            return {"method": "ScrollItem.ScrollIntoView"}
        except AdapterError:
            pass
        except Exception:
            pass
    if direction in {"up", "down"}:
        point = _scroll_center(control) if control is not None else _scroll_center(window)
        if point is not None:
            try:
                from pywinauto import mouse

                wheel = (-1 if direction == "down" else 1) * pages
                mouse.scroll(coords=point, wheel_dist=wheel)
                return {"method": "SendInput wheel"}
            except Exception:
                pass
    raise AdapterError("not_actionable", "the target does not expose the UIA Scroll pattern")


def _control_center(control: Any) -> tuple[int, int] | None:
    try:
        rect = control.rectangle()
        if int(rect.right) <= int(rect.left) or int(rect.bottom) <= int(rect.top):
            return None
        return int((rect.left + rect.right) / 2), int((rect.top + rect.bottom) / 2)
    except Exception:
        return None


def _send_key_sequence(target: Any, sequence: str, *, pause: float = 0.02, vk_packet: bool = True) -> None:
    """Send pywinauto key actions through SendInput for both Unicode text and virtual keys.

    pywinauto's VirtualKeyAction uses the legacy keybd_event path. Several modern Windows hosts accept
    SendInput Unicode/scan-code input but ignore those legacy events, so parse the same keystroke language
    and dispatch the INPUT structs through SendInput ourselves. Offline tests without pywinauto fall back
    to the wrapper method, which is also the compatibility path for non-Windows test doubles.

    The inter-key pause is load-bearing: at 5ms the VM's input pipeline intermittently drops or transposes
    characters (probe: 2/8 corrupted typings of a 60-char sentence, reproducing benchmark failures like
    "192" landing as "992"); at 20ms zero corruption in the same probe. The cost is ~1s per 60 characters,
    negligible against multi-second model turns.
    """
    try:
        import ctypes

        from pywinauto import keyboard, win32functions, win32structures
    except Exception:
        try:
            parameters = inspect.signature(target.type_keys).parameters
        except (TypeError, ValueError):
            parameters = {}
        if "vk_packet" in parameters:
            target.type_keys(sequence, set_foreground=False, vk_packet=vk_packet, turn_off_numlock=False)
        else:
            target.type_keys(sequence, pause, True, True, False)
        return
    actions = keyboard.parse_keys(sequence, True, True, False, vk_packet=vk_packet)
    for key_action in actions:
        if not hasattr(key_action, "key"):
            key_action.run()
            continue
        inputs = key_action.GetInput()
        inserted = win32functions.SendInput(len(inputs), ctypes.byref(inputs), ctypes.sizeof(win32structures.INPUT))
        if inserted != len(inputs):
            raise AdapterError("action_failed", f"SendInput inserted {inserted} of {len(inputs)} keyboard events")
        if pause:
            time.sleep(pause)


def _emergency_mouse_release() -> None:
    """Best-effort global left-button release for an abandoned drag worker.

    A drag interrupted mid-path leaves the primary button logically pressed; every drag-aware shell
    then sits in its modal drag loop and even read-only UIA extractions into it hang — the exact
    serialized-wedge pattern observed live. Releasing costs nothing when the button is already up.
    """
    try:
        import ctypes

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong),
                        ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_ulonglong)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", ctypes.c_ulong), ("mi", MOUSEINPUT)]

        release = INPUT(type=0, mi=MOUSEINPUT(0, 0, 0, 0x0004, 0, 0))  # MOUSEEVENTF_LEFTUP
        ctypes.windll.user32.SendInput(1, ctypes.byref(release), ctypes.sizeof(release))
    except Exception:
        pass


def _perform_uia_drag(control: Any, target_control: Any | None = None, target_point: tuple[int, int] | None = None) -> dict[str, Any]:
    """Drag one validated element onto a validated element or screenshot point using real mouse movement.

    The drag runs through the disposable-worker guard: a provider or shell that never returns must not
    wedge every later call on the session, and an abandoned attempt gets a global button release so the
    desktop is not left inside a modal drag loop.
    """
    source = _control_center(control)
    target = _control_center(target_control) if target_control is not None else target_point
    if source is None or target is None:
        raise AdapterError("invalid_bounds", "the drag source or target did not produce a visible frame")

    def attempt() -> dict[str, Any]:
        try:
            control.drag_mouse_input(dst=target, absolute=True)
            return {"method": "SendInput element drag"}
        except AttributeError:
            pass
        except Exception as exc:
            raise AdapterError("action_failed", str(exc)) from exc
        from pywinauto import mouse

        mouse.press(coords=source)
        steps = 8
        for index in range(1, steps + 1):
            x = round(source[0] + (target[0] - source[0]) * index / steps)
            y = round(source[1] + (target[1] - source[1]) * index / steps)
            mouse.move(coords=(x, y))
            time.sleep(0.025)
        mouse.release(coords=target)
        return {"method": "SendInput element drag"}

    outcome: dict[str, Any] = {}
    finished = threading.Event()

    def worker() -> None:
        try:
            try:
                import pythoncom

                pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
            except Exception:
                pass
            outcome["result"] = attempt()
        except Exception as exc:
            outcome["error"] = exc
        finally:
            finished.set()

    thread = threading.Thread(target=worker, name="grounder-uia-drag", daemon=True)
    thread.start()
    if finished.wait(4.0):
        error = outcome.get("error")
        if error is not None:
            if isinstance(error, AdapterError):
                raise error
            raise AdapterError("action_failed", str(error)) from error
        return outcome.get("result") or {"method": "SendInput element drag"}
    _emergency_mouse_release()
    raise AdapterError("timeout", "the drag did not complete within 4s; the mouse button was released and the target application may not have accepted the drop")


def _type_keys_literal(text: str) -> str:
    """Encode arbitrary text for pywinauto keyboard input without control-character interpretation."""
    out: list[str] = []
    for char in str(text).replace("\r\n", "\n").replace("\r", "\n"):
        if char == "\n":
            out.append("{ENTER}")
        elif char == "\t":
            out.append("{TAB}")
        elif char == "{":
            out.append("{{}")
        elif char == "}":
            out.append("{}}")
        elif char in "+^%()~":
            out.append("{" + char + "}")
        else:
            out.append(char)
    return "".join(out)


def _clipboard_text_exact() -> str | None:
    """Full clipboard text without the receipt truncation limit; None when no text is present."""
    try:
        import ctypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_bool
        user32.GetClipboardData.argtypes = [ctypes.c_uint]
        user32.GetClipboardData.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalSize.argtypes = [ctypes.c_void_p]
        kernel32.GlobalSize.restype = ctypes.c_size_t
        if not user32.OpenClipboard(None):
            return None
        try:
            if not user32.IsClipboardFormatAvailable(13):  # CF_UNICODETEXT
                return None
            handle = user32.GetClipboardData(13)
            if not handle:
                return None
            locked = kernel32.GlobalLock(handle)
            if not locked:
                return None
            try:
                return ctypes.wstring_at(locked)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    except Exception:
        return None


def _write_clipboard_text(text: str) -> bool:
    """Place Unicode text on the clipboard; ownership of the allocation transfers to the clipboard.

    ctypes truncates 64-bit handles unless restype is declared, so every call here is typed
    explicitly; an untyped GlobalLock returning a small-valued pointer is the classic silent failure.
    """
    if not text:
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_bool
        user32.EmptyClipboard.restype = ctypes.c_bool
        user32.CloseClipboard.restype = ctypes.c_bool
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p
        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        if not user32.OpenClipboard(None):
            return False
        try:
            user32.EmptyClipboard()
            payload = (text + "\x00").encode("utf-16-le")
            handle = kernel32.GlobalAlloc(0x0042, len(payload))  # GMEM_MOVEABLE | GMEM_ZEROINIT
            if not handle:
                return False
            locked = kernel32.GlobalLock(handle)
            if not locked:
                kernel32.GlobalFree(handle)
                return False
            try:
                ctypes.memmove(locked, payload, len(payload))
            finally:
                kernel32.GlobalUnlock(handle)
            if not user32.SetClipboardData(13, handle):  # CF_UNICODETEXT
                kernel32.GlobalFree(handle)
                return False
            return True
        finally:
            user32.CloseClipboard()
    except Exception:
        return False


def _paste_text_preserving_clipboard(target: Any, text: str) -> bool:
    """Paste text atomically while preserving whatever text the user had on the clipboard.

    Pasting clobbers the clipboard by construction; automation that silently destroys a user's copied
    content is unacceptable for a shipped surface. The prior text is read first and written back after
    a settling delay sized so the target application has consumed the paste. Non-text clipboard formats
    (files, images) cannot be preserved through the text round-trip and are documented as a limitation.
    """
    prior = _clipboard_text_exact()
    if not _write_clipboard_text(text):
        return False
    _send_key_sequence(target, "^v")
    # The paste keystroke is queued, not synchronous: the control reads the clipboard when it processes
    # the input, so restoring immediately can race the paste itself. The readback wait that follows in
    # the caller overlaps this settling window for long text.
    time.sleep(min(0.6, 0.05 + 0.004 * len(text)))
    try:
        if prior is None:
            import ctypes

            user32 = ctypes.windll.user32
            if user32.OpenClipboard(None):
                try:
                    user32.EmptyClipboard()
                finally:
                    user32.CloseClipboard()
        else:
            _write_clipboard_text(prior)
    except Exception:
        pass
    return True


def _focused_control_type_name() -> str:
    """Control type of the element currently holding keyboard focus, or "" when unreadable."""
    try:
        from pywinauto import uia_defines
        iuia = uia_defines.IUIA()
        focused = iuia.iuia.GetFocusedElement()
        if focused is None:
            return ""
        raw = focused.CurrentControlType
        try:
            return str(iuia.known_control_type_ids[int(raw)]).casefold()
        except Exception:
            return str(raw).casefold()
    except Exception:
        return ""


def _focused_text_content() -> str:
    """Text content of the element currently holding keyboard focus, or "" when unreadable.

    Refless type targets the focused control; without this readback the verification block —
    including the ends_with_newline evidence — never fires on the dominant refless path.
    """
    try:
        from pywinauto import uia_defines
        iuia = uia_defines.IUIA()
        focused = iuia.iuia.GetFocusedElement()
        if focused is None:
            return ""
        try:
            pattern = focused.GetCurrentPattern(10002)  # UIA_ValuePatternId
            value = pattern.CurrentValue
            if value is not None:
                return str(value)
        except Exception:
            pass
        try:
            return str(focused.CurrentName or "")
        except Exception:
            return ""
    except Exception:
        return ""


_EDIT_LIKE_CONTROL_TYPES = {"edit", "document", "combobox"}


def _control_type_name(control: Any) -> str:
    try:
        return str(control.element_info.control_type or "").casefold()
    except Exception:
        return ""


def _focused_uia_control() -> Any | None:
    """Return the control currently holding UIA keyboard focus, if readable."""
    from grounder_tool.server.uia_focus import focused_uia_control

    return focused_uia_control()


def _control_label(control: Any) -> str:
    try:
        value = str(control.window_text() or getattr(control.element_info, "name", "") or "")
        if value:
            return value.strip()
    except Exception:
        pass
    try:
        return _control_text_content(control).strip()
    except Exception:
        return ""


def _same_uia_control(left: Any, right: Any) -> bool:
    if left is right:
        return True
    try:
        return tuple(left.element_info.element.GetRuntimeId()) == tuple(right.element_info.element.GetRuntimeId())
    except Exception:
        try:
            left_handle = int(left.element_info.handle or 0)
            return left_handle != 0 and left_handle == int(right.element_info.handle or 0)
        except Exception:
            return False


def _uia_siblings(control: Any) -> list[Any]:
    try:
        parent = control.parent()
        return list(parent.children())
    except Exception:
        return []


def _uia_is_descendant(control: Any, ancestor: Any, *, max_depth: int = 32) -> bool:
    current = control
    visited: set[int] = set()
    for _ in range(max_depth):
        if current is None:
            return False
        if _same_uia_control(current, ancestor):
            return True
        marker = id(current)
        if marker in visited:
            return False
        visited.add(marker)
        try:
            parent = current.parent()
        except Exception:
            return False
        if parent is None or _same_uia_control(parent, current):
            return False
        current = parent
    return False


def _uia_list_container(control: Any, *, max_depth: int = 32) -> Any | None:
    current = control
    visited: set[int] = set()
    while current is not None and len(visited) < max_depth:
        marker = id(current)
        if marker in visited:
            break
        visited.add(marker)
        control_type = _control_type_name(current).replace(" ", "")
        try:
            class_name = str(current.element_info.class_name or "").casefold()
        except Exception:
            class_name = ""
        is_container_role = control_type in {"list", "tree", "datagrid", "table", "listview", "treeview"}
        is_row_role = control_type in {"listitem", "treeitem", "dataitem", "row", "cell", "text", "edit", "option"}
        is_container_class = not is_row_role and any(
            token in class_name for token in ("syslistview", "systreeview", "listview", "treeview")
        )
        if is_container_role or is_container_class:
            return current
        try:
            parent = current.parent()
        except Exception:
            break
        if parent is None or _same_uia_control(parent, current):
            break
        current = parent
    return None


def _rename_focus_matches(focused: Any, control: Any, old_label: str) -> bool:
    if focused is None:
        return False
    if _uia_is_descendant(focused, control):
        return True
    if _control_label(focused).strip().casefold() != old_label.strip().casefold():
        return False
    focused_type = _control_type_name(focused).replace(" ", "")
    if focused_type not in {"listitem", "treeitem", "dataitem", "row", "cell", "text", "edit", "option", "unknown"}:
        return False
    if _selected_state(control) is not True:
        return False
    target_container = _uia_list_container(control)
    focused_container = _uia_list_container(focused)
    return (
        target_container is not None
        and focused_container is not None
        and _same_uia_control(target_container, focused_container)
    )


def _rename_inline_item(window: Any, control: Any, action: dict[str, Any], element: Element | None) -> dict[str, Any]:
    """Select a native list/tree item, enter its F2 editor, rename and verify same-container readback."""
    requested = str(action.get("name") or "").strip()
    if not requested:
        raise AdapterError("invalid_argument", "rename requires a non-empty name", pre_dispatch=True)
    old_label = str(element.text or "").strip() if element is not None else ""
    old_label = old_label or _control_label(control)
    if not old_label:
        raise AdapterError("invalid_argument", "rename failed at step 0: the existing item label is unreadable (dispatched=false)", pre_dispatch=True)
    if requested == old_label:
        return {"method": "already named", "verified": True, "renamed_ref": action.get("ref"), "rename_readback": {"old": old_label, "new": requested}}

    siblings = _uia_siblings(control)
    old_count = sum(1 for sibling in siblings if not _same_uia_control(sibling, control) and _control_label(sibling).casefold() == old_label.casefold())
    if any(not _same_uia_control(sibling, control) and _control_label(sibling).casefold() == requested.casefold() for sibling in siblings):
        raise AdapterError("invalid_argument", f"rename failed at step 0: sibling {requested!r} already exists in this container (dispatched=false)", pre_dispatch=True)

    try:
        activate_uia_window(window)
    except Exception:
        pass
    focused = _focused_uia_control()
    focused_type = _control_type_name(focused) if focused is not None else ""
    focused_value = ""
    if focused is not None:
        try:
            focused_value = _control_text_content(focused)
        except AdapterError:
            focused_value = _control_label(focused)
    already_editing = bool(
        focused is not None
        and focused_type in {"edit", "textbox", "combobox"}
        and focused_value.strip().casefold() == old_label.casefold()
    )
    target_role = str(element.role or "").casefold() if element is not None else ""
    if not already_editing and target_role not in {"listitem", "treeitem", "row"} and _control_type_name(control) not in {"listitem", "treeitem", "dataitem"}:
        raise AdapterError("invalid_argument", "rename requires a list/tree item ref or its active inline editor", pre_dispatch=True)

    dispatched = False
    if not already_editing:
        try:
            selected = _selected_state(control)
            if selected is not True:
                try:
                    dispatched = True
                    _pattern(control, "iface_selection_item").Select()
                except Exception:
                    pass
                if _selected_state(control) is not True:
                    click = getattr(control, "click_input", None)
                    if not callable(click):
                        raise AdapterError("action_failed", "SelectionItem.Select did not select the item and click fallback is unavailable")
                    dispatched = True
                    click()
            if _selected_state(control) is not True:
                raise AdapterError("action_failed", "rename failed at step 1: item did not read back selected (dispatched=true)")
        except AdapterError as exc:
            if exc.detail.startswith("rename failed at step 1:"):
                raise
            raise AdapterError("action_failed", f"rename failed at step 1: could not select item: {exc.detail} (dispatched={dispatched})", pre_dispatch=not dispatched) from exc
        except Exception as exc:
            raise AdapterError("action_failed", f"rename failed at step 1: could not select item: {exc} (dispatched={dispatched})", pre_dispatch=not dispatched) from exc
        try:
            control.set_focus()
        except Exception:
            pass
        current_focus = _focused_uia_control()
        if not _rename_focus_matches(current_focus, control, old_label):
            click = getattr(control, "click_input", None)
            if callable(click):
                try:
                    dispatched = True
                    click()
                except Exception as exc:
                    raise AdapterError("action_failed", f"rename failed at step 2: focus not on item; click fallback failed: {exc} (dispatched=true)") from exc
            current_focus = _focused_uia_control()
        if not _rename_focus_matches(current_focus, control, old_label):
            raise AdapterError("action_failed", f"rename failed at step 2: focus not on item (dispatched={dispatched})", pre_dispatch=not dispatched)
        try:
            _send_key_sequence(control, "{F2}", vk_packet=False)
            dispatched = True
        except Exception as exc:
            raise AdapterError("action_failed", f"rename failed at step 2: F2 could not be dispatched: {exc} (dispatched=false)", pre_dispatch=True) from exc
        time.sleep(0.1)
        editor = _focused_uia_control()
        editor_value = ""
        if editor is not None:
            try:
                editor_value = _control_text_content(editor)
            except AdapterError:
                editor_value = _control_label(editor)
        newly_focused = editor is not None and (focused is None or not _same_uia_control(editor, focused))
        if (
            editor is None
            or _control_type_name(editor) not in {"edit", "textbox", "combobox"}
            or (editor_value.strip().casefold() != old_label.casefold() and not newly_focused)
        ):
            raise AdapterError("action_failed", "rename failed at step 3: F2 opened no editor (dispatched=true)")
    else:
        editor = focused

    try:
        _send_key_sequence(editor, "^a", vk_packet=False)
        dispatched = True
        if not _paste_text_preserving_clipboard(editor, requested):
            _send_key_sequence(editor, _type_keys_literal(requested), vk_packet=False)
        _send_key_sequence(editor, "{ENTER}", vk_packet=False)
        time.sleep(0.15)
    except Exception as exc:
        raise AdapterError("action_failed", f"rename failed at step 4: could not type and commit the new name: {exc} (dispatched={dispatched})") from exc

    after_siblings = _uia_siblings(control)
    labels = [_control_label(sibling) for sibling in after_siblings]
    new_readback = next((label for label in labels if label.casefold() == requested.casefold()), None)
    requested_stem, requested_extension = ntpath.splitext(requested)
    old_extension = ntpath.splitext(old_label)[1]
    if new_readback is None and requested_extension and not old_extension:
        new_readback = next((label for label in labels if label.casefold() == requested_stem.casefold()), None)
    new_exists = new_readback is not None
    old_remains = any(label.casefold() == old_label.casefold() for label in labels)
    if not new_exists or (old_count == 0 and old_remains):
        raise AdapterError("action_failed", f"rename failed at step 5: readback mismatch (old={old_label!r}, requested={requested!r}, observed={labels!r}) (dispatched=true)")
    return {
        "method": "SelectionItem.Select + F2 inline rename",
        "verified": True,
        "renamed_ref": action.get("ref"),
        "rename_readback": {"old": old_label, "new": new_readback},
    }


def _send_unicode_text(text: str) -> None:
    """Literal text through SendInput KEYEVENTF_UNICODE — no clipboard, no CTRL+V.

    For non-edit targets (grids, canvases) paste semantics are wrong in both directions: CTRL+V
    pastes clipboard objects the app interprets structurally (cell ranges, image layers), and the
    clipboard round-trip destroys user content. Unicode key events are what keystrokes mean.
    """
    import ctypes

    try:
        from pywinauto import win32functions, win32structures
    except Exception:
        return None

    KEYEVENTF_UNICODE = 0x0004
    KEYEVENTF_KEYUP = 0x0002

    def key_input(vk: int, scan: int, flags: int) -> Any:
        ki = win32structures.KEYBDINPUT(vk, scan, flags, 0, 0)
        inp = win32structures.INPUT(type=1)
        inp.ki = ki
        return inp

    def emit(inp: Any) -> None:
        inserted = win32functions.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))
        if inserted != 1:
            raise AdapterError("action_failed", "SendInput refused a Unicode keyboard event")

    for char in text:
        if char in "\r\n":
            for flag in (0, KEYEVENTF_KEYUP):
                emit(key_input(0x0D, 0, flag))
            time.sleep(0.02)
            continue
        if char == "\t":
            for flag in (0, KEYEVENTF_KEYUP):
                emit(key_input(0x09, 0, flag))
            time.sleep(0.02)
            continue
        units = char.encode("utf-16-le")
        for offset in range(0, len(units), 2):
            code = int.from_bytes(units[offset:offset + 2], "little")
            emit(key_input(0, code, KEYEVENTF_UNICODE))
            emit(key_input(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        time.sleep(0.02)


def _focus_control_for_input(window: Any, control: Any) -> None:
    """Avoid SetFocus only when this exact live element already owns foreground input."""
    try:
        handle = _window_handle(window)
        if handle and foreground_window_handle() == handle:
            focused = control.element_info.element.CurrentHasKeyboardFocus
            if focused is True or (type(focused) is int and focused in (1, -1)):
                return
    except Exception:
        pass
    # Missing/stale state is not evidence. Preserve the caller's existing exception policy.
    control.set_focus()


def _type_text_with_input(window: Any, control: Any | None, text: str, replace: bool, submit: bool) -> dict[str, Any]:
    """Type through the keyboard so applications observe real edit input rather than a UIA value write.

    Some hosted editors accept Value.SetValue visually without marking their document model modified; keyboard
    input is slower but is the operation a GUI user actually performs and keeps dirty/save state truthful.
    """
    target = control if control is not None else window
    sequence = _type_keys_literal(text)
    try:
        if control is not None:
            try:
                _focus_control_for_input(window, control)
            except Exception:
                pass
        handle = _window_handle(window)
        if handle is None or foreground_window_handle() != handle:
            try:
                activate_uia_window(window)
            except Exception:
                pass
        if handle is None or foreground_window_handle() != handle:
            raise AdapterError("unavailable", "the target window did not receive foreground focus; text input is refused")
        # Edit-target awareness decides both the select-all and the delivery method. CTRL+A inside a
        # grid or on a canvas selects all cells/objects — wiping LibreOffice sheets and resetting the
        # active cell to A1 were measured failures — so it is only ever sent to genuine text editors,
        # and unicode key events replace clipboard paste everywhere else.
        if control is not None:
            target_kind = _control_type_name(control)
        else:
            target_kind = _focused_control_type_name()
        positive_edit = target_kind in _EDIT_LIKE_CONTROL_TYPES
        # Unknown type inherits the legacy paste delivery, but CTRL+A requires a positively
        # identified editor: an unreadable target is never proof enough to select-all.
        edit_like = not target_kind or positive_edit
        if positive_edit and replace:
            _send_key_sequence(target, "^a")
        elif positive_edit and control is not None:
            _send_key_sequence(target, "^{END}")
        pasted = False
        force_key_events = any(char in text for char in "\r\n\t")
        if sequence:
            if force_key_events:
                # Newlines and tabs are navigation/commit keys in grids and editors. Clipboard
                # paste can be intercepted as an import operation (or treated as one literal value).
                _send_key_sequence(target, sequence)
            elif not edit_like and text:
                if _send_unicode_text(text) is None:
                    _send_key_sequence(target, sequence)
            else:
                # Literal text pastes atomically: per-keystroke SendInput drops or reorders characters in a
                # measurable fraction of long typings at any pacing (the SCV-for-CSV corruption class), and
                # every corrupted write costs the agent a verification-and-repair loop of turns. Paste is a
                # real edit operation — dirty/save state stays truthful — and cannot dysorder characters.
                pasted = bool(text) and _paste_text_preserving_clipboard(target, text)
                if not pasted:
                    _send_key_sequence(target, sequence)
        if submit:
            _send_key_sequence(target, "{ENTER}")
    except AdapterError:
        raise
    except Exception as exc:
        raise AdapterError("action_failed", str(exc)) from exc
    receipt: dict[str, Any] = {"method": "clipboard paste text" if pasted else ("SendInput keyboard text" if force_key_events or not sequence or edit_like else "SendInput unicode text")}
    # Typed input is otherwise blind: agents paid a verification screenshot after writes because the
    # receipt proved nothing. Reading the control back costs milliseconds and makes dropped input
    # visible in the step evidence instead of the final checker.
    if text and (control is not None or positive_edit):
        time.sleep(min(1.0, 0.1 + 0.01 * len(text)))
        try:
            content = _control_text_content(control, tail=len(text) > 4000) if control is not None else _focused_text_content()
            tail = text[-80:] if len(text) > 80 else text
            def normalize_text(value: str) -> str:
                return value.replace("\r\n", "\n").replace("\r", "\n").rstrip()

            if replace and positive_edit and len(text) <= 4000:
                verified = normalize_text(content) == normalize_text(text)
            else:
                verified = normalize_text(tail) in normalize_text(content)
            receipt["verified"] = verified
            if verified:
                at = content.index(tail)
                receipt["context"] = content[max(0, at - 30): at + len(tail) + 30]
            else:
                receipt["content_tail"] = content[-120:]
            if positive_edit:
                # POSIX final-newline state is invisible in every GUI editor yet decides exact-file
                # checkers: three of four merge-lines failures were a silently missing trailing
                # newline. The fact costs two tokens inside a receipt the agent already reads.
                receipt["ends_with_newline"] = content.endswith("\n") or content.endswith("\r")
        except Exception:
            pass
    return receipt


def _text_pattern_document_range(control: Any) -> Any | None:
    """Best-effort IUIAutomationTextPattern document range across pywinauto/comtypes access styles."""
    try:
        iface = control.iface_text
    except Exception:
        return None
    for accessor in ("DocumentRange", "get_DocumentRange"):
        try:
            attr = getattr(iface, accessor, None)
            if attr is None:
                continue
            document = attr() if callable(attr) else attr
            if document is not None:
                return document
        except Exception:
            continue
    try:
        return iface.documentRange
    except Exception:
        return None


def _text_range_find(document: Any, needle: str) -> Any | None:
    # IUIAutomationTextRange exposes FindText (not the FindFirst name the managed API uses).
    # A miss is reported as a NULL out-pointer, which comtypes wraps as a technically non-None
    # object that raises on first use — prove the range cheaply before believing it.
    for call in (
        lambda: document.FindText(needle, False, False),
        lambda: document.FindText(needle, 0, 0),
        lambda: document.FindText(needle),
    ):
        try:
            found = call()
        except Exception:
            continue
        if found is None:
            continue
        try:
            found.GetText(1)
        except Exception:
            continue
        return found
    return None


def _control_text_content(control: Any, limit: int = 4000, *, tail: bool = False) -> str:
    """Full text of an edit-like control: ValuePattern first, the document text pattern second.

    Agents need the content of editors they are writing into; without a direct read they burn
    verification screenshots or abuse unrelated tools (observed: a 45s sandboxed-run timeout).
    """
    try:
        iface = control.iface_value
        value = getattr(iface, "CurrentValue", None)
        if value is None:
            value = getattr(iface, "value", None)
        if isinstance(value, str) and value:
            return value[-limit:] if tail else value[:limit]
    except Exception:
        pass
    document = _text_pattern_document_range(control)
    if document is not None:
        if tail:
            try:
                tail_range = document.Clone()
                # UIA TextPatternRangeEndpoint_Start/End are 0/1 and TextUnit_Character is 0.
                tail_range.MoveEndpointByRange(0, document, 1)
                tail_range.MoveEndpointByUnit(0, 0, -limit)
                text = tail_range.GetText(limit)
                if isinstance(text, str):
                    return text[-limit:]
            except Exception:
                pass
        try:
            text = document.GetText(limit)
            if isinstance(text, str):
                return text[:limit]
        except Exception:
            pass
    raise AdapterError("not_actionable", "the target exposes no readable text")


def _uia_label(control: Any) -> str:
    try:
        return str(control.window_text() or getattr(control.element_info, "name", "") or "").strip()
    except Exception:
        return ""


def _file_dialog_type_after_filename_write(window: Any, filename_control: Any, filename: str) -> dict[str, Any]:
    """Keep a common file dialog's selected format aligned with an explicit filename extension."""
    extension_match = re.search(r"\.([A-Za-z0-9]{1,8})\s*$", str(filename or ""))
    if extension_match is None:
        return {}
    extension = "." + extension_match.group(1).casefold()
    if not _uia_label(filename_control).casefold().rstrip(":").startswith(("file name", "filename")):
        return {}
    try:
        descendants = list(window.descendants())
    except Exception:
        descendants = []
    combos = [
        item for item in descendants
        if _control_type_name(item) == "combobox"
        and _uia_label(item).casefold().rstrip(":").startswith("save as type")
    ]
    if not combos:
        return {}
    combo = combos[0]
    try:
        current_value = str(combo.iface_value.CurrentValue or "")
    except Exception:
        current_value = _uia_label(combo)
    current_item = ""
    try:
        items = list(combo.descendants(control_type="ListItem"))
    except Exception:
        try:
            items = list(combo.descendants())
        except Exception:
            items = []
    option_items = [
        item for item in items
        if _control_type_name(item) in {"listitem", "dataitem", "option"}
    ]
    for item in option_items:
        try:
            if bool(item.iface_selection_item.CurrentIsSelected):
                current_item = _uia_label(item)
                break
        except Exception:
            continue
    selected_text = current_item or current_value or _uia_label(combo)
    if extension in {"." + ext.casefold() for ext in re.findall(r"\*\.([A-Za-z0-9]{1,8})", selected_text)}:
        return {"file_type": selected_text[:120]}

    # File type choices in standard dialogs are often virtualized until their combo opens.
    try:
        expand = combo.iface_expand_collapse
        expand.Expand()
        time.sleep(0.08)
        descendants = list(window.descendants())
        option_items = list(combo.descendants(control_type="ListItem"))
    except Exception:
        pass

    # Some providers expose only the selected entry under the collapsed combo and expose the
    # available file types as dialog descendants. Merge those visible option nodes as well.
    known_items = {id(item) for item in option_items}
    option_items.extend(
        item for item in descendants
        if id(item) not in known_items
        and _control_type_name(item) in {"listitem", "dataitem", "option"}
        and _uia_label(item)
        and re.search(r"\*\.[A-Za-z0-9]{1,8}", _uia_label(item))
    )
    matching = next((item for item in option_items if extension in {
        "." + ext.casefold() for ext in re.findall(r"\*\.([A-Za-z0-9]{1,8})", _uia_label(item))
    }), None)
    if matching is None:
        try:
            combo.iface_expand_collapse.Collapse()
        except Exception:
            pass
        return {"file_type_mismatch": True, "file_type": selected_text[:120], "requested_extension": extension}
    wanted = _uia_label(matching)
    try:
        perform_uia_action(window, combo, {"op": "select_option", "values": [wanted]})
    except Exception:
        pass
    try:
        selected_value = str(combo.iface_value.CurrentValue or "")
    except Exception:
        selected_value = _uia_label(combo)
    try:
        selected_items = list(combo.descendants(control_type="ListItem"))
    except Exception:
        selected_items = []
    actual_item = next((
        _uia_label(item) for item in selected_items
        if _selected_state(item) is True
    ), "")
    actual = actual_item or selected_value or wanted
    if extension in {"." + ext.casefold() for ext in re.findall(r"\*\.([A-Za-z0-9]{1,8})", actual)}:
        # Expanding/selecting the format combo moves keyboard focus away from File name. Restore
        # the filename field so an immediately following Enter submits the Save As dialog.
        try:
            filename_control.set_focus()
        except Exception:
            _input_click_control(filename_control, window)
        return {"file_type": actual[:120]}
    return {"file_type_mismatch": True, "file_type": actual[:120], "requested_extension": extension}


def _read_clipboard_text(limit: int = 4000) -> str:
    """Best-effort Unicode clipboard text read; empty when the clipboard holds no text."""
    try:
        import ctypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        if not user32.OpenClipboard(None):
            return ""
        try:
            handle = user32.GetClipboardData(13)  # CF_UNICODETEXT
            if not handle:
                return ""
            locked = kernel32.GlobalLock(handle)
            if not locked:
                return ""
            try:
                return ctypes.wstring_at(locked)[:limit]
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    except Exception:
        return ""


DOCUMENT_SEARCH_NODES = 600
DOCUMENT_SEARCH_SECONDS = 3.0
DOCUMENT_SEARCH_SKIP = frozenset({
    "List", "ListItem", "DataGrid", "DataItem", "Table", "Tree", "TreeItem", "Menu", "MenuBar",
    "MenuItem", "ToolBar", "Header", "HeaderItem", "TitleBar", "ScrollBar", "StatusBar",
})


def _surface_document_control(window: Any) -> Any | None:
    """The main text-bearing control of a surface — what a user means by 'the document'.

    Refless read_text targets the largest Edit/Document descendant exposing a text pattern; surfaces
    without one (Explorer, dialogs) legitimately report no target rather than guessing at panes.
    Navigate incrementally: even children() can materialize thousands of Event Viewer rows before
    returning. These budgets bound work between provider calls, not an individual hung COM call.
    Never return a partial search winner when a budget expires; a larger editor may remain unseen.
    """
    deadline = time.monotonic() + DOCUMENT_SEARCH_SECONDS
    visited = 0

    def check_budget(*, navigating: bool = False) -> None:
        reason = "time" if time.monotonic() >= deadline else (
            "nodes" if navigating and visited >= DOCUMENT_SEARCH_NODES else None
        )
        if reason is not None:
            raise AdapterError(
                "timeout", "the readable text control search exhausted its budget; pass an explicit ref",
                recovery={"document_search": {
                    "budget_exhausted": reason, "nodes": visited,
                    "node_limit": DOCUMENT_SEARCH_NODES, "seconds_limit": DOCUMENT_SEARCH_SECONDS,
                }},
            )

    try:
        from pywinauto import uia_defines

        iuia = uia_defines.IUIA()
        walker = iuia.iuia.ControlViewWalker
        root = window.element_info.element
    except Exception as exc:
        raise AdapterError("unavailable", "the readable text control search is unavailable; pass an explicit ref") from exc

    def incomplete(exc: Exception) -> NoReturn:
        check_budget()
        raise AdapterError(
            "unavailable", "the readable text control search was interrupted; pass an explicit ref",
        ) from exc

    best = None
    best_area = 0
    best_type = ""
    queue = deque([root])
    while queue:
        check_budget(navigating=True)
        parent = queue.popleft()
        try:
            child = walker.GetFirstChildElement(parent)
        except Exception as exc:
            incomplete(exc)
        check_budget()
        while child:
            check_budget(navigating=True)
            visited += 1
            try:
                control_type = iuia.known_control_type_ids.get(int(child.CurrentControlType), "")
            except Exception as exc:
                incomplete(exc)
            check_budget()
            if control_type in ("Document", "Edit"):
                try:
                    wrapper = _uia_wrapper_for_element(child)
                    check_budget()
                    document = _text_pattern_document_range(wrapper)
                    check_budget()
                    rect = wrapper.rectangle() if document is not None else None
                    check_budget()
                    area = max(0, int(rect.width())) * max(0, int(rect.height())) if rect is not None else 0
                except AdapterError:
                    raise
                except Exception as exc:
                    incomplete(exc)
                check_budget()
                if area > best_area or (area > 0 and area == best_area and control_type == "Document" and best_type == "Edit"):
                    best = wrapper
                    best_area = area
                    best_type = control_type
            # Editors can contain another Document/Edit. Only prune row/command containers.
            if control_type not in DOCUMENT_SEARCH_SKIP:
                queue.append(child)
            check_budget(navigating=True)
            try:
                child = walker.GetNextSiblingElement(child)
            except Exception as exc:
                incomplete(exc)
            check_budget()
    check_budget()
    return best


def _replace_text_in_control(window: Any, control: Any, find: str, text: str) -> dict[str, Any]:
    """Select exactly one substring through the UIA text pattern and replace it with real keyboard input.

    Surgical replacement is the operation a GUI user performs with find-and-replace or careful selection;
    without it agents retype whole documents or fight error-prone keyboard selection, which was the dominant
    call-count driver in cross-app editing tasks. The selection is verified before typing so a stale or
    missing match never silently corrupts the document.
    """
    document = _text_pattern_document_range(control)
    if document is None:
        if not find:
            # Plain dialog edit controls (the 7-Zip destination field and kin) expose only the Value
            # pattern, never the Text pattern. Whole-content replacement degrades cleanly to select-all
            # typing — exactly what agents hand-roll at the cost of an error turn plus a retry cycle.
            try:
                current = _control_text_content(control)
            except Exception:
                current = ""
            if current.endswith(("\r", "\n")) and text and not text.endswith(("\r", "\n")):
                text += "\n"
            outcome = _type_text_with_input(window, control, text, True, False)
            return {"method": "select-all keyboard replacement", "structure_mutating": False,
                    **{key: value for key, value in outcome.items() if key not in {"method", "structure_mutating"}}}
        raise AdapterError("not_actionable", "the target exposes no UIA text pattern; use find-and-replace or manual selection")
    trailing_note: str | None = None
    if not find:
        # Whole-document rewrite: agents reach for replace_text with only the new content when the
        # intent is replacing everything, and refusing costs them a recoverable-turn detour.
        found = document
        # A document that ends with a newline must still end with one afterwards: the final-newline
        # byte is invisible in every readback, and its loss was the measured cause of merge-and-save
        # checker failures. Preserve it and disclose, never silently drop it.
        try:
            current = _control_text_content(control)
        except Exception:
            current = ""
        if current.endswith(("\r", "\n")) and text and not text.endswith(("\r", "\n")):
            text += "\n"
            trailing_note = "preserved trailing newline"
        elif not current.endswith(("\r", "\n")) and text.endswith(("\r", "\n")):
            trailing_note = "replacement adds a trailing newline the document did not have"
    else:
        found = _text_range_find(document, find)
    if found is None and "\n" in find:
        # Windows edit controls terminate lines with a bare carriage return; callers naturally write
        # the LF they see in files, so an exact LF-only needle never matches a CR-delimited document.
        found = _text_range_find(document, find.replace("\n", "\r"))
    if found is None and "\r" in find:
        found = _text_range_find(document, find.replace("\r", "\n"))
    if found is None:
        raise AdapterError("not_found", f"the text {find[:60]!r} does not occur in the target control")
    try:
        found.Select()
    except Exception as exc:
        raise AdapterError("action_failed", f"the matching text range could not be selected: {exc}") from exc
    time.sleep(0.05)
    # Real keyboard input into the live selection replaces exactly the selected range. Reuse the foreground
    # discipline of ordinary typing; never select-all here — the whole point is sparing the rest of the text.
    target = control
    sequence = _type_keys_literal(text)
    try:
        try:
            control.set_focus()
        except Exception:
            pass
        handle = _window_handle(window)
        if handle is None or foreground_window_handle() != handle:
            try:
                activate_uia_window(window)
            except Exception:
                pass
        # Foreground switches complete asynchronously; a fixed immediate check races the window manager
        # and refuses input that would have landed a few dozen milliseconds later.
        deadline = time.monotonic() + 0.8
        while handle is not None and foreground_window_handle() != handle and time.monotonic() < deadline:
            time.sleep(0.05)
        if handle is None or foreground_window_handle() != handle:
            raise AdapterError("unavailable", "the target window did not receive foreground focus; text input is refused")
        if sequence:
            if not (text and _paste_text_preserving_clipboard(target, text)):
                _send_key_sequence(target, sequence)
    except AdapterError:
        raise
    except Exception as exc:
        raise AdapterError("action_failed", str(exc)) from exc
    # Blind typing earns no trust: agents were burning a verification screenshot after every
    # replacement (and screenshots dominate token cost). Read the control back and report exactly
    # what landed; a dropped-character mismatch surfaces here instead of in a later checker failure.
    # Keystrokes are queued atomically but the editor applies them asynchronously; scale the
    # readback wait with payload length so long replacements do not verify against partial text.
    time.sleep(min(1.0, 0.1 + 0.01 * len(text)))
    evidence: dict[str, Any] = {}
    try:
        content = _control_text_content(control)
        evidence["verified"] = text in content if text else find not in content
        anchor = text if text else ""
        if anchor and anchor in content:
            at = content.index(anchor)
            evidence["context"] = content[max(0, at - 40): at + len(anchor) + 40]
        elif not evidence["verified"]:
            evidence["content_head"] = content[:200]
    except Exception:
        pass
    receipt: dict[str, Any] = {"method": "UIA TextPattern select + SendInput replacement", "structure_mutating": False, **evidence}
    if trailing_note:
        receipt["trailing_newline"] = trailing_note
    return receipt


def _type_grid_cell(window: Any, grid: Any, action: dict[str, Any]) -> dict[str, Any]:
    """Address one UIA GridPattern cell by 1-based row/column and confirm the written value."""
    row, column = action.get("row"), action.get("column")
    if isinstance(row, bool) or not isinstance(row, int) or row < 1:
        raise AdapterError("invalid_argument", "grid cell row must be a positive 1-based integer")
    if isinstance(column, bool) or not isinstance(column, int) or column < 1:
        raise AdapterError("invalid_argument", "grid cell column must be a positive 1-based integer")
    text = str(action.get("text", ""))
    try:
        cell = grid.iface_grid.GetItem(row - 1, column - 1)
        control = _uia_wrapper_for_element(cell)
    except Exception as exc:
        raise AdapterError("not_actionable", f"UIA grid has no cell at row {row}, column {column}: {exc}") from exc
    try:
        before = _control_text_content(control)
    except AdapterError:
        before = ""
    written = False
    try:
        value = control.iface_value
        if not bool(getattr(value, "CurrentIsReadOnly", False)):
            value.SetValue(text)
            written = True
    except Exception:
        written = False
    if not written:
        result = _type_text_with_input(window, control, text, True, False)
    else:
        time.sleep(0.1)
        result = {"method": "GridPattern.GetItem + ValuePattern.SetValue"}
    try:
        actual = _control_text_content(control)
    except AdapterError as exc:
        raise AdapterError("action_failed", f"grid cell row {row}, column {column} has no readable value after typing") from exc
    normalize = lambda value: " ".join(value.split())
    before_value, actual_value, wanted_value = map(normalize, (before, actual, text))
    if text and not actual_value:
        raise AdapterError("action_failed", f"grid cell row {row}, column {column} is empty after typing")
    if actual_value == wanted_value:
        return {**result, "written": True, "readback": {"value": actual}, "verified": True}
    if actual_value != before_value:
        return {**result, "written": True, "readback": {"value": actual}, "verified": False}
    raise AdapterError("action_failed", f"grid cell row {row}, column {column} did not change after typing")


def perform_uia_action(window: Any, control: Any | None, action: dict[str, Any], element: Element | None = None, target_control: Any | None = None, target_point: tuple[int, int] | None = None) -> dict[str, Any]:
    """Dispatch one validated action through UIA control patterns on duck-typed pywinauto wrappers."""
    op = str(action.get("op", ""))

    if op == "click":
        if control is None:
            raise AdapterError("invalid_argument", "click requires a node reference")
        is_button = element is not None and (element.role == "button" or element.tag.casefold() in {"button", "splitbutton"})
        if is_button:
            native = _native_button_click(control)
            if native is not None:
                return native
        is_menuitem = element is not None and (element.role == "menuitem" or element.tag.casefold() in {"menuitem", "menuitemradio", "menuitemcheckbox"})
        # Input-first activation for every desktop click. Two wedge mechanisms make Invoke dangerous:
        # a modal-opening handler never returns (client side), and a hung provider call serializes the
        # target process's UIA queue for every later request (server side, seen in Task Manager). A
        # physical click at the validated element's own frame is what the user does, returns to the
        # message loop immediately, and cannot poison either side; the click point is derived from the
        # re-resolved element, never from free-form coordinates. Invoke remains only for elements with
        # no visible frame.
        additive = bool(action.get("additive"))
        row_like = False
        if additive:
            try:
                row_like = str(control.element_info.control_type or "").casefold() in {"listitem", "dataitem", "treeitem"}
            except Exception:
                row_like = False
        button = str(action.get("button", "left") or "left").casefold()
        if button not in {"left", "right", "middle"}:
            raise AdapterError("invalid_argument", f"click button must be left, right or middle, not {button!r}")
        try:
            clicks = int(action.get("clicks", 1) or 1)
        except (TypeError, ValueError):
            clicks = 1
        clicks = max(1, min(clicks, 3))
        input_click = _input_click_control(control, window, additive=additive, button=button, clicks=clicks)
        if input_click is not None:
            out = {**input_click, "method": input_click["method"] + (" additive" if additive else "") + (" menuitem" if is_menuitem else "")}
            if additive:
                out["structure_mutating"] = not row_like
            return out
        try:
            return _invoke_control(window, control)
        except AdapterError as exc:
            if exc.code != "not_actionable":
                raise
            fallback = _input_click_control(control, window)
            if fallback is not None:
                return fallback
            # Text labels and decorative children often do not expose Invoke themselves while their
            # enclosing action link/list item does. Try only a nearby actionable parent, never a pane
            # or root, before returning not_actionable to the caller.
            parent = _parent_action_control(control)
            if parent is not None:
                try:
                    return _invoke_control(window, parent)
                except AdapterError as parent_error:
                    if parent_error.code != "not_actionable":
                        raise
                parent_click = _input_click_control(parent, window)
                if parent_click is not None:
                    return parent_click
            pointer = _pointer_click_control(control)
            if pointer is not None:
                return pointer
            raise

    if op == "drag":
        if control is None or (target_control is None and target_point is None):
            raise AdapterError("invalid_argument", "drag requires a source reference and a target reference or point")
        return _perform_uia_drag(control, target_control, target_point)

    if op == "type":
        text = str(action.get("text", ""))
        if "row" in action or "column" in action:
            if control is None:
                raise AdapterError("invalid_argument", "grid cell typing requires the grid ref")
            return _type_grid_cell(window, control, action)
        if element is not None and element.role == "slider":
            if control is None:
                raise AdapterError("invalid_argument", "type requires a node reference")
            try:
                value = float(text)
            except ValueError as exc:
                raise AdapterError("invalid_argument", "a slider value must be numeric") from exc
            _pattern(control, "iface_range_value").SetValue(value)
            return {"method": "RangeValue.SetValue"}
        if control is not None:
            try:
                iface = control.iface_value
                if bool(getattr(iface, "CurrentIsReadOnly", False)):
                    raise AdapterError("disabled", "the target value is read-only")
            except AdapterError:
                raise
            except Exception:
                pass
        # Refless type defaults to insert, never replace: CTRL+A against an unknown focus target is
        # destructive on grids and canvases, so select-all only fires when replace is explicit AND the
        # focused control is a genuine text editor (enforced inside _type_text_with_input).
        if control is not None and "replace" not in action and ("\n" in text or "\r" in text):
            raise AdapterError(
                "invalid_argument",
                "multi-line type requires an explicit replace:true or replace:false; omitting it once silently wiped whole documents — say which you mean",
            )
        replace = bool(action.get("replace", control is not None))
        result = _type_text_with_input(window, control, text, replace, bool(action.get("submit", False)))
        if control is not None:
            result.update(_file_dialog_type_after_filename_write(window, control, text))
        return result

    if op == "select":
        if control is None:
            raise AdapterError("invalid_argument", "select requires a node reference")
        # Selection is what a user click does, so prefer occlusion-checked input: a synchronous
        # SelectionItem.Select into a churning provider (Task Manager refreshes rows continuously)
        # can hang server-side, and a hung provider call serializes every later UIA request into
        # that process — the session-wide wedge seen in the v2 matrix. Input returns immediately.
        additive = bool(action.get("additive"))
        # Row-item selection flips a state property without restructuring the tree (unlike tab or
        # tree-node selection, which swaps visible content). The batch machinery uses this to skip
        # a full re-extraction per ctrl+click step — the dominant cost in multi-select flows.
        row_like = False
        try:
            row_like = str(control.element_info.control_type or "").casefold() in {"listitem", "dataitem", "treeitem"} and "tab" not in str(getattr(control.element_info, "class_name", "") or "").casefold()
        except Exception:
            row_like = False
        # Combo popup options are the fragile case: Qt above all can show the selection in the list
        # while the combo's own value never updates, and the discard is invisible until the task
        # checker fails. Verify honestly — snapshot every combo value in the window before the
        # dispatch, re-read after, and say exactly what committed.
        popup_option = _control_lives_in_popup(control)
        combos_before = _window_combo_values(window) if popup_option else {}

        def _with_combo_verification(outcome: dict[str, Any]) -> dict[str, Any]:
            if not popup_option:
                return outcome
            try:
                time.sleep(0.2)
                after = _window_combo_values(window)
                changed = {label: value for label, value in after.items() if combos_before.get(label) != value}
                if changed:
                    label, value = next(iter(changed.items()))
                    return {**outcome, "verified": True, "verification": f"combo {label!r} now reads {value!r}"}
                selected_text = ""
                try:
                    selected_text = str(control.window_text() or getattr(control.element_info, "name", "") or "")
                except Exception:
                    pass
                if selected_text and any(value.strip().casefold() == selected_text.strip().casefold() for value in after.values()):
                    label = next(lbl for lbl, value in after.items() if value.strip().casefold() == selected_text.strip().casefold())
                    return {**outcome, "verified": True, "verification": f"combo {label!r} reads {selected_text!r}"}
                return {**outcome, "unverified": "no combobox value changed; the selection likely did not commit — try select_option on the combo itself or arrow keys + ENTER"}
            except Exception:
                return outcome

        input_first = _input_click_control(control, window, additive=additive)
        if input_first is not None:
            # Combo/dropdown popups commit on Enter, not merely on selection: a click that leaves the
            # popup open (Qt above all) selects in the list without committing the combo value, and a
            # later click elsewhere dismisses the popup — discarding the selection entirely. VLC's
            # continue-playback was the measured case: the value only reached vlcrc when VLC happened
            # to exit with the popup state still in memory. If any popup is still open right after the
            # click, commit it explicitly.
            if popup_option:
                try:
                    time.sleep(0.15)
                    from grounder.extract.uia import enum_open_popup_menu_hwnds
                    if enum_open_popup_menu_hwnds():
                        import ctypes
                        ctypes.windll.user32.keybd_event(0x0D, 0, 0, 0)  # VK_RETURN down
                        ctypes.windll.user32.keybd_event(0x0D, 0, 2, 0)  # KEYEVENTF_KEYUP
                        input_first = {**input_first, "popup_commit": "enter"}
                except Exception:
                    pass
            if row_like and not additive:
                selected = _selected_state(control)
                if selected is False:
                    # A click can leave keyboard focus on a sibling pane without selecting the
                    # row (Registry Editor's value list showed this repeatedly). Use the provider
                    # pattern only after the cheaper real click failed its own selected-state readback.
                    try:
                        iface = _pattern(control, "iface_selection_item")
                        outcome = _guarded_provider_call(window, control, "SelectionItem.Select", iface.Select)
                        selected = _selected_state(control)
                        if selected is True:
                            return {**outcome, "selected": True, "verified": True, "method": "SelectionItem.Select verified"}
                    except AdapterError:
                        pass
                return {
                    **input_first,
                    "method": input_first["method"] + " select",
                    "selected": selected,
                    "verified": selected is True,
                    **({"verification": "the row did not read back selected after click and SelectionItem.Select"} if selected is False else {}),
                }
            return _with_combo_verification({**input_first, "method": input_first["method"] + (" additive select" if additive else " select"), "structure_mutating": not row_like})
        try:
            iface = _pattern(control, "iface_selection_item")
            return _with_combo_verification(_guarded_provider_call(window, control, "SelectionItem.Select", iface.Select))
        except AdapterError as exc:
            if exc.code != "not_actionable":
                raise
            fallback = _input_click_control(control, window)
            if fallback is not None:
                return _with_combo_verification({**fallback, "method": fallback["method"] + " select"})
            raise

    if op == "read_text":
        if control is None:
            control = _surface_document_control(window)
        if control is None:
            raise AdapterError("not_actionable", "the surface exposes no readable text control; pass an explicit ref")
        content = _control_text_content(control)
        # Trailing-newline state decides whether save-and-diff checkers pass; a bare text blob hides
        # it, and merge-then-save tasks were failing on exactly that invisible difference.
        return {"method": "UIA text read", "text": content, "structure_mutating": False,
                "ends_with_newline": content.endswith(("\n", "\r")), "line_count": len(content.splitlines())}

    if op == "rename":
        if control is None:
            raise AdapterError("invalid_argument", "rename requires a node reference", pre_dispatch=True)
        return _rename_inline_item(window, control, action, element)

    if op == "replace_text":
        if control is None:
            raise AdapterError("invalid_argument", "replace_text requires a node reference")
        find = str(action.get("find", ""))
        text = str(action.get("text", ""))
        result = _replace_text_in_control(window, control, find, text)
        result.update(_file_dialog_type_after_filename_write(window, control, text))
        return result

    if op == "set_checked":
        if control is None:
            raise AdapterError("invalid_argument", "set_checked requires a node reference")
        desired = bool(action.get("checked"))
        is_radio = element is not None and element.role == "radio"
        if is_radio:
            selected = _selected_state(control)
            if selected and not desired:
                raise AdapterError("unsupported", "a checked radio button cannot be unchecked directly")
            if not selected:
                _pattern(control, "iface_selection_item").Select()
                return {"method": "SelectionItem.Select radio"}
            return {"method": "already-set"}
        iface = _pattern(control, "iface_toggle")
        if _toggle_state(control) == int(desired):
            return {"method": "already-set"}
        for _ in range(2):
            outcome = _guarded_provider_call(window, control, "Toggle", iface.Toggle)
            if outcome.get("async"):
                return outcome
            if _toggle_state(control) == int(desired):
                return {"method": "Toggle"}
        raise AdapterError("action_failed", "Toggle did not reach the requested checked state")

    if op == "expand":
        if control is None:
            raise AdapterError("invalid_argument", "expand requires a node reference")
        # Leaf nodes carry no expandable content: ExpandCollapseState.LeafNode (3) — or the pattern
        # itself being absent on a leaf — is a truthful answer, not a COM error. Agents were burning
        # recovery turns on the raw -2146233079 failure the provider raises here.
        try:
            iface_probe = control.iface_expand_collapse
            try:
                state_value = int(iface_probe.CurrentExpandCollapseState)
            except Exception:
                state_value = -1
            if state_value == 3:
                return {"method": "already a leaf", "structure_mutating": False}
        except Exception:
            pass
        try:
            iface = _pattern(control, "iface_expand_collapse")
        except AdapterError as exc:
            try:
                children = control.children()
            except Exception:
                children = []
            if not children:
                return {"method": "already a leaf", "structure_mutating": False}
            raise exc
        if action.get("expanded"):
            return _guarded_provider_call(window, control, "ExpandCollapse.Expand", iface.Expand)
        return _guarded_provider_call(window, control, "ExpandCollapse.Collapse", iface.Collapse)

    if op == "scroll":
        return _perform_uia_scroll(window, control, action)

    if op == "select_option":
        if control is None:
            raise AdapterError("invalid_argument", "select_option requires a node reference")
        raw_values = action.get("values") or []
        values = [str(v) for v in (raw_values if isinstance(raw_values, list) else [raw_values]) if str(v).strip()]
        if not values:
            raise AdapterError("invalid_argument", "select_option requires at least one value")
        wanted = values[0]
        include_diagnostics = action.get("_include_uia_diagnostics") is True
        select_diagnostics: dict[str, Any] = {}
        keyboard_diagnostics: list[str] = []

        def _with_select_diagnostics(outcome: dict[str, Any]) -> dict[str, Any]:
            if include_diagnostics:
                select_diagnostics["keyboard"] = list(keyboard_diagnostics)
                outcome["diagnostics"] = select_diagnostics
            return outcome

        ctype = ""
        try:
            ctype = str(control.element_info.control_type or "").casefold()
        except Exception:
            pass
        if ctype != "combobox":
            # A direct option/row target uses the ordinary select machinery.
            input_first = _input_click_control(control, window)
            if input_first is not None:
                return {**input_first, "method": input_first["method"] + " option select"}
            iface = _pattern(control, "iface_selection_item")
            return _guarded_provider_call(window, control, "SelectionItem.Select", iface.Select)

        def _combo_display() -> str:
            try:
                value = control.iface_value.CurrentValue
                return "" if value is None else str(value)
            except Exception:
                # Some non-Qt providers expose the combo text without ValuePattern.
                try:
                    return str(control.window_text() or "")
                except Exception:
                    return ""

        def _ui_name(item: Any) -> str:
            try:
                return " ".join(str(item.window_text() or getattr(item.element_info, "name", "")).split())
            except Exception:
                return ""

        def _item_ancestor_names(item: Any) -> list[str]:
            names = []
            parent = item
            for _ in range(4):
                try:
                    parent = parent.parent()
                except Exception:
                    break
                if parent is None:
                    break
                name = _ui_name(parent)
                if name:
                    names.append(name)
            return names

        def _belongs_to_combo_option_list(item: Any) -> bool:
            combo_label = _ui_name(control).casefold().removesuffix(" down")
            if not combo_label:
                return False
            return any(combo_label in name.casefold() for name in _item_ancestor_names(item))

        def _combo_options(*, include_contextual: bool = False) -> list[Any]:
            # Merge rather than short-circuit: collapsed Qt combos can expose a partial item list
            # (often only the current value), and returning it early shadows the open popup's real
            # items — the measured cause of "option did not appear" on VLC preferences combos.
            items: list[Any] = []
            seen: set[int] = set()

            def _add(candidates: list[Any]) -> None:
                for item in candidates:
                    try:
                        key = int(item.element_info.element.CurrentNativeWindowHandle or 0) or id(item)
                    except Exception:
                        key = id(item)
                    if key in seen:
                        continue
                    seen.add(key)
                    items.append(item)

            try:
                direct_items = list(control.descendants(control_type="ListItem"))
                if include_contextual:
                    direct_items = [item for item in direct_items if _belongs_to_combo_option_list(item)]
                _add(direct_items)
            except Exception:
                pass
            # Qt dropdowns live in their own popup top-levels rather than under the combo.
            try:
                pid = int(control.element_info.element.CurrentProcessId)
                from pywinauto import Desktop
                for candidate in Desktop(backend="uia").windows():
                    try:
                        if int(candidate.process_id()) != pid:
                            continue
                        cls = str(candidate.class_name() or "")
                        if _popup_window_class(cls) or "QWindow" in cls or cls == "#32768":
                            _add(list(candidate.descendants(control_type="ListItem")))
                        elif include_contextual:
                            # Qt may expose a combo's items under the app's main window with
                            # popup-relative rectangles. Only trust the combo-specific context
                            # chain; never infer ownership from a matching label alone.
                            candidate_items = list(candidate.descendants(control_type="ListItem"))
                            _add([item for item in candidate_items if _belongs_to_combo_option_list(item)])
                    except Exception:
                        continue
            except Exception:
                pass
            return items

        def _match_option() -> Any | None:
            wanted_cf = " ".join(wanted.split()).casefold()
            for item in _combo_options():
                try:
                    label = " ".join(str(item.window_text() or getattr(item.element_info, "name", "")).split()).casefold()
                except Exception:
                    continue
                if label == wanted_cf:
                    return item
            return None

        before = _combo_display()
        if before.strip().casefold() == wanted.strip().casefold():
            return _with_select_diagnostics({"method": "already-set", "value": before})

        def _qt_combo() -> bool:
            # Qt popups live in their own QWindow-class top-levels; the process scan doubles as the
            # Qt detector. Keyboard-first applies to Qt combos everywhere — VLC measured — because
            # their synthetic-click commits silently discard.
            try:
                cls = str(getattr(control.element_info, "class_name", "") or "")
                if "QWindow" in cls or cls.startswith("Qt"):
                    return True
            except Exception:
                pass
            try:
                pid = int(control.element_info.element.CurrentProcessId)
                from pywinauto import Desktop
                for candidate in Desktop(backend="uia").windows():
                    try:
                        if int(candidate.process_id()) == pid and "QWindow" in str(candidate.class_name() or ""):
                            return True
                    except Exception:
                        continue
            except Exception:
                pass
            return False

        def _ordered_option_labels() -> list[str]:
            labels: list[str] = []
            for item in _combo_options():
                try:
                    label = " ".join(str(item.window_text() or getattr(item.element_info, "name", "")).split()).casefold()
                except Exception:
                    continue
                if label and label not in labels:
                    labels.append(label)
            return labels

        def _expand_collapse_pattern() -> Any | None:
            try:
                return _pattern(control, "iface_expand_collapse")
            except AdapterError:
                return None

        def _is_expanded() -> bool:
            pattern = _expand_collapse_pattern()
            if pattern is None:
                return False
            try:
                return int(pattern.CurrentExpandCollapseState) == 1
            except Exception:
                return False

        def _pointer_option_commit() -> dict[str, Any] | None:
            pointer_diag: dict[str, Any] = {}
            if include_diagnostics:
                select_diagnostics["pointer"] = pointer_diag
            try:
                rect = control.rectangle()
                if int(rect.right) <= int(rect.left) or int(rect.bottom) <= int(rect.top):
                    return None
                center = (int((int(rect.left) + int(rect.right)) / 2), int((int(rect.top) + int(rect.bottom)) / 2))
                if include_diagnostics:
                    pointer_diag["combo_rect"] = [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)]
                    pointer_diag["combo_click_point"] = list(center)
                    pointer_diag["foreground_before_combo_click"] = _uia_foreground_info()
                _mouse_click_at_point(center)
                if include_diagnostics:
                    pointer_diag["foreground_after_combo_click"] = _uia_foreground_info()
            except Exception:
                return None
            popup_rows: list[dict[str, Any]] = []
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                popup_rows, popup_item = _owned_option_popup_details(control, wanted)
                if include_diagnostics:
                    pointer_diag["popup_windows"] = popup_rows
                combo_rect = pointer_diag.get("combo_rect")
                if combo_rect is None:
                    try:
                        current_rect = control.rectangle()
                        combo_rect = [int(current_rect.left), int(current_rect.top), int(current_rect.right), int(current_rect.bottom)]
                    except Exception:
                        combo_rect = []
                popup = _popup_adjacent_to_combo(popup_rows, combo_rect)
                if popup is not None:
                    break
                time.sleep(0.05)
            else:
                return None

            # Qt exposes the open popup as a tiny top-level window but leaves its option
            # ListItems under the main window with popup-relative rectangles. After a real
            # click, focus may finally move to the combo even when SetFocus did not. Use its
            # own option list only after proving the adjacent same-process popup opened.
            if _combo_has_keyboard_focus(control, wanted):
                options = _combo_options(include_contextual=True)
                labels: list[str] = []
                for option in options:
                    label = _ui_name(option).casefold()
                    if label and label not in labels:
                        labels.append(label)
                if include_diagnostics:
                    pointer_diag["context_option_labels"] = list(labels)
                current = _combo_display().strip().casefold()
                target = " ".join(wanted.split()).casefold()
                if current in labels and target in labels:
                    delta = labels.index(target) - labels.index(current)
                    arrow = "{DOWN}" if delta > 0 else "{UP}"
                    try:
                        for _ in range(abs(delta)):
                            if not _combo_has_keyboard_focus(control, wanted):
                                keyboard_diagnostics.append("focus-mismatch-after-popup-open")
                                break
                            _send_key_sequence(control, arrow, vk_packet=False)
                        else:
                            if not _combo_has_keyboard_focus(control, wanted):
                                keyboard_diagnostics.append("focus-mismatch-before-popup-enter")
                            else:
                                _send_key_sequence(control, "{ENTER}", vk_packet=False)
                                deadline = time.monotonic() + 1.2
                                while time.monotonic() < deadline:
                                    display = _combo_display().strip()
                                    if display.casefold() == target:
                                        if include_diagnostics:
                                            pointer_diag["selection_path"] = "focused_combo_popup_keys"
                                            pointer_diag["readback"] = display
                                        return _with_select_diagnostics({
                                            "method": "combobox pointer-open keyboard select",
                                            "value": display,
                                            "verified": True,
                                        })
                                    time.sleep(0.06)
                    except Exception as exc:
                        keyboard_diagnostics.append(f"pointer-open-key-exception:{type(exc).__name__}")

            # Some Qt providers never expose keyboard focus. Their option rectangles are
            # relative to the popup, so map only the target combo's contextual item into the
            # adjacent popup. Never click a same-label item from another combo's hidden list.
            fallback_options = _combo_options(include_contextual=True)
            if include_diagnostics:
                pointer_diag["context_option_labels"] = [_ui_name(candidate) for candidate in fallback_options]
            item = popup_item or next((candidate for candidate in fallback_options
                                       if _ui_name(candidate).casefold() == " ".join(wanted.split()).casefold()), None)
            if item is None:
                return None
            try:
                item_rect = item.rectangle()
                item_bounds = [int(item_rect.left), int(item_rect.top), int(item_rect.right), int(item_rect.bottom)]
                click_point = _popup_option_click_point(item_bounds, popup["rect"])
                if click_point is None:
                    return None
                if include_diagnostics:
                    pointer_diag["wanted_item_rect"] = item_bounds
                    pointer_diag["wanted_item_click_point"] = list(click_point)
                    pointer_diag["foreground_before_item_click"] = _uia_foreground_info()
                _mouse_click_at_point(click_point)
                if include_diagnostics:
                    pointer_diag["foreground_after_item_click"] = _uia_foreground_info()
            except Exception:
                return None
            deadline = time.monotonic() + 1.2
            while time.monotonic() < deadline:
                display = _combo_display().strip()
                if display.casefold() == wanted.strip().casefold():
                    if include_diagnostics:
                        pointer_diag["readback"] = display
                    return _with_select_diagnostics({"method": "combobox pointer popup select", "value": display, "verified": True})
                time.sleep(0.06)
            if include_diagnostics:
                pointer_diag["readback"] = _combo_display()
            return _with_select_diagnostics({
                "method": "combobox pointer popup select",
                "value": _combo_display(),
                "verified": False,
                "verification": "the combo value did not match the requested option after clicking its popup item",
                "next_call": {"tool": "act", "arguments": {"action": {"op": "read_text", "ref": action.get("ref")}}},
            })

        _kbd_first_bailed = [False]
        _kbd_diag = keyboard_diagnostics

        def _keyboard_first_commit() -> dict[str, Any] | None:
            # Arrow-key commit on the focused collapsed combo — the sequence agents end up performing
            # by hand on VLC (measured in production transcripts). Qt5 SelectionItem.Select() is a
            # silent no-op and popup enumeration races the ephemeral surface, but iface_value reads
            # reliably and the collapsed tree exposes the full item list, so the index delta is
            # computable up front and every step is verifiable against the display value.
            wanted_cf = " ".join(wanted.split()).casefold()

            def _read_display() -> str:
                try:
                    value = control.iface_value.CurrentValue
                    return "" if value is None else str(value).strip()
                except Exception:
                    try:
                        return str(control.window_text() or "").strip()
                    except Exception:
                        return ""

            def _popup_open() -> bool:
                return _is_expanded() or _owned_option_popup(control, wanted)

            handle = _window_handle(window)
            try:
                control.set_focus()
            except Exception:
                pass
            if handle is None or foreground_window_handle() != handle:
                try:
                    activate_uia_window(window)
                except Exception:
                    pass
            if handle is None or foreground_window_handle() != handle:
                _kbd_diag.append("foreground-unreachable")
                return None
            try:
                control.set_focus()
            except Exception:
                pass
            time.sleep(0.1)

            if not _combo_has_keyboard_focus(control, wanted):
                _kbd_diag.append("focus-mismatch")
                return None

            def _arrow(vk_token: str) -> None:
                if not _combo_has_keyboard_focus(control, wanted):
                    _kbd_diag.append("focus-mismatch")
                    raise RuntimeError("combo keyboard focus changed")
                _send_key_sequence(control, vk_token, vk_packet=False)
                time.sleep(0.12)

            before_display = _read_display()
            labels = _ordered_option_labels()
            _kbd_diag.append(f"display={before_display!r} labels={len(labels)}")
            moved = False
            try:
                for _round in range(3):
                    display = _read_display()
                    if display.casefold() == wanted_cf:
                        return {"method": "combobox keyboard-first select", "value": display}
                    current_cf = display.casefold()
                    steps = 0
                    direction = "{DOWN}"
                    if labels and wanted_cf in labels and current_cf in labels:
                        delta = labels.index(wanted_cf) - labels.index(current_cf)
                        if delta == 0 and display.casefold() == wanted_cf:
                            return {"method": "combobox keyboard-first select", "value": display}
                        steps = abs(delta)
                        direction = "{DOWN}" if delta > 0 else "{UP}"
                    elif labels and wanted_cf in labels:
                        steps = len(labels) + 2
                        direction = "{DOWN}"
                    else:
                        steps = 24
                        direction = "{DOWN}"
                    if steps == 0:
                        break
                    last = display
                    stall = 0
                    for _ in range(min(steps, 48)):
                        _arrow(direction)
                        now = _read_display()
                        if now.casefold() == wanted_cf:
                            return {"method": "combobox keyboard-first select", "value": now}
                        if now == last:
                            stall += 1
                            if stall >= 2 and not _popup_open():
                                break
                        else:
                            stall = 0
                            moved = True
                            last = now
                    if _popup_open():
                        # A style that opens instead of cycling: the highlight followed the arrows,
                        # ENTER is the commit. Safe only because the popup is confirmed open — in a
                        # preferences dialog a collapsed-combo ENTER would hit the default button.
                        if not _combo_has_keyboard_focus(control, wanted):
                            _kbd_diag.append("focus-mismatch")
                            return None
                        _send_key_sequence(control, "{ENTER}", vk_packet=False)
                        time.sleep(0.2)
                        now = _read_display()
                        if now.casefold() == wanted_cf:
                            return {"method": "combobox keyboard-first select", "value": now,
                                    "verification": "committed via popup ENTER"}
                    if not moved:
                        _kbd_diag.append("no-movement")
                        break
            except Exception as exc:
                _kbd_diag.append(f"exception:{type(exc).__name__}")
                return None
            final = _read_display()
            if final.casefold() == wanted_cf:
                return {"method": "combobox keyboard-first select", "value": final}
            _kbd_diag.append(f"final={final!r}")
            return None

        if _qt_combo():
            outcome = _keyboard_first_commit()
            if outcome is not None:
                return _with_select_diagnostics({**outcome, "verified": True})
            _kbd_first_bailed[0] = True
            if "focus-mismatch" in _kbd_diag:
                outcome = _pointer_option_commit()
                if outcome is not None:
                    return outcome
                return _with_select_diagnostics({
                    "method": "combobox pointer popup select",
                    "value": _combo_display(),
                    "verified": False,
                    "verification": "system focus was not on the combo and pointer popup selection did not verify",
                    "next_call": {"tool": "act", "arguments": {"action": {"op": "read_text", "ref": action.get("ref")}}},
                })

        # Expand and select the actual popup item first. Keyboard navigation is reserved for
        # fallback after the provider selection has been attempted and read back.

        expanded = False
        iface = _expand_collapse_pattern()
        if iface is not None:
            try:
                iface.Expand()
                expanded = True
            except Exception:
                expanded = False
        if not expanded:
            try:
                control.set_focus()
            except Exception:
                pass
            if _combo_has_keyboard_focus(control, wanted):
                _send_key_sequence(control, "%{DOWN}", vk_packet=False)
            else:
                outcome = _pointer_option_commit()
                if outcome is not None:
                    return outcome
                return _with_select_diagnostics({
                    "method": "combobox pointer popup select",
                    "verified": False,
                    "verification": "system focus was not on the combo and pointer popup selection did not verify",
                    "next_call": {"tool": "act", "arguments": {"action": {"op": "read_text", "ref": action.get("ref")}}},
                })
        item = None
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            item = _match_option()
            if item is not None:
                break
            time.sleep(0.05)
        if item is None:
            # The scan evidence is the diagnosis: whether the popup exists at all, what class it
            # carries and which labels were seen. Qt popups failing to open and partial closed-combo
            # lists are indistinguishable without it, and the distinction decides the fix.
            seen_labels: list[str] = []
            try:
                for option in _combo_options()[:8]:
                    try:
                        label = " ".join(str(option.window_text() or getattr(option.element_info, "name", "")).split())
                        if label:
                            seen_labels.append(label[:30])
                    except Exception:
                        continue
            except Exception:
                pass
            evidence = f"; scan saw {len(seen_labels)} items: {seen_labels!r}" if seen_labels else "; scan saw no list items in the combo or any same-process popup window"
            message = f"combobox option {wanted!r} did not appear in the open dropdown{evidence}"
            if include_diagnostics:
                select_diagnostics["keyboard"] = list(keyboard_diagnostics)
                popup_details, _ = _owned_option_popup_details(control, wanted)
                select_diagnostics["popup_windows"] = popup_details
                message += "; diagnostics=" + json.dumps(select_diagnostics, ensure_ascii=False, default=str)
            raise AdapterError("not_found", message)
        # Click the item directly at its own frame: activating the owning window first would dismiss
        # the dropdown before input lands (the Qt commit failure measured on VLC).
        # SelectionItem.Select() before coordinate clicking: the pattern is what agents use
        # successfully through the manual popup path on Qt combos (measured on VLC preferences),
        # while a synthetic click at the UIA-reported item rectangle misses on popups whose frames
        # do not match their rendering. The click remains as the fallback for items with no pattern.
        clicked = False
        try:
            item.iface_selection_item.Select()
            clicked = True
        except Exception:
            clicked = False
        if not clicked:
            try:
                rect = item.rectangle()
                if int(rect.right) > int(rect.left) and int(rect.bottom) > int(rect.top):
                    from pywinauto import mouse
                    mouse.click(coords=(int((int(rect.left) + int(rect.right)) / 2), int((int(rect.top) + int(rect.bottom)) / 2)))
                    clicked = True
            except Exception:
                pass
        # Qt dropdowns commit on Enter, not on the selection click alone: if the display has not
        # adopted the value shortly after the click, commit explicitly while the popup is still open.
        def _combo_still_open() -> bool:
            # Enter must never fire blind into the underlying dialog (it would activate the default
            # button). Commit is only correct while the dropdown is verifiably still open — either the
            # combo itself reports expanded, or a popup window of the owning process is still up.
            if _is_expanded():
                return True
            try:
                return bool(_owned_popup_hwnds(control))
            except Exception:
                return False

        committed = ""
        sent_enter = False
        verify_deadline = time.monotonic() + 1.2
        while time.monotonic() < verify_deadline:
            committed = _combo_display()
            if committed.strip().casefold() == wanted.strip().casefold():
                break
            time.sleep(0.06)
        if committed.strip().casefold() != wanted.strip().casefold() and _combo_still_open():
            if _combo_has_keyboard_focus(control, wanted):
                try:
                    _send_key_sequence(control, "{ENTER}", vk_packet=False)
                    sent_enter = True
                except Exception:
                    pass
            final_deadline = time.monotonic() + 0.8
            while time.monotonic() < final_deadline:
                committed = _combo_display()
                if committed.strip().casefold() == wanted.strip().casefold():
                    break
                time.sleep(0.06)
        outcome = {"method": "combobox option select" + ("+enter" if sent_enter else "")}
        if committed.strip().casefold() == wanted.strip().casefold():
            outcome.update(value=committed, verified=True)
            return _with_select_diagnostics(outcome)
        if not committed:
            return _with_select_diagnostics({
                **outcome, "verified": False,
                "verification": "combo value is unreadable; selection is not confirmed committed",
                "next_call": {
                    "tool": "act",
                    "arguments": {"action": {"op": "read_text", "ref": action.get("ref")}},
                },
            })
        # A changed or selected popup item is not proof the combo committed. Only the combo's
        # own value readback can report success.
        # Qt combos frequently reject synthetic clicks and pattern commits alike, while plain
        # arrow-key navigation on the focused closed combo commits every time (this is the sequence
        # agents end up using by hand). Order the options as the tree reports them and step from the
        # current value to the wanted one.
        try:
            labels: list[str] = []
            for item in _combo_options():
                try:
                    label = " ".join(str(item.window_text() or getattr(item.element_info, "name", "")).split()).casefold()
                except Exception:
                    continue
                if label and label not in labels:
                    labels.append(label)
            wanted_cf = " ".join(wanted.split()).casefold()
            committed_cf = " ".join(str(committed or "").split()).casefold()
            if wanted_cf in labels and committed_cf in labels and wanted_cf != committed_cf:
                if _combo_still_open():
                    # ESC while a popup is open closes only the popup; without that proof it lands on
                    # the hosting dialog as Cancel — the measured VLC preferences-dismissal churn —
                    # so the keypress is withheld whenever the popup state is unverifiable.
                    if _combo_has_keyboard_focus(control, wanted):
                        _send_key_sequence(control, "{ESC}", vk_packet=False)
                        time.sleep(0.1)
                try:
                    control.set_focus()
                except Exception:
                    pass
                delta = labels.index(wanted_cf) - labels.index(committed_cf)
                chord = "{DOWN}" if delta > 0 else "{UP}"
                if _combo_has_keyboard_focus(control, wanted):
                    for _ in range(min(abs(delta), 40)):
                        if not _combo_has_keyboard_focus(control, wanted):
                            break
                        _send_key_sequence(control, chord, vk_packet=False)
                        time.sleep(0.05)
                key_deadline = time.monotonic() + 0.8
                while time.monotonic() < key_deadline:
                    committed = _combo_display()
                    if committed.strip().casefold() == wanted.strip().casefold():
                        outcome = {"method": "combobox keyboard select", "value": committed, "verified": True}
                        return _with_select_diagnostics(outcome)
                    time.sleep(0.06)
        except Exception:
            pass
        # The keyboard fallback re-reads the display and can leave `committed` empty or moved; the
        # honest-degradation branches above ran before it. Re-apply them so the receipt never reports
        # a phantom empty value as a hard failure.
        if committed.strip().casefold() == wanted.strip().casefold():
            return _with_select_diagnostics({"method": "combobox keyboard select", "value": committed, "verified": True})
        if not committed:
            return _with_select_diagnostics({
                "method": "combobox keyboard select", "verified": False,
                "verification": "combo value is unreadable after selection",
                "next_call": {
                    "tool": "act",
                    "arguments": {"action": {"op": "read_text", "ref": action.get("ref")}},
                },
            })
        diag = ";".join(_kbd_diag) if _kbd_first_bailed[0] else "not used"
        detail = f"combobox readback is {committed!r}; requested {wanted!r}; keyboard-first={diag}"
        if include_diagnostics:
            select_diagnostics["keyboard"] = list(keyboard_diagnostics)
            popup_details, _ = _owned_option_popup_details(control, wanted)
            select_diagnostics["popup_windows"] = popup_details
            detail += "; diagnostics=" + json.dumps(select_diagnostics, ensure_ascii=False, default=str)
        raise AdapterError(
            "action_failed", detail,
        )

    if op == "menu":
        path = action.get("path") or []
        if not isinstance(path, list) or not path:
            raise AdapterError("invalid_argument", "menu requires a non-empty path")
        return _perform_uia_menu(window, path)

    if op == "context_menu":
        if control is None:
            raise AdapterError("invalid_argument", "context_menu requires a node reference")
        path = action.get("path") or []
        if not isinstance(path, list):
            raise AdapterError("invalid_argument", "context_menu path must be a list when given")
        return _perform_uia_context_menu(window, control, path)

    if op == "focus":
        activated = activate_uia_window(window)
        (control or window).set_focus()
        return {"method": "SetFocus", "foreground": activated}

    if op == "key":
        # Validate the chord before touching focus: an invalid chord must never move input focus.
        keys = uia_key_sequence(str(action.get("chord", "")))
        chord_text = str(action.get("chord", "")).upper().replace(" ", "")
        shell_chord = uia_shell_chord(action.get("chord", ""))
        if shell_chord is not None:
            # The shell owns the Windows key: it acts the same whichever window has focus, so it
            # neither moves focus to a ref nor requires the acted window to be foreground (a cloaked
            # or shell window often cannot take it).
            _send_key_sequence(window, keys, vk_packet=False)
            return {"method": "SendInput", "shell_chord": shell_chord, "opens": UIA_SHELL_CHORDS[shell_chord]}
        try:
            uia_refuse_shell_window_chord(keys, str(window.class_name() or ""))
        except AdapterError:
            raise
        except Exception:
            pass
        target = control if control is not None else window
        popup_input = control is None and _foreground_owned_popup(window) is not None
        if popup_input:
            # An open menu/flyout of this window holds foreground and keyboard focus: arrow keys,
            # Enter and Escape belong to it. Activating the owner first would dismiss it.
            _send_key_sequence(target, keys, vk_packet=False)
            return {"method": "SendInput", "popup_input": True}
        modal = _foreground_owned_modal(window) if control is None else None
        if modal is not None:
            # A dialog this window opened holds foreground and the owner is blocked on it: key input
            # without a ref belongs to the dialog. Activating the owner would only flash it.
            _send_key_sequence(window, keys, vk_packet=False)
            return {"method": "SendInput", "modal_input": {"surface": f"uia-{modal[0]}", "title": modal[1][:100]}}
        if control is not None:
            _focus_control_for_input(window, control)
        handle = _window_handle(window)
        if handle is None or foreground_window_handle() != handle:
            try:
                activate_uia_window(window)
            except Exception:
                pass
        if handle is None or foreground_window_handle() != handle:
            blocking = _foreground_owned_modal(window)
            if blocking is not None:
                raise AdapterError(
                    "unavailable",
                    f"a dialog of this window holds focus: {blocking[1][:80]!r} (surface uia-{blocking[0]}); "
                    "send the key without a ref to type into it, or act on that surface",
                )
            raise AdapterError("unavailable", "the target window did not receive foreground focus; key input is refused")
        _send_key_sequence(target, keys, vk_packet=False)
        receipt: dict[str, Any] = {"method": "SendInput"}
        if any(token in chord_text for token in ("CTRL+C", "CTRL+X", "CTRL+V", "CTRL+INSERT", "SHIFT+DELETE")):
            # Copy/cut/paste chords are blind otherwise: agents cannot tell what (if anything) the
            # clipboard holds, so they re-select and re-copy blindly or verify by screenshot. The
            # clipboard content after the chord IS the evidence a GUI user perceives.
            try:
                clip = _read_clipboard_text()
                if clip:
                    receipt["clipboard"] = clip[:200]
            except Exception:
                pass
        return receipt

    if op == "new_folder":
        # Composite of the standard Explorer new-folder flow: the chord, paste-typed name and confirmation.
        # The chord alone is unreliable in agents' hands because the edit-mode feedback is transient and
        # focus-sensitive; the composite performs exactly the GUI operations a user would, in the right order.
        name = str(action.get("name", "")).strip()
        if not name:
            raise AdapterError("invalid_argument", "new_folder requires a non-empty name")
        target = control if control is not None else window
        handle = _window_handle(window)
        if handle is None or foreground_window_handle() != handle:
            try:
                activate_uia_window(window)
            except Exception:
                pass
        if handle is None or foreground_window_handle() != handle:
            raise AdapterError("unavailable", "the target window did not receive foreground focus; key input is refused")
        _send_key_sequence(target, "^+n")
        time.sleep(0.7)
        pasted = _paste_text_preserving_clipboard(target, name)
        if not pasted:
            _send_key_sequence(target, _type_keys_literal(name))
        time.sleep(0.15)
        _send_key_sequence(target, "{ENTER}")
        time.sleep(0.3)
        return {"method": "CTRL+SHIFT+N composite", "name": name, "typed": "paste" if pasted else "keystrokes"}

    raise AdapterError("unsupported", f"UIA action {op!r} is not implemented")


def _parent_action_control(control: Any) -> Any | None:
    try:
        parent = control.parent()
    except Exception:
        return None
    if parent is None:
        return None
    try:
        control_type = str(parent.element_info.control_type or "").casefold()
    except Exception:
        return None
    return parent if control_type in {"listitem", "hyperlink", "link", "menuitem"} else None


@dataclass
class LocatedControl:
    control: Any
    node: dict[str, Any]


def uia_node_label(node: dict[str, Any]) -> str:
    """The visible control label used in extraction identity comparisons."""
    return " ".join(str(node.get("visible_text") or node.get("name") or "").split())


def _win32_control_text(hwnd: int) -> str:
    """Read a native Win32 control caption, the only source for visible text overridden by UIA names."""
    try:
        import win32gui

        return str(win32gui.GetWindowText(int(hwnd)) or "")
    except Exception:
        return ""


def populate_win32_visible_text(node: dict[str, Any]) -> dict[str, Any]:
    """Fill `visible_text` for HWND-backed static controls in-place and return the node."""
    try:
        hwnd = int(node.get("native_window_handle") or 0)
    except Exception:
        hwnd = 0
    if hwnd and str(node.get("control_type", "")).casefold() == "text":
        text = _win32_control_text(hwnd)
        if text and text != str(node.get("name") or ""):
            node["visible_text"] = text
    return node


def populate_win32_visible_text_tree(node: dict[str, Any]) -> None:
    populate_win32_visible_text(node)
    for child in node.get("children") or []:
        if isinstance(child, dict):
            populate_win32_visible_text_tree(child)


def augment_explorer_shell_item_names(root: dict[str, Any], items: list[tuple[str, str, str]]) -> int:
    """Attach filesystem-real names to Explorer rows whose shell display names hide extensions."""
    if not items:
        return 0
    # UIA automation ids are not filesystem enumeration indices. Only
    # associate labels that identify a single entry in the complete listing.
    # Live input revalidates one shallow row against a fresh listing. Keep
    # all potential collisions, without building an index of the whole folder.
    # A full tree may contain other labels and still needs the entire index.
    single = normalize(root.get("name")) if not root.get("children") else ""
    prefix = single + "."
    by_display: dict[str, list[tuple[str, str, str]]] = {}
    for item in items:
        full = normalize(item[1])
        label = normalize(item[0])
        if single and single != label and single != full and not full.startswith(prefix):
            continue
        for display in {label, full, ntpath.splitext(full)[0]} - {""}:
            by_display.setdefault(display, []).append(item)
    changed = 0

    def visit(node: dict[str, Any]) -> None:
        nonlocal changed
        ctype = str(node.get("control_type", "")).casefold()
        if ctype in {"listitem", "dataitem"}:
            display = normalize(node.get("name"))
            matches = by_display.get(display, [])
            item = matches[0] if len(matches) == 1 else None
            if item is not None and identities(node) - {normalize(item[1])}:
                item = None
            if item is not None:
                semantic = item[1]
                if semantic and item[2]:
                    node["shell_path"] = item[2]
                if semantic and semantic != str(node.get("name") or ""):
                    node["semantic_name"] = semantic
                    for child in node.get("children") or []:
                        if not isinstance(child, dict):
                            continue
                        if str(child.get("control_type", "")).casefold() == "edit" and str(child.get("name") or "").casefold() == "name":
                            child["semantic_name"] = semantic
                            break
                    changed += 1
        for child in node.get("children") or []:
            if isinstance(child, dict):
                visit(child)

    visit(root)
    return changed


def _unique_shell_views() -> dict[int, Any]:
    """Only a complete enumeration with a single Shell view can bind an HWND to a folder.

    Explorer tabs can share an HWND. Never let enumeration order decide which
    tab supplies names, paths, selection or transfer evidence.
    """
    try:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        shell = win32com.client.Dispatch("Shell.Application")
        views: dict[int, Any] = {}
        for view in shell.Windows():
            handle = int(view.HWND)
            views[handle] = view if handle not in views else None
        return {handle: view for handle, view in views.items() if handle and view is not None}
    except Exception:
        return {}


def shell_folder_paths_by_hwnd() -> dict[int, str]:
    """Report only uniquely bound on-disk folders, never virtual locations."""
    return {handle: path for handle, view in _unique_shell_views().items()
            if (path := _shell_window_filesystem_path(view))}


def explorer_shell_items(window: Any) -> list[tuple[str, str, str]]:
    """Read the folder items for a File Explorer HWND through the supported Shell Automation object."""
    handle = _window_handle(window)
    if handle is None:
        return []
    try:
        import win32gui

        if str(win32gui.GetClassName(handle)) not in {"CabinetWClass", "ExploreWClass"}:
            return []
    except Exception:
        return []
    shell_window = _unique_shell_views().get(handle)
    if shell_window is None:
        return []
    try:
        fs_path = _shell_window_filesystem_path(shell_window)
        if fs_path is not None:
            # Filesystem names are authoritative. They need no per-item COM calls.
            return [(name, name, ntpath.join(fs_path, name)) for name in os.listdir(fs_path)]
        out = []
        for item in shell_window.Document.Folder.Items():
            display = str(item.Name or "")
            path = str(item.Path or "")
            semantic = ntpath.basename(path) or display
            if display:
                out.append((display, semantic, path))
        return out
    except Exception:
        return []


def _node_row_names(node: dict[str, Any], limit: int = 12) -> list[str]:
    """Names of the rows a serialized collection node currently realizes; used to prove that a
    windowless DirectUI list is the folder items view before trusting shell-channel rows for it."""
    names: list[str] = []
    for child in node.get("children") or []:
        if not isinstance(child, dict):
            continue
        ctype = str(child.get("control_type") or "").casefold()
        if ctype in {"listitem", "dataitem", "treeitem"}:
            label = str(child.get("semantic_name") or child.get("name") or "").strip()
            if label:
                names.append(label.casefold())
        if len(names) >= limit:
            break
    return names


def _filesystem_rows_for_folder(path: str) -> list[list[str]] | None:
    """Details rows straight from the filesystem for a folder Explorer displays.

    The Shell Automation object charges several cross-process COM round trips per item (profiler:
    ~15s for a 4500-file folder, dominated by per-item ExtendedProperty calls), while the same
    listing costs microseconds through the filesystem. Explorer's default view hides hidden and
    protected operating-system files, so those are skipped to preserve display fidelity; virtual
    shell folders are not directories and never reach this path.
    """
    import os
    import stat as _stat

    try:
        entries = list(os.scandir(path))
    except OSError:
        return None
    rows: list[list[str]] = []
    for entry in entries:
        try:
            info = entry.stat()
        except OSError:
            continue
        attrs = int(getattr(info, "st_file_attributes", 0) or 0)
        if attrs & 0x2 or attrs & 0x4:  # hidden or system: invisible in Explorer's default view
            continue
        is_dir = entry.is_dir(follow_symlinks=False)
        size_text = "" if is_dir else str(int(info.st_size))
        modified_text = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(info.st_mtime))
        rows.append([entry.name, size_text, modified_text])
    rows.sort(key=lambda row: row[0].casefold())
    return rows


def _shell_window_filesystem_path(shell_window: Any) -> str | None:
    """The on-disk directory a shell window displays, or None for virtual shell locations."""
    try:
        path = str(shell_window.Document.Folder.Self.Path or "")
    except Exception:
        return None
    if path and os.path.isdir(path):
        return path
    return None


def _explorer_local_transfer_path(path: str) -> bool:
    """Only fixed local drives qualify for synchronous transfer evidence reads."""
    drive, tail = ntpath.splitdrive(path)
    if not re.fullmatch(r"[A-Za-z]:", drive) or not tail.startswith("\\"):
        return False
    try:
        import ctypes

        return ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == 3  # DRIVE_FIXED
    except Exception:
        return False


def _explorer_transfer_presence(paths: list[str]) -> dict[str, bool] | None:
    """Fresh exact-path evidence; unknown/remote/reparse paths never mean absence.

    Check ancestors without following reparse points before touching their children,
    so a local junction cannot turn a cheap local poll into a network request.
    """
    import stat

    if not all(_explorer_local_transfer_path(path) for path in paths):
        return None
    present: dict[str, bool] = {}
    checked: dict[str, Any] = {}
    try:
        for path in paths:
            drive, tail = ntpath.splitdrive(path)
            parts = tail.strip("\\").split("\\")
            current = drive + "\\"
            for i, part in enumerate(parts):
                current = ntpath.join(current, part)
                key = normalize(current)
                if key not in checked:
                    try:
                        checked[key] = os.lstat(current)
                    except FileNotFoundError:
                        checked[key] = None
                info = checked[key]
                if info is None:
                    present[normalize(path)] = False
                    break
                if getattr(info, "st_file_attributes", 0) & 0x400 or stat.S_ISLNK(info.st_mode):
                    return None
                if i < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
                    return None
            else:
                present[normalize(path)] = True
        return present
    except (OSError, ValueError):
        return None


def _explorer_transfer_view(handle: int, *, selection: bool = False) -> tuple[str, list[str]] | None:
    """Read live folder/selection evidence from the single Shell view owning this HWND."""
    view = _unique_shell_views().get(handle)
    if view is None:
        return None
    try:
        # Reject UNC, mapped network drives and virtual folders before isdir.
        raw_folder = str(view.Document.Folder.Self.Path or "")
        evidence = _explorer_transfer_presence([raw_folder])
        if evidence is None or not evidence.get(normalize(raw_folder)):
            return None
        if not os.path.isdir(raw_folder):
            return None
        paths = [str(item.Path) for item in view.Document.SelectedItems()] if selection else []
        return raw_folder, paths
    except Exception:
        return None


def explorer_shell_rows(root_hwnd: int, *, realized_names: list[str] | None = None) -> dict[str, Any] | None:
    """Full details rows for one File Explorer window through the Shell Automation object.

    Explorer's items view is a virtualized DirectUI surface: UIA only realizes the visible slice, so
    counting or sorting a few hundred rows through the tree means dozens of scroll-plus-extraction
    cycles at multiple seconds each. Ordinary displayed folders enumerate straight from the
    filesystem (microseconds); only virtual shell locations pay the per-item COM channel. Returns
    None off Windows or for non-Explorer windows so callers fall back to UIA traversal.
    """
    shell_window = _unique_shell_views().get(root_hwnd)
    if shell_window is None:
        return None
    try:
        folder = shell_window.Document.Folder
        if folder is None:
            return None
        rows: list[list[str]] | None = None
        fs_path = _shell_window_filesystem_path(shell_window)
        if fs_path is not None:
            rows = _filesystem_rows_for_folder(fs_path)
        if rows is None:
            rows = []
            for item in folder.Items():
                name = ntpath.basename(str(item.Path or "")) or str(item.Name or "")
                try:
                    size = item.ExtendedProperty("System.Size")
                    size_text = "" if size is None else str(int(size))
                except Exception:
                    size_text = ""
                try:
                    modified = item.ExtendedProperty("System.DateModified")
                    modified_text = "" if modified is None else str(modified)
                except Exception:
                    modified_text = ""
                rows.append([name, size_text, modified_text])
        if realized_names and rows:
            shell_names = {row[0].casefold() for row in rows}
            # Explorer display names hide extensions for known types while rows carry
            # filesystem-real names, so compare on either the full name or its stem.
            shell_stems = {name.rsplit(".", 1)[0] for name in shell_names}
            overlap = any(
                realized in shell_names or realized.rsplit(".", 1)[0] in shell_stems
                for realized in realized_names
            )
            if not overlap:
                return None
        return {"columns": ["Name", "Size", "Modified"], "rows": rows, "count": len(rows)}
    except Exception:
        return None


def validate_live_node(node: dict[str, Any], element: Element) -> None:
    """Ensure the freshly resolved UIA node is the same control captured in the live reference."""
    control_type = str(node.get("control_type", "")).casefold()
    if element.tag and control_type != element.tag.casefold():
        raise AdapterError("stale_ref", f"fresh control type {control_type!r} does not match {element.tag!r}")
    if control_type != "edit":
        labels = {uia_node_label(node)}
        if node.get("semantic_name"):
            labels.add(" ".join(str(node.get("semantic_name")).split()))
        if element.text not in labels:
            raise AdapterError("stale_ref", "fresh control label does not match the referenced element")
    bounds = node.get("rect") or []
    if len(bounds) == 4 and len(element.abs_box) == 4 and any(
        abs(float(a) - float(b)) > 3.0 for a, b in zip(bounds, element.abs_box)
    ):
        raise AdapterError("invalid_bounds", "the referenced control moved since the revision was captured")


def _uia_wrapper_for_element(element: Any) -> Any:
    """Construct a pywinauto wrapper around an existing full-reference IUIAutomationElement."""
    from pywinauto.controls.uiawrapper import UIAWrapper
    from pywinauto.uia_element_info import UIAElementInfo

    return UIAWrapper(UIAElementInfo(element))


def locate_uia_control(
    window: Any,
    node_id: str,
    cached_elements: dict[str, tuple[Any, dict[str, Any]]] | None = None,
    *,
    inherit_shell_identity: bool = True,
) -> LocatedControl:
    """Resolve one deterministic extracted node id to a live pywinauto UIAWrapper."""
    if cached_elements is not None:
        cached = cached_elements.get(node_id)
        if cached is not None:
            element, captured_node = cached
            try:
                fresh_node = populate_win32_visible_text(shallow_current_uia_element(element))
                if inherit_shell_identity and captured_node.get("name") == fresh_node.get("name"):
                    for key in ("semantic_name", "shell_path"):
                        if captured_node.get(key):
                            fresh_node.setdefault(key, captured_node[key])
                return LocatedControl(_uia_wrapper_for_element(element), fresh_node)
            except Exception as exc:
                raise AdapterError("stale_ref", f"UIA node {node_id} no longer refers to a live control") from exc
    try:
        from pywinauto.controls.uiawrapper import UIAWrapper
    except ImportError as exc:
        raise AdapterError("unsupported", "install the Windows-only extra: pip install tiny-grounder[windows]") from exc
    used_ids: set[str] = set()

    def visit(info: Any, path: str, ancestors: tuple[dict[str, Any], ...] = ()) -> LocatedControl | None:
        node = populate_win32_visible_text(shallow_uia_element(info))
        if is_included_uia_node(node):
            current_id = uia_element_node_id(node, path, used_ids, ancestors)
            if current_id == node_id:
                return LocatedControl(UIAWrapper(info), node)
        try:
            children = list(info.children())
        except Exception:
            children = []
        for index, child in enumerate(children):
            if found := visit(child, f"{path}.{index}", (*ancestors, node)):
                return found
        return None

    found = visit(window.element_info, "0")
    if found is None:
        raise AdapterError("stale_ref", f"node {node_id!r} is absent from the live UIA tree")
    return found


def _live_explorer_row(window: Any, node_id: str, cached: dict, requested: str) -> LocatedControl:
    """Check the live provider label without inheriting the last walk's shell identity."""
    located = locate_uia_control(window, node_id, cached_elements=cached, inherit_shell_identity=False)
    node = located.node
    captured = cached[node_id][1]
    if (str(node.get("control_type") or "").lower() not in {"listitem", "dataitem"}
            or not node.get("name") or node["name"] != captured.get("name")
            or node.get("enabled") is False or node.get("offscreen")):
        raise AdapterError("stale_ref", "Explorer row changed or left the viewport before input")
    if not identities(node):
        # A recycled row can still have the same display stem. Re-prove it
        # against the current listing, including the folder when captured.
        augment_explorer_shell_item_names(node, explorer_shell_items(window))
    old_path = captured.get("shell_path")
    if (identities(node) != {normalize(requested)}
            or (old_path and normalize(old_path) != normalize(node.get("shell_path")))):
        raise AdapterError("stale_ref", "Explorer file identity could not be confirmed before input")
    return located


def _normalized_window_title(value: Any) -> str:
    return " ".join(str(value or "").casefold().split())


def _rect_area(rect: Any) -> float:
    try:
        x1, y1, x2, y2 = [float(v) for v in rect[:4]]
    except Exception:
        return 0.0
    return max(0.0, x2 - x1) * max(0.0, y2 - y1)


def _rect_overlap_ratio(left: Any, right: Any) -> float:
    """Intersection over the smaller rectangle's area; tolerant of frame/client insets."""
    try:
        lx1, ly1, lx2, ly2 = [float(v) for v in left[:4]]
        rx1, ry1, rx2, ry2 = [float(v) for v in right[:4]]
    except Exception:
        return 0.0
    width = max(0.0, min(lx2, rx2) - max(lx1, rx1))
    height = max(0.0, min(ly2, ry2) - max(ly1, ry1))
    denominator = min(_rect_area(left), _rect_area(right))
    return (width * height) / denominator if denominator > 0 else 0.0


def _is_uwp_frame_info(info: dict[str, Any]) -> bool:
    return (
        str(info.get("exe_base") or "").casefold() in UWP_FRAME_EXE_NAMES
        or str(info.get("class_name") or "").casefold() in UWP_FRAME_CLASS_NAMES
    )


def _is_uwp_core_info(info: dict[str, Any]) -> bool:
    return str(info.get("class_name") or "").casefold() in UWP_CORE_CLASS_NAMES


# The taskbar has no window text, so title-based enumeration never listed it; it is the shell surface a
# user clicks to reach Start, Search, pinned and running apps and the clock.
UIA_TASKBAR_TITLES = {"shell_traywnd": "Taskbar", "shell_secondarytraywnd": "Taskbar (secondary display)"}
UIA_WS_EX_LAYERED = 0x00080000


def uia_window_title(title: Any, class_name: Any) -> str:
    """The surface title for one top-level window: its own text, or the taskbar's shell name."""
    text = str(title or "")
    if text:
        return text
    return UIA_TASKBAR_TITLES.get(str(class_name or "").casefold(), "")


def uia_is_taskbar_class(class_name: Any) -> bool:
    return str(class_name or "").casefold() in UIA_TASKBAR_TITLES


def uia_listable_windows(records: list[dict[str, Any]], pinned_cores: dict[int, int] | None = None) -> list[dict[str, Any]]:
    """Filter enumerated top-level window facts down to windows a user can actually see, in order.

    Each record carries handle, title, class_name, rect, cloaked (DWMWA_CLOAKED, truthy when DWM hides
    the window), ex_style and alpha (layered alpha, None when unknown). Dropped: untitled windows other
    than the taskbar; DWM-cloaked windows (suspended shell hosts such as the text-input experience,
    windows on other virtual desktops), which capture as black and own no reachable controls; windows
    with a degenerate (under 2px) rect; and layered windows at alpha 0. A cloaked hosted-app content
    window that overlaps an uncloaked frame window of the same title is kept: it is the content projection
    of a visible app, paired with its frame by _apply_hosted_window_groups. pinned_cores maps a content
    window handle to the frame handle it was paired with earlier: while that frame stays visible, the
    content window is still its content even after the titles drift apart (a suspended app retitling).
    """
    pinned = {int(core): int(frame) for core, frame in (pinned_cores or {}).items()}

    def visible_frame_pairs(record: dict[str, Any]) -> bool:
        if not _is_uwp_core_info(record):
            return False
        title = _normalized_window_title(record.get("title"))
        pinned_frame = pinned.get(int(record.get("handle") or 0))
        return any(
            other is not record
            and not other.get("cloaked")
            and _is_uwp_frame_info(other)
            and (
                _normalized_window_title(other.get("title")) == title
                or (pinned_frame is not None and int(other.get("handle") or 0) == pinned_frame)
            )
            and _rect_overlap_ratio(other.get("rect"), record.get("rect")) >= 0.35
            for other in records
        )

    kept: list[dict[str, Any]] = []
    for record in records:
        title = uia_window_title(record.get("title"), record.get("class_name"))
        if not title:
            continue
        taskbar = uia_is_taskbar_class(record.get("class_name"))
        rect = record.get("rect")
        if not taskbar and isinstance(rect, (list, tuple)) and len(rect) >= 4:
            try:
                width, height = float(rect[2]) - float(rect[0]), float(rect[3]) - float(rect[1])
            except (TypeError, ValueError):
                width = height = 2.0
            if width < 2 or height < 2:
                continue
        alpha = record.get("alpha")
        if int(record.get("ex_style") or 0) & UIA_WS_EX_LAYERED and alpha is not None and int(alpha) == 0:
            continue
        if record.get("cloaked") and not visible_frame_pairs(record):
            continue
        kept.append(dict(record, title=title))
    return kept


def _uia_window_record(win32gui: Any, hwnd: int) -> dict[str, Any] | None:
    """Win32/DWM visibility facts for one top-level window, or None when it is not even a candidate."""
    try:
        if not win32gui.IsWindowVisible(hwnd):
            return None
        title = str(win32gui.GetWindowText(hwnd) or "")
    except Exception:
        return None
    try:
        class_name = str(win32gui.GetClassName(hwnd) or "")
    except Exception:
        class_name = ""
    if not title and not uia_is_taskbar_class(class_name):
        return None
    record: dict[str, Any] = {"handle": int(hwnd), "title": title, "class_name": class_name, "cloaked": 0, "ex_style": 0, "alpha": None}
    try:
        record["rect"] = list(win32gui.GetWindowRect(hwnd))
    except Exception:
        record["rect"] = []
    try:
        import ctypes

        cloaked = ctypes.c_uint(0)
        if ctypes.windll.dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(int(hwnd)), 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0:  # DWMWA_CLOAKED
            record["cloaked"] = int(cloaked.value)
    except Exception:
        pass
    try:
        ex_style = int(win32gui.GetWindowLong(hwnd, -20))  # GWL_EXSTYLE
        record["ex_style"] = ex_style
        if ex_style & UIA_WS_EX_LAYERED:
            import ctypes

            key, alpha, flags = ctypes.c_uint(0), ctypes.c_ubyte(0), ctypes.c_uint(0)
            ok = ctypes.windll.user32.GetLayeredWindowAttributes(
                ctypes.c_void_p(int(hwnd)), ctypes.byref(key), ctypes.byref(alpha), ctypes.byref(flags)
            )
            if ok and flags.value & 0x2:  # LWA_ALPHA
                record["alpha"] = int(alpha.value)
    except Exception:
        pass
    return record


def uia_listable_window_handles(pinned_cores: dict[int, int] | None = None) -> list[int] | None:
    """Visible top-level HWNDs in z-order after uia_listable_windows; None without pywin32."""
    try:
        import win32gui
    except ImportError:
        return None
    records: list[dict[str, Any]] = []

    def enum_proc(hwnd: int, extra: list[dict[str, Any]]) -> bool:
        record = _uia_window_record(win32gui, hwnd)
        if record is not None:
            extra.append(record)
        return True

    try:
        win32gui.EnumWindows(enum_proc, records)
    except Exception as exc:
        raise AdapterError("extract_failed", str(exc)) from exc
    return [int(record["handle"]) for record in uia_listable_windows(records, pinned_cores)]


def _surface_identity_strength(closed: dict[str, Any], candidate: dict[str, Any]) -> int:
    """Fail-closed same-app evidence for a replacement window, strongest first."""
    closed_pid = str(closed.get("pid") or "")
    candidate_pid = str(candidate.get("pid") or "")
    if closed_pid and closed_pid == candidate_pid:
        return 100
    closed_group = str(closed.get("app_group") or closed.get("app_key") or "")
    candidate_group = str(candidate.get("app_group") or candidate.get("app_key") or "")
    if closed_group and closed_group == candidate_group:
        return 80
    closed_exe = str(closed.get("exe_base") or "").casefold()
    candidate_exe = str(candidate.get("exe_base") or "").casefold()
    if closed_exe and closed_exe == candidate_exe and closed_exe not in UWP_FRAME_EXE_NAMES:
        return 70
    return 0


def _window_handle(window: Any) -> int | None:
    try:
        return int(window.handle)
    except Exception:
        try:
            return int(window.element_info.handle)
        except Exception:
            return None


def _popup_owned_by_process(hwnds: list[int], process_id: int, owner_process_id: Any) -> bool:
    """Return true only for a currently enumerated popup owned by the combo's process."""
    return bool(process_id and any(owner_process_id(hwnd) == process_id for hwnd in hwnds))


def _owned_popup_hwnds(control: Any) -> list[int]:
    try:
        process_id = int(control.element_info.element.CurrentProcessId)
        if not process_id:
            return []
        from grounder.extract.uia import enum_open_popup_menu_hwnds
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32

        def owner_process_id(hwnd: int) -> int:
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            return int(owner.value)

        hwnds = enum_open_popup_menu_hwnds()
        return [hwnd for hwnd in hwnds if _popup_owned_by_process([hwnd], process_id, owner_process_id)]
    except Exception:
        return []


def _owned_option_popup_item(control: Any, wanted: str, windows: list[Any] | None = None) -> Any | None:
    """Return the wanted ListItem from a visible popup owned by the combo process.

    Qt uses popup window classes that are not stable across versions. A matching UIA ListItem in a
    distinct visible top-level window owned by the combo process is stronger evidence than a class
    name and prevents ENTER from being sent to a foreign dialog.
    """
    try:
        process_id = int(control.element_info.element.CurrentProcessId)
        if not process_id:
            return None
        if windows is None:
            from pywinauto import Desktop

            windows = Desktop(backend="uia").windows()
        combo_hwnd = _window_handle(getattr(control, "top_level_parent", lambda: None)())
        wanted_label = " ".join(str(wanted).split()).casefold()
        for candidate in windows:
            try:
                if not candidate.is_visible():
                    continue
                hwnd = _window_handle(candidate)
                if hwnd is None or hwnd == combo_hwnd:
                    continue
                candidate_pid = int(candidate.element_info.element.CurrentProcessId)
                if candidate_pid != process_id:
                    continue
                if not _is_popup_shaped_window(candidate):
                    continue
                for item in candidate.descendants(control_type="ListItem"):
                    label = " ".join(str(item.window_text() or getattr(item.element_info, "name", "")).split()).casefold()
                    if label == wanted_label and _uia_item_screen_rect(item) is not None:
                        return item
            except Exception:
                continue
    except Exception:
        return None
    return None


def _virtual_screen_rect() -> tuple[int, int, int, int] | None:
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        user32 = ctypes.windll.user32
        left, top = int(user32.GetSystemMetrics(76)), int(user32.GetSystemMetrics(77))
        width, height = int(user32.GetSystemMetrics(78)), int(user32.GetSystemMetrics(79))
        if width <= 0 or height <= 0:
            left = top = 0
            width, height = int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))
        return left, top, left + width, top + height
    except Exception:
        return None


def _uia_item_screen_rect(item: Any, screen_rect: tuple[int, int, int, int] | None = None) -> list[int] | None:
    """Return a real on-screen ListItem rect; Qt's hidden cached list reports (0,0,...)."""
    try:
        rect = item.rectangle()
        left, top, right, bottom = map(int, (rect.left, rect.top, rect.right, rect.bottom))
    except Exception:
        return None
    if right <= left or bottom <= top or (left == 0 and top == 0):
        return None
    bounds = screen_rect if screen_rect is not None else _virtual_screen_rect()
    if bounds is not None:
        screen_left, screen_top, screen_right, screen_bottom = bounds
        if right <= screen_left or bottom <= screen_top or left >= screen_right or top >= screen_bottom:
            return None
    return [left, top, right, bottom]


def _owned_option_popup_details(control: Any, wanted: str, windows: list[Any] | None = None) -> tuple[list[dict[str, Any]], Any | None]:
    """Describe visible same-process popup candidates and return the on-screen wanted item."""
    try:
        process_id = int(control.element_info.element.CurrentProcessId)
        if not process_id:
            return [], None
        if windows is None:
            from pywinauto import Desktop

            windows = Desktop(backend="uia").windows()
        combo_hwnd = _window_handle(getattr(control, "top_level_parent", lambda: None)())
        wanted_label = " ".join(str(wanted).split()).casefold()
        popups: list[dict[str, Any]] = []
        wanted_item = None
        for candidate in windows:
            try:
                if not candidate.is_visible():
                    continue
                hwnd = _window_handle(candidate)
                if hwnd is None or hwnd == combo_hwnd:
                    continue
                if int(candidate.element_info.element.CurrentProcessId) != process_id or not _is_popup_shaped_window(candidate):
                    continue
                try:
                    window_rect = _uia_item_screen_rect(candidate)
                except Exception:
                    window_rect = None
                items: list[dict[str, Any]] = []
                for item in candidate.descendants(control_type="ListItem"):
                    item_rect = _uia_item_screen_rect(item)
                    if item_rect is None:
                        continue
                    label = " ".join(str(item.window_text() or getattr(item.element_info, "name", "")).split())
                    items.append({"label": label, "rect": item_rect})
                    if label.casefold() == wanted_label and wanted_item is None:
                        wanted_item = item
                popups.append({
                    "hwnd": hwnd,
                    "class": str(getattr(candidate, "class_name", lambda: "")() or ""),
                    "title": str(candidate.window_text() or ""),
                    "rect": window_rect,
                    "items": items,
                })
            except Exception:
                continue
        return popups, wanted_item
    except Exception:
        return [], None


def _uia_foreground_info() -> dict[str, Any]:
    try:
        import win32gui

        hwnd = int(win32gui.GetForegroundWindow() or 0)
        if not hwnd:
            return {"hwnd": 0, "title": "", "class": ""}
        return {"hwnd": hwnd, "title": str(win32gui.GetWindowText(hwnd) or ""), "class": str(win32gui.GetClassName(hwnd) or "")}
    except Exception as exc:
        return {"error": type(exc).__name__}


def _popup_adjacent_to_combo(popup_rows: list[dict[str, Any]], combo_rect: list[int]) -> dict[str, Any] | None:
    """Choose an owned visible popup whose on-screen rectangle is adjacent to the combo."""
    if len(combo_rect) != 4:
        return None
    cleft, ctop, cright, cbottom = combo_rect
    cwidth = cright - cleft
    candidates = []
    for row in popup_rows:
        rect = row.get("rect")
        if not isinstance(rect, list) or len(rect) != 4 or "sysshadow" in str(row.get("class") or "").casefold():
            continue
        left, top, right, bottom = map(int, rect)
        width, height = right - left, bottom - top
        if width <= 0 or height <= 0:
            continue
        overlap = max(0, min(cright, right) - max(cleft, left))
        vertical_gap = max(0, top - cbottom, ctop - bottom)
        if overlap < min(cwidth, width) * 0.6 or vertical_gap > 8:
            continue
        candidates.append(((vertical_gap, abs(width - cwidth), -overlap), row))
    return min(candidates, key=lambda pair: pair[0])[1] if candidates else None


def _popup_option_click_point(item_rect: list[int], popup_rect: list[int]) -> tuple[int, int] | None:
    """Map a Qt popup-relative ListItem rectangle to screen coordinates when needed."""
    if len(item_rect) != 4 or len(popup_rect) != 4:
        return None
    left, top, right, bottom = map(int, item_rect)
    popup_left, popup_top, popup_right, popup_bottom = map(int, popup_rect)
    popup_width, popup_height = popup_right - popup_left, popup_bottom - popup_top
    if right <= left or bottom <= top or popup_width <= 0 or popup_height <= 0:
        return None
    relative = (
        left == 0 or top == 0
        or (0 <= left < popup_width and 0 <= top < popup_height and right <= popup_width + 1 and bottom <= popup_height + 1)
    )
    center_x = int((left + right) / 2)
    center_y = int((top + bottom) / 2)
    if relative:
        center_x = min(max(center_x, 0), int(popup_width / 2))
        center_y = min(max(center_y, 0), popup_height - 1)
        return popup_left + center_x, popup_top + center_y
    return center_x, center_y


def _owned_option_popup(control: Any, wanted: str, windows: list[Any] | None = None) -> bool:
    return _owned_option_popup_item(control, wanted, windows) is not None


def _is_popup_shaped_window(window: Any) -> bool:
    """Reject titled app windows before walking their UIA descendants."""
    try:
        if str(window.window_text() or "").strip():
            return False
        rect = window.rectangle()
        width = int(rect.right) - int(rect.left)
        height = int(rect.bottom) - int(rect.top)
        if 0 < width < 600 and 0 < height < 800:
            return True
        style = int(window.get_style())
        exstyle = int(window.get_exstyle())
        return bool(style & 0x80000000 or exstyle & 0x00000080)  # WS_POPUP or WS_EX_TOOLWINDOW
    except Exception:
        return False


def activate_uia_window(window: Any) -> bool:
    """Best-effort foreground activation for a window opened or focused through the adapter."""
    if sys.platform != "win32":
        return False
    handle = _window_handle(window)
    if handle is None:
        return False
    try:
        import win32gui

        if win32gui.IsIconic(handle):
            win32gui.ShowWindow(handle, 9)  # SW_RESTORE
        else:
            win32gui.ShowWindow(handle, 5)  # SW_SHOW
        win32gui.BringWindowToTop(handle)
        # Windows' foreground lock rejects SetForegroundWindow from processes that never received
        # input — exactly the bench server's situation, and the root cause of "key input refused"
        # failures and paging that never reaches the window. Two layered bypasses:
        # 1. Zero the lock timeout at runtime (immediate, unlike the registry value which the
        #    shell caches at startup).
        # 2. Inject a benign F24 keystroke so this process becomes the most recent input sender,
        #    which the lock always permits to take foreground.
        try:
            import ctypes

            ctypes.windll.user32.SystemParametersInfoW(0x2001, 0, None, 3)  # SPI_SETFOREGROUNDLOCKTIMEOUT, UPDATEINIFILE|SENDCHANGE
        except Exception:
            pass
        try:
            import ctypes

            VK_F24 = 0x87
            ctypes.windll.user32.keybd_event(VK_F24, 0, 0, 0)
            ctypes.windll.user32.keybd_event(VK_F24, 0, 2, 0)  # KEYEVENTF_KEYUP
            time.sleep(0.03)
        except Exception:
            pass
        grabbed = False
        try:
            import win32process
            import win32api

            foreground = win32gui.GetForegroundWindow()
            fore_thread = win32process.GetWindowThreadProcessId(foreground)[0] if foreground else 0
            cur_thread = win32api.GetCurrentThreadId()
            if fore_thread and fore_thread != cur_thread:
                try:
                    win32process.AttachThreadInput(cur_thread, fore_thread, True)
                    win32gui.SetForegroundWindow(handle)
                    grabbed = win32gui.GetForegroundWindow() == handle
                finally:
                    win32process.AttachThreadInput(cur_thread, fore_thread, False)
        except Exception:
            grabbed = False
        if not grabbed:
            try:
                win32gui.SetForegroundWindow(handle)
            except Exception:
                pass
        return bool(win32gui.GetForegroundWindow() == handle)
    except Exception:
        return False


class UIAutomationAdapter(DesktopAdapter):
    """Live Windows adapter with stable handle-based surface ids."""

    name = "uia"
    capabilities: ClassVar[dict[str, bool]] = dict(UIA_CAPABILITIES)
    capability_notes: ClassVar[dict[str, str]] = dict(UIA_CAPABILITY_NOTES)

    def __init__(self, *, declared_apps: tuple[str, ...] = (), safety_policy: SafetyPolicy | None = None) -> None:
        if sys.platform != "win32":
            raise AdapterError("unsupported", "live UI Automation requires Windows; use page_from_tree fixtures elsewhere")
        try:
            from pywinauto import Desktop
        except ImportError as exc:
            raise AdapterError("unsupported", "install the Windows-only extra: pip install tiny-grounder[windows]") from exc
        self._desktop = Desktop(backend="uia")
        self._surfaces: dict[str, dict[str, Any]] = {}
        self._last_pages: dict[str, Page] = {}
        self._last_uia_elements: dict[str, dict[str, tuple[Any, dict[str, Any]]]] = {}
        self._window_wrappers: dict[int, Any] = {}
        self._surface_metadata: dict[int, dict[str, Any]] = {}
        self._surface_replacements: dict[str, str] = {}
        self._process_metadata_cache: dict[int, dict[str, str]] = {}
        self.shell_opened_surfaces: set[str] = set()
        self.declared_apps = {str(app) for app in declared_apps if str(app).strip()}
        self.safety_policy = safety_policy or SafetyPolicy.default()
        self.created_documents = CreatedDocumentRegistry()
        self.capabilities = dict(self.capabilities, click_at=self.safety_policy.allow_desktop_click_at)

    def reset_thread_state(self) -> None:
        """Drop cached COM-backed objects after a wedged tool call was abandoned.

        pywinauto wrappers and element caches belong to the COM apartment of the worker that created
        them. When that worker is stuck inside a blocking provider call, any later use of those proxies
        marshals into the dead apartment and blocks as well, so the guard's fresh worker must re-resolve
        everything from apartment-neutral facts (window handles) instead. Surface registrations are plain
        metadata and survive: existing references stay valid.
        """
        self._window_wrappers = {}
        self._last_uia_elements = {}

    def _window_handles(self) -> list[int] | None:
        return uia_listable_window_handles(self._pinned_core_handles())

    @staticmethod
    def _handle_visible(handle: int) -> bool:
        try:
            import win32gui

            return bool(win32gui.IsWindow(handle) and win32gui.IsWindowVisible(handle))
        except Exception:
            return False

    def _pinned_core_handles(self) -> dict[int, int]:
        """Content-window handle -> frame handle for every frame->core pin currently held."""
        pinned: dict[int, int] = {}
        for frame, core in dict(getattr(self, "_surface_replacements", None) or {}).items():
            try:
                pinned[int(str(core).removeprefix("uia-"))] = int(str(frame).removeprefix("uia-"))
            except (TypeError, ValueError):
                continue
        return pinned

    def _content_child_handle(self, hwnd: int) -> int | None:
        """A UWP ApplicationFrameWindow is an empty shell: the content lives in a child
        Windows.UI.Core.CoreWindow that is not itself a top-level window, so neither surface
        enumeration nor the frame's own walk ever reaches it. Descend when the frame proves empty."""
        try:
            import win32gui
        except Exception:
            return None
        found: list[int] = []

        def visit(child: int, _extra: Any) -> bool:
            try:
                cls = str(win32gui.GetClassName(child) or "").casefold()
                if cls in UWP_CORE_CLASS_NAMES and win32gui.IsWindowVisible(child):
                    found.append(int(child))
                    return False
            except Exception:
                pass
            return True

        try:
            win32gui.EnumChildWindows(int(hwnd), visit, None)
        except Exception:
            return None
        return found[0] if found else None

    def _wrap_window_handle(self, hwnd: int) -> Any:
        wrappers = getattr(self, "_window_wrappers", None)
        if wrappers is None:
            wrappers = self._window_wrappers = {}
        cached = wrappers.get(int(hwnd))
        if cached is not None:
            return cached
        try:
            from pywinauto.controls.uiawrapper import UIAWrapper
            from pywinauto.uia_element_info import UIAElementInfo

            wrapper = UIAWrapper(UIAElementInfo(int(hwnd)))
            wrappers[int(hwnd)] = wrapper
            return wrapper
        except Exception as exc:
            raise AdapterError("extract_failed", str(exc)) from exc

    def _metadata_store(self) -> dict[int, dict[str, Any]]:
        store = getattr(self, "_surface_metadata", None)
        if store is None:
            store = self._surface_metadata = {}
        return store

    def _replacement_store(self) -> dict[str, str]:
        store = getattr(self, "_surface_replacements", None)
        if store is None:
            store = self._surface_replacements = {}
        return store

    def _process_metadata(self, pid: int) -> dict[str, str]:
        """Best-effort executable/package facts for one process, cached by PID."""
        cache = getattr(self, "_process_metadata_cache", None)
        if cache is None:
            cache = self._process_metadata_cache = {}
        pid = int(pid)
        if pid in cache:
            return dict(cache[pid])
        metadata = {"exe": "", "exe_base": "", "aumid": ""}
        try:
            import ctypes

            import win32api
            import win32process

            process_handle = win32api.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            try:
                try:
                    executable = str(win32process.GetModuleFileNameEx(process_handle, 0) or "")
                    metadata["exe"] = executable
                    metadata["exe_base"] = ntpath.basename(executable).casefold()
                except Exception:
                    pass
                try:
                    length = ctypes.c_uint32(512)
                    buffer = ctypes.create_unicode_buffer(512)
                    result = ctypes.windll.kernel32.GetApplicationUserModelId(int(process_handle), ctypes.byref(length), buffer)
                    if result == 0:
                        metadata["aumid"] = str(buffer.value or "").casefold()
                except Exception:
                    pass
            finally:
                try:
                    win32api.CloseHandle(process_handle)
                except Exception:
                    pass
        except Exception:
            pass
        cache[pid] = dict(metadata)
        return metadata

    def _surface_info_for_handle(self, handle: int) -> dict[str, Any] | None:
        try:
            import win32gui
            import win32process
        except Exception:
            return None
        try:
            title = str(win32gui.GetWindowText(handle) or "")
            pid = int(win32process.GetWindowThreadProcessId(handle)[1])
        except Exception:
            return None
        try:
            class_name = str(win32gui.GetClassName(handle) or "")
        except Exception:
            class_name = ""
        title = uia_window_title(title, class_name)
        try:
            rect = list(win32gui.GetWindowRect(handle))
        except Exception:
            rect = []
        try:
            owner_handle = int(win32gui.GetWindow(handle, 4) or 0)
        except Exception:
            owner_handle = 0
        process = self._process_metadata(pid)
        exe_base = process.get("exe_base", "")
        aumid = process.get("aumid", "")
        app_key = ""
        if aumid:
            app_key = f"aumid:{aumid}"
        elif exe_base and exe_base not in UWP_FRAME_EXE_NAMES:
            app_key = f"exe:{exe_base}"
        return {
            "handle": int(handle),
            "pid": pid,
            "title": title,
            "class_name": class_name,
            "rect": rect,
            "owner_handle": owner_handle,
            "exe": process.get("exe", ""),
            "exe_base": exe_base,
            "aumid": aumid,
            "app_key": app_key,
            "app_group": app_key,
            **({"auxiliary": "taskbar"} if uia_is_taskbar_class(class_name) else {}),
        }

    @staticmethod
    def _apply_hosted_window_groups(infos: list[dict[str, Any]]) -> None:
        """Link the two top-level windows of one hosted UWP app without naming any application.

        Windows exposes an application-frame window and a core window as separate top-level HWNDs. When
        they have the same title and occupy the same screen region, they are two projections of one app;
        the core window's package/process identity then becomes the frame window's replacement identity.
        """
        frames = [info for info in infos if _is_uwp_frame_info(info)]
        cores = [info for info in infos if _is_uwp_core_info(info)]
        pairings: list[tuple[float, int, int, dict[str, Any], dict[str, Any]]] = []
        for frame_index, frame in enumerate(frames):
            for core_index, core in enumerate(cores):
                if _normalized_window_title(frame.get("title")) != _normalized_window_title(core.get("title")):
                    continue
                ratio = _rect_overlap_ratio(frame.get("rect"), core.get("rect"))
                if ratio >= 0.35:
                    pairings.append((ratio, frame_index, core_index, frame, core))
        used_frames: set[int] = set()
        used_cores: set[int] = set()
        for ratio, frame_index, core_index, frame, core in sorted(pairings, reverse=True, key=lambda item: (item[0], -item[1], -item[2])):
            if frame_index in used_frames or core_index in used_cores:
                continue
            used_frames.add(frame_index)
            used_cores.add(core_index)
            group = core.get("app_key") or frame.get("app_key") or f"hosted:{_normalized_window_title(frame.get('title'))}"
            frame["app_group"] = group
            core["app_group"] = group
            frame["paired_core_handle"] = int(core["handle"])
            core["paired_frame_handle"] = int(frame["handle"])

    def _scan_surface_infos(self) -> list[dict[str, Any]]:
        """Enumerate current top-level windows and remember first/last observation times."""
        infos: list[dict[str, Any]] = []
        handles = self._window_handles()
        if handles is not None:
            for handle in handles:
                info = self._surface_info_for_handle(handle)
                if info is not None and info.get("title"):
                    infos.append(info)
        else:
            for window in self._windows():
                handle = _window_handle(window)
                if handle is None:
                    continue
                info = self._surface_info_for_handle(handle)
                if info is not None and info.get("title"):
                    infos.append(info)
        self._apply_hosted_window_groups(infos)
        replacements = self._replacement_store()
        for info in infos:
            paired_core = int(info.get("paired_core_handle") or 0)
            if paired_core:
                replacements[self._surface_id_for_handle(int(info["handle"]))] = self._surface_id_for_handle(paired_core)

        now = time.monotonic()
        store = self._metadata_store()
        current = {int(info["handle"]) for info in infos}
        for info in infos:
            handle = int(info["handle"])
            prior = store.get(handle) or {}
            if not info.get("app_group") and prior.get("app_group"):
                info["app_group"] = prior["app_group"]
            info["first_seen"] = float(prior.get("first_seen", now))
            info["last_seen"] = now
            info.pop("missing_since", None)
            store[handle] = info
        for handle, metadata in list(store.items()):
            if handle in current:
                continue
            missing_since = float(metadata.get("missing_since", now))
            metadata["missing_since"] = missing_since
            if now - missing_since > UIA_SURFACE_METADATA_RETENTION_SECONDS:
                store.pop(handle, None)
        return infos

    @staticmethod
    def _surface_id_for_handle(handle: int) -> str:
        return f"uia-{int(handle)}"

    def _preferred_surface_id(self, candidates: set[str] | list[str]) -> str:
        """Prefer the content-bearing core projection over a hosted app's frame projection."""
        def sort_key(surface: str) -> tuple[int, int, str]:
            try:
                handle = int(surface.removeprefix("uia-"))
            except Exception:
                handle = -1
            metadata = self._metadata_store().get(handle, {})
            return (1 if _is_uwp_frame_info(metadata) else 0, 0 if _is_uwp_core_info(metadata) else 1, surface)

        return min((str(item) for item in candidates), key=sort_key)

    @staticmethod
    def _surface_handle_alive(surface: str) -> bool:
        """IsWindow probe for a surface id's HWND. Unverifiable off-Windows reads as alive so
        nothing evicts blindly where the probe cannot run."""
        try:
            handle = int(str(surface).removeprefix("uia-"))
        except Exception:
            return True
        try:
            import win32gui
        except Exception:
            return True
        try:
            return bool(win32gui.IsWindow(handle))
        except Exception:
            return True

    def _surface_listable(self, surface: str, cache: list[list[int] | None]) -> bool:
        """Whether a pin target is resolvable through the same lookup _window_for uses.

        IsWindow alone keeps a suspended, cloaked content window "alive" after the listing stopped
        showing it, so the pin resolved every call to a surface _window_for could no longer find. The
        listing is computed once per chain walk; unverifiable (no pywin32) reads as listable.
        """
        try:
            handle = int(str(surface).removeprefix("uia-"))
        except (TypeError, ValueError):
            return True
        if not cache:
            try:
                cache.append(self._window_handles())
            except Exception:
                cache.append(None)
        handles = cache[0]
        return handles is None or handle in handles

    def _mapped_replacement(self, surface: str) -> str | None:
        """Follow the replacement chain, evicting pins whose target HWND is dead.

        Frame-to-core UWP pins are written on every scan while the pair lives but were never
        removed: after the app closed, the stale pin resolved bare snapshots and opens onto a dead
        surface — the measured calc cold-start failure. A dead target that itself remaps onward
        keeps the chain (the rebind case); a dead end evicts the pin entirely.
        """
        mapping = self._replacement_store()
        target = str(surface)
        seen = {target}
        listable: list[list[int] | None] = []
        while target in mapping:
            nxt = mapping[target]
            if nxt in seen:
                mapping.pop(target, None)
                return None
            seen.add(nxt)
            if not self._surface_handle_alive(nxt) or not self._surface_listable(nxt, listable):
                mapping.pop(target, None)
                if nxt in mapping:
                    target = nxt
                    continue
                return None
            target = nxt
        return target if target != surface else None

    def replacement_for(self, surface: str) -> str | None:
        """Canonical replacement surface id for a window already observed to have been replaced."""
        return self._mapped_replacement(surface)

    def resolve_replacement_surface(self, surface: str) -> str | None:
        """Certify a replacement for one explicitly requested missing surface, waiting briefly.

        Unlike passive canonicalization during surface synchronization, this probe only runs when a
        caller actually uses the old id, so windows that close permanently do not tax unrelated calls.
        """
        target = self._mapped_replacement(surface)
        if target:
            return target
        try:
            handle = int(str(surface).removeprefix("uia-"))
        except Exception:
            return None
        metadata = self._metadata_store().get(handle)
        if metadata is None or "missing_since" not in metadata:
            return None
        replacement = self._wait_for_replacement_surface(handle)
        return self._surface_id_for_handle(replacement) if replacement is not None else None

    def ensure_row_visible(self, surface: str, label: str, index: int) -> bool:
        """Scroll one direct-read listview row into the realized slice so UIA materializes a backing
        element for it. Virtualized SysListView32 rows exist in the direct-read data without any
        clickable UIA node until they enter the viewport; LVM_ENSUREVISIBLE forces exactly that.
        Returns True when a scroll message was delivered — the caller re-extracts and re-resolves."""
        try:
            canonical = self.canonical_surface(surface)
        except Exception:
            canonical = surface
        registry = getattr(self, "_direct_listviews", {}) or {}
        entries = list(registry.get(canonical) or registry.get(surface) or [])
        if not entries:
            return False
        matched = [entry for entry in entries if label and entry.get("label") == label]
        try:
            from grounder.extract.win32_listview import ensure_listview_row_visible
        except Exception:
            return False
        for entry in matched or entries:
            try:
                if ensure_listview_row_visible(int(entry.get("hwnd") or 0), int(index)):
                    return True
            except Exception:
                continue
        return False

    def canonical_surface(self, surface: str) -> str:
        return self.replacement_for(surface) or surface

    def _rebind_closed_surface(self, handle: int) -> int | None:
        """Bind a just-closed HWND to the unique recent replacement window of the same app, if any."""
        handle = int(handle)
        old_sid = self._surface_id_for_handle(handle)
        existing = self._mapped_replacement(old_sid)
        if existing:
            try:
                return int(existing.removeprefix("uia-"))
            except Exception:
                pass
        infos = self._scan_surface_infos()
        closed = self._metadata_store().get(handle)
        if closed is None:
            return None
        now = time.monotonic()
        missing_since = float(closed.get("missing_since", now))
        if now - missing_since > UIA_SURFACE_METADATA_RETENTION_SECONDS:
            return None
        close_reference = float(closed.get("last_seen", missing_since))
        matches: list[tuple[int, dict[str, Any]]] = []
        for candidate in infos:
            if int(candidate.get("handle", 0)) == handle or candidate.get("auxiliary"):
                # Shell chrome shares explorer.exe with Explorer windows but never replaces one.
                continue
            strength = _surface_identity_strength(closed, candidate)
            if not strength:
                continue
            first_seen = float(candidate.get("first_seen", now))
            # A long-lived sibling is not a replacement. Replacement windows may overlap the closing
            # window briefly, so allow a small pre-close appearance window without weakening identity.
            if first_seen < close_reference - UIA_SURFACE_REPLACEMENT_OVERLAP_SECONDS:
                continue
            matches.append((strength, candidate))
        if not matches:
            return None
        strongest = max(strength for strength, _candidate in matches)
        best = [candidate for strength, candidate in matches if strength == strongest]
        if len(best) != 1:
            return None
        replacement_handle = int(best[0]["handle"])
        self._replacement_store()[old_sid] = self._surface_id_for_handle(replacement_handle)
        return replacement_handle

    def _wait_for_replacement_surface(self, handle: int) -> int | None:
        return wait_until(
            lambda: self._rebind_closed_surface(handle) or None,
            UIA_SURFACE_REPLACEMENT_WAIT_SECONDS,
            interval=UIA_SURFACE_POLL_INTERVAL_SECONDS,
        )

    def _windows(self) -> list[Any]:
        """Enumerate visible top-level HWNDs directly, then wrap each as UIA.

        Desktop().windows() performs one deep root-tree query. Besides being slower, that query can omit
        owned modal WinForms windows while their owner is disabled. Win32 enumeration is shallow and exact;
        UIA is still the authority for each returned window's control tree.
        """
        try:
            import win32gui  # noqa: F401 - availability probe for the direct enumeration path
            from pywinauto.controls.uiawrapper import UIAWrapper
            from pywinauto.uia_element_info import UIAElementInfo
        except ImportError:
            try:
                return [w for w in self._desktop.windows() if w.window_text()]
            except Exception as exc:
                raise AdapterError("extract_failed", str(exc)) from exc
        try:
            handles = uia_listable_window_handles() or []
            out = []
            for hwnd in handles:
                try:
                    out.append(UIAWrapper(UIAElementInfo(hwnd)))
                except Exception:
                    continue
            return out
        except Exception as exc:
            raise AdapterError("extract_failed", str(exc)) from exc

    def surfaces(self) -> list[dict[str, Any]]:
        out = []
        seen = set()
        infos = self._scan_surface_infos()
        try:
            import win32gui
        except Exception:
            win32gui = None
        for surface_info in infos:
            handle = int(surface_info["handle"])
            try:
                foreground = int(win32gui.GetForegroundWindow()) if win32gui is not None else 0
                active = bool(foreground == handle)
                if active and int(surface_info.get("paired_core_handle") or 0):
                    active = False
                elif int(surface_info.get("paired_frame_handle") or 0) == foreground:
                    active = True
            except Exception:
                active = False
            process = str(surface_info.get("pid") or "")
            sid = self._surface_id_for_handle(handle)
            seen.add(sid)
            info = self._surfaces.setdefault(sid, {"id": sid, "kind": "desktop.window", "parent": None, "adapter": self.name})
            self.declared_apps.add(process)
            info.update({"title": str(surface_info.get("title") or ""), "active": active, "handle": handle, "app": process,
                         "pid": surface_info.get("pid"), "exe_base": str(surface_info.get("exe_base") or ""),
                         "class_name": str(surface_info.get("class_name") or ""), "rect": list(surface_info.get("rect") or []),
                         "owner_handle": int(surface_info.get("owner_handle") or 0)})
            if surface_info.get("auxiliary"):
                # Shell chrome (the taskbar) is listed and addressable by id, but never the implicit
                # default surface unless it really holds foreground.
                info["auxiliary"] = str(surface_info["auxiliary"])
            else:
                info.pop("auxiliary", None)
            try:
                folder_paths = getattr(self, "_surface_folder_paths", None)
                if folder_paths is None or time.monotonic() - getattr(self, "_surface_folder_paths_at", 0.0) > 5.0:
                    folder_paths = shell_folder_paths_by_hwnd()
                    self._surface_folder_paths = folder_paths
                    self._surface_folder_paths_at = time.monotonic()
                path = folder_paths.get(handle)
                if path:
                    info["path"] = path
                else:
                    info.pop("path", None)
            except Exception:
                pass
            out.append(dict(info, supported_operations=self.supported_operations()))
        self._note_popup_owners(out)
        for sid in list(self._surfaces):
            if sid not in seen:
                self._surfaces.pop(sid, None)
                self._last_pages.pop(sid, None)
                self._last_uia_elements.pop(sid, None)
                try:
                    getattr(self, "_window_wrappers", {}).pop(int(sid.removeprefix("uia-")), None)
                except Exception:
                    pass
        return out

    def _note_popup_owners(self, infos: list[dict[str, Any]]) -> None:
        """Remember which application window each open popup/flyout surface belongs to.

        A popup is its own surface with its own revision, so opening or closing one never disturbs the
        owner's refs. When the popup closes (a clicked menu item, Escape) its id keeps resolving to the
        owner, so the rest of a batch and the next call continue on the window the popup served.
        """
        owners: dict[str, str] = getattr(self, "_popup_owners", None) or {}
        last_active: dict[str, str] = getattr(self, "_last_active_window_by_pid", None) or {}
        by_handle = {int(info.get("handle") or 0): info for info in infos}

        def is_popup(info: dict[str, Any]) -> bool:
            return uia_is_popup_window(info.get("class_name"), info.get("title"))

        for info in infos:
            if info.get("active") and not is_popup(info) and not info.get("auxiliary"):
                last_active[str(info.get("pid") or "")] = str(info["id"])
        live = {str(info["id"]) for info in infos}
        for info in infos:
            sid = str(info["id"])
            if not is_popup(info):
                continue
            owner_info = by_handle.get(int(info.get("owner_handle") or 0))
            owner = str(owner_info["id"]) if owner_info is not None and not is_popup(owner_info) else ""
            pid = str(info.get("pid") or "")
            if not owner and last_active.get(pid) in live:
                owner = last_active[pid]
            if not owner:
                peers = [
                    str(other["id"]) for other in infos
                    if str(other.get("pid") or "") == pid and not is_popup(other) and not other.get("auxiliary")
                ]
                owner = peers[0] if len(peers) == 1 else ""
            if owner and owner != sid:
                owners.setdefault(sid, owner)
        for sid, owner in list(owners.items()):
            if owner not in live:
                owners.pop(sid, None)
        self._popup_owners = owners
        self._last_active_window_by_pid = {pid: sid for pid, sid in last_active.items() if sid in live}

    def popup_owner_for(self, surface: str) -> str | None:
        """The live application window a (possibly closed) popup surface belonged to."""
        owner = (getattr(self, "_popup_owners", None) or {}).get(str(surface))
        if owner and owner != surface and self._surface_handle_alive(owner):
            return owner
        return None

    def _active_window(self) -> Any:
        handles = self._window_handles()
        if handles is not None:
            try:
                import win32gui

                foreground = int(win32gui.GetForegroundWindow() or 0)
            except Exception:
                foreground = 0
            if foreground in handles:
                return self._wrap_window_handle(foreground)
        else:
            for window in self._windows():
                try:
                    if window.is_active():
                        return window
                except Exception:
                    continue
        raise AdapterError("unknown_surface", "no active UIA window")

    def surface_alive(self, surface: str) -> bool:
        """Cheap liveness probe for cache validation — no extraction, just the handle."""
        if surface in {"uia-active", "uia-focused"}:
            return True
        try:
            handle = int(str(self.canonical_surface(surface)).removeprefix("uia-"))
        except (ValueError, AttributeError):
            return True
        try:
            import win32gui

            return bool(win32gui.IsWindow(handle))
        except Exception:
            return True

    def _window_for(self, surface: str):
        if surface in {"uia-active", "uia-focused"}:
            return self._active_window()
        requested = str(surface)
        surface = self.canonical_surface(surface)
        try:
            handle = int(surface.removeprefix("uia-"))
        except ValueError as exc:
            raise AdapterError("unknown_surface", f"unknown UIA surface {surface!r}") from exc
        handles = self._window_handles()
        if handles is not None:
            if handle in handles:
                return self._wrap_window_handle(handle)
            if surface != requested:
                # The pinned replacement is no longer listable but the requested window is: the pin is
                # stale (a suspended content window), so drop it and serve the requested frame itself.
                try:
                    requested_handle = int(requested.removeprefix("uia-"))
                except ValueError:
                    requested_handle = None
                if requested_handle is not None and requested_handle in handles:
                    self._replacement_store().pop(requested, None)
                    return self._wrap_window_handle(requested_handle)
            if surface == requested and handle == foreground_window_handle() and self._handle_visible(handle):
                # The foreground window is on screen by definition even when the listing filter
                # missed it (a dialog mid fade-in, a layered toolkit window): it stays addressable.
                return self._wrap_window_handle(handle)
        else:
            for window in self._windows():
                if _window_handle(window) == handle:
                    return window
        if handle in self._metadata_store():
            replacement = self._wait_for_replacement_surface(handle)
            if replacement is not None:
                return self._wrap_window_handle(replacement)
        if surface in self._surfaces or handle in self._metadata_store():
            raise AdapterError("unavailable", f"UIA surface {surface!r} closed during or after the action")
        raise AdapterError("unknown_surface", f"unknown UIA surface {surface!r}")

    def snapshot(self, surface: str) -> Page:
        canonical = surface
        extraction_notes: list[str] = []
        partial_tree = False
        unbound_popup = False
        registry: list[dict[str, Any]] = []
        if surface in {"uia-active", "uia-focused"}:
            page = dump_focused_window()
        else:
            window = self._window_for(surface)
            canonical = self.canonical_surface(surface)

            def walk() -> tuple[Any, dict[str, Any], Any]:
                nonlocal partial_tree, unbound_popup
                handle = _window_handle(window)
                fat_lists = _fat_listview_hwnds(handle or 0)
                if fat_lists:
                    # Bounded lazy walk: the single-batch subtree cache would block inside the
                    # provider for minutes on these windows. Rows still arrive complete through
                    # the win32 row provider below; only the element subtrees are capped.
                    node, by_path, meta = serialize_uia_element_lazy(
                        window.element_info.element,
                        handle=handle,
                        fat_list_hwnds=fat_lists,
                    )
                    rows_note = "legacy list view rows are read directly and complete in the rows data"
                    partial_tree = partial_tree or any(meta.get(key) for key in ("capped_lists", "deadline_exceeded", "truncated"))
                    if meta.get("capped_lists"):
                        extraction_notes.append(
                            f"large list view exposes only the first rows as clickable refs; {rows_note}"
                        )
                    if meta.get("deadline_exceeded"):
                        extraction_notes.append("extraction hit its time budget; the tree is partial")
                    elif meta.get("truncated"):
                        extraction_notes.append("parts of the control tree were truncated to stay within budget")
                else:
                    try:
                        node, by_path = serialize_uia_element_cached(
                            window.element_info.element,
                            handle=handle,
                        )
                    except Exception:
                        node = serialize_uia_element(window.element_info)
                        by_path = {}
                try:
                    from grounder.extract.uia import graft_open_popup_menus

                    grafted_popups = graft_open_popup_menus(node, by_path)
                    if grafted_popups:
                        # Top-level popup discovery does not certify the menu's owner.
                        unbound_popup = True
                        extraction_notes.append("an open menu is exposed as clickable refs at the end of the tree")
                except Exception:
                    partial_tree = True
                partial_tree = partial_tree or bool(node.get("_grounder_partial_tree"))
                populate_win32_visible_text_tree(node)
                augment_explorer_shell_item_names(node, explorer_shell_items(window))
                return node, by_path, {"window": node, "title": window.window_text()}

            # A hung extraction must never eat the attempt. The walk runs bounded internally for
            # fat-list windows, but a pathological COM call can in theory block any path, so the
            # whole extraction is time-capped here as well: past the budget the surface degrades
            # to an honest near-empty page (keyboard/screenshot still work) instead of consuming
            # the agent's entire timeout. The stuck thread is daemonized and harmlessly finishes
            # or dies with the process.
            import threading as _threading

            extraction: dict[str, Any] = {}

            def run_walk() -> None:
                try:
                    extraction["result"] = walk()
                except Exception:
                    extraction["error"] = True

            worker = _threading.Thread(target=run_walk, daemon=True)
            worker.start()
            worker.join(timeout=25.0)
            if "result" in extraction:
                rawnode, elements_by_path, raw = extraction["result"]
            else:
                partial_tree = True
                extraction_notes.append("extraction timed out and was cut off; the control tree is unavailable for this surface")
                handle = _window_handle(window)
                empty_node = {
                    "control_type": "window", "name": window.window_text() or "", "automation_id": "",
                    "runtime_id": "", "native_window_handle": int(handle or 0), "rect": [0, 0, 0, 0],
                    "enabled": True, "offscreen": False, "focused": False, "is_dialog": False,
                    "patterns": {}, "children": [],
                }
                rawnode, elements_by_path, raw = empty_node, {}, {"window": empty_node, "title": window.window_text()}
            page = page_from_tree(raw, page_id=canonical, site=window.window_text() or "windows", row_provider=_win32_direct_row_provider(_window_handle(window) or 0, registry))
            cut_off = any("timed out" in str(note) for note in extraction_notes)
            if len(page.elements) < 5 and not cut_off:
                # UWP frames are empty shells: the content lives in a child core window neither the
                # frame walk nor top-level enumeration reaches. Rebind the walk to that child.
                handle = _window_handle(window)
                child = self._content_child_handle(handle) if handle else None
                if child:
                    try:
                        window = self._wrap_window_handle(child)
                        rawnode, elements_by_path, raw = walk()
                        page = page_from_tree(raw, page_id=canonical, site=window.window_text() or "windows", row_provider=_win32_direct_row_provider(handle or 0, registry))
                    except Exception:
                        pass
            if len(page.elements) < 5 and not cut_off:
                # A minimized or never-realized window (XAML apps above all) walks to an empty tree:
                # the content simply does not exist in UIA until the window is shown. A user cannot
                # read such a window either — restore/foreground it and walk again, which is what the
                # read would have meant all along. XAML content realization lags the foreground flip by
                # a visible margin (Calculator/Settings intermittently read empty for over a second),
                # so retry with growing waits instead of giving up after one fast attempt.
                for wait in (0.4, 0.8):
                    if len(page.elements) >= 5:
                        break
                    try:
                        activate_uia_window(window)
                        time.sleep(wait)
                        handle = _window_handle(window)
                        child = self._content_child_handle(handle) if handle else None
                        if child:
                            # The core window can materialize after the first walk: XAML apps create it
                            # during the first foreground render, so re-resolve on every retry.
                            window = self._wrap_window_handle(child)
                        rawnode, elements_by_path, raw = walk()
                        page = page_from_tree(raw, page_id=canonical, site=window.window_text() or "windows", row_provider=_win32_direct_row_provider(_window_handle(window) or 0, registry))
                    except Exception:
                        break
            self._last_uia_elements[canonical] = (
                live_uia_elements_by_node_id(rawnode, elements_by_path) if elements_by_path else {}
            )
        direct_listviews = getattr(self, "_direct_listviews", None)
        if direct_listviews is None:
            direct_listviews = self._direct_listviews = {}
        direct_listviews[canonical] = registry
        for element in page.elements:
            if not element.node_id:
                element.node_id = f"uia{element.id}"
        if unbound_popup:
            page._grounder_unbound_popup = True
        if partial_tree:
            page._grounder_partial_tree = True
        notes = list(extraction_notes)
        # Sparse-tree disclosure: a surface exposing almost no actionable structure is not going to
        # grow one by re-snapshotting. Saying so once keeps agents from re-snapshotting hopefully
        # and committing to refs that cannot act.
        actionable = sum(1 for element in page.elements if element.role not in {"text", "image", "other"})
        if len(page.elements) < 8 and actionable < 4:
            notes.append(
                "this surface exposes almost no actionable controls to automation; prefer keyboard input, "
                "menus, or screenshot coordinates instead of re-snapshotting"
            )
        if notes:
            summary = " ".join(str(n) for n in notes if n)
            existing = str(getattr(page, "detail_summary", "") or "")
            page.detail_summary = (existing + " " + summary).strip() if existing else summary
        self._last_pages[canonical if surface not in {"uia-active", "uia-focused"} else surface] = page
        return page

    def _activation_window_for(self, window: Any) -> Any:
        """Return the user-visible frame projection used to focus a hosted core window."""
        handle = _window_handle(window)
        if handle is None:
            return window
        paired_frame = int((self._metadata_store().get(handle) or {}).get("paired_frame_handle") or 0)
        if paired_frame:
            try:
                return self._wrap_window_handle(paired_frame)
            except Exception:
                pass
        return window

    def wait_for_new_surface(self, before: set[str], timeout: float = 8.0) -> str:
        """Wait until window enumeration observes a stable surface absent from `before`.

        Hosted Windows apps often expose a frame HWND and a content-bearing core HWND together. The
        preference is purely structural, so a launch binds to the projection that can expose app content
        while still falling back to ordinary single-window applications unchanged.
        """
        candidate = ""
        candidate_since = 0.0
        observations = 0

        def appeared() -> str | None:
            nonlocal candidate, candidate_since, observations
            current = {info["id"] for info in self.surfaces()}
            new = set(current - before)
            if candidate:
                replacement = self.replacement_for(candidate)
                if replacement in new:
                    candidate = str(replacement)
            preferred = self._preferred_surface_id(new) if new else ""
            if preferred != candidate:
                candidate = preferred
                candidate_since = time.monotonic() if preferred else 0.0
                observations = 1 if preferred else 0
                return None
            if not candidate:
                return None
            observations += 1
            if observations < 3:
                return None
            try:
                handle = int(candidate.removeprefix("uia-"))
            except Exception:
                handle = 0
            metadata = self._metadata_store().get(handle, {})
            # A bare application frame is only the host projection. Hold it briefly for its paired
            # content projection instead of settling on the sparse chrome window during startup.
            if (
                _is_uwp_frame_info(metadata)
                and not metadata.get("paired_core_handle")
                and time.monotonic() - candidate_since < 1.0
            ):
                return None
            return candidate

        found = wait_until(appeared, timeout, interval=UIA_SURFACE_POLL_INTERVAL_SECONDS)
        if found:
            return found
        active = next((info["id"] for info in self.surfaces() if info.get("active")), "")
        if active:
            return active
        raise AdapterError("open_failed", "the target did not expose an observable window")

    def _wait_for_surface(self, before: set[str], timeout: float = 8.0) -> str:
        return self.wait_for_new_surface(before, timeout)

    @staticmethod
    def _content_is_populated(page: Page) -> bool:
        return bool(
            len(page.elements) >= 5
            or any(collection.rows or collection.coverage.get("state") not in {"", "empty"} for collection in page.collections)
        )

    @staticmethod
    def _content_signature(page: Page) -> tuple[Any, ...]:
        return (
            len(page.elements),
            tuple(
                (element.role, element.text, element.checked, element.selected, element.expanded, element.value, element.enabled)
                for element in page.elements[:100]
            ),
            tuple((collection.id, len(collection.rows), str((collection.coverage or {}).get("state") or "")) for collection in page.collections[:20]),
        )

    def navigation_content_ready(self, page: Page, elapsed: float) -> bool:
        """Bounded desktop content readiness shared by explicit opens and destination navigation.

        Rich trees return as soon as they are stable. Genuinely sparse utility windows are accepted after
        a short unchanged grace period instead of charging the full late-loading budget to every open.
        """
        return self._content_is_populated(page) or elapsed >= 1.0

    def wait_for_content_ready(self, surface: str, timeout: float = 6.0) -> tuple[str, Page | None]:
        """Follow surface replacement and wait briefly for a populated, stable content tree."""
        current = self.canonical_surface(surface)
        latest: Page | None = None
        last_signature: tuple[Any, ...] | None = None
        sparse_stable_since: float | None = None

        def ready() -> Page | None:
            nonlocal current, latest, last_signature, sparse_stable_since
            try:
                page = self.snapshot(current)
            except AdapterError as exc:
                replacement = self.replacement_for(current)
                if replacement:
                    current = replacement
                    return None
                if exc.code == "unavailable":
                    return None
                raise
            latest = page
            signature = self._content_signature(page)
            stable = signature == last_signature
            last_signature = signature
            now = time.monotonic()
            if self._content_is_populated(page):
                sparse_stable_since = None
                return page if stable else None
            if not stable:
                sparse_stable_since = None
                return None
            sparse_stable_since = sparse_stable_since or now
            return page if now - sparse_stable_since >= 1.0 else None

        page = wait_until(ready, timeout, interval=0.1)
        return self.canonical_surface(current), page or latest

    def cached_action_available(self, surface: str, node: dict[str, Any] | None) -> bool:
        """A live UIA ref remains valid because extraction keeps its full-reference automation element."""
        node_id = str(node.get("node_id") if isinstance(node, dict) else node or "")
        cached = self._last_uia_elements.get(surface, {}).get(node_id)
        if cached is None:
            return False
        element, _ = cached
        try:
            shallow_current_uia_element(element)
            return True
        except Exception:
            return False

    def open_target(self, kind: str, target: str, disposition: str = "current") -> str:
        if kind in {"surface", "window"}:
            window = self._window_for(target)
            activated = activate_uia_window(self._activation_window_for(window))
            if not activated:
                try:
                    window.set_focus()
                except Exception:
                    pass
            return target
        if kind == "menu":
            surface = next((info["id"] for info in self.surfaces() if info.get("active")), "")
            if not surface:
                raise AdapterError("unknown_surface", "no active UIA surface is open for a menu target")
            self.act(surface, {"op": "menu", "path": target}, None)
            return surface
        if kind not in {"app", "document"}:
            raise AdapterError("unsupported", self.capability_notes.get(f"open_{kind}", f"opening {kind} targets is unsupported"))
        if not target:
            raise AdapterError("invalid_argument", f"{kind} target is empty")
        before = {info["id"] for info in self.surfaces()}
        shell_plan = uia_shell_launch(kind, target)
        try:
            if shell_plan is not None and shell_plan.get("startfile"):
                os.startfile(str(shell_plan["startfile"]))  # type: ignore[attr-defined]
            elif shell_plan is not None:
                subprocess.Popen(list(shell_plan["argv"]), shell=False)
            elif kind == "app":
                subprocess.Popen([target], shell=False)
            else:
                os.startfile(target)  # type: ignore[attr-defined]
        except Exception as exc:
            raise AdapterError("open_failed", uia_open_failure_detail(target, exc)) from exc
        surface = self._wait_for_surface(before)
        try:
            activate_uia_window(self._activation_window_for(self._window_for(surface)))
        except Exception:
            pass
        surface, _opened_page = self.wait_for_content_ready(surface)
        try:
            activate_uia_window(self._activation_window_for(self._window_for(surface)))
        except Exception:
            pass
        return surface

    def _element_for_action(self, surface: str, node_id: str | None) -> Element | None:
        if node_id is None:
            return None
        page = self._last_pages.get(surface) or self.snapshot(surface)
        element = next((item for item in page.elements if item.node_id == node_id), None)
        if element is None:
            raise AdapterError("stale_ref", f"node {node_id!r} is absent from the current UIA snapshot")
        return element

    def act(self, surface: str, action: dict[str, Any], node_id: str | None = None) -> dict[str, Any]:
        op = str(action.get("op", ""))
        if not self.capabilities.get(op):
            raise AdapterError("unsupported", self.capability_notes.get(op, "unsupported UIA action"))
        window = self._window_for(surface)
        canonical = self.canonical_surface(surface)
        info = self._surfaces.get(canonical, self._surfaces.get(surface, {}))
        element = self._element_for_action(canonical, node_id)
        enforce_desktop_safety(
            element,
            action,
            self.safety_policy,
            app=str(info.get("app", "")),
            window_title=str(info.get("title") or info.get("window_title") or ""),
            created_documents=self.created_documents,
        )
        control = None
        if op != "click_at":
            # coordinate_target already rejects app overrides, so coordinates skip cross-app resolution.
            resolve_declared_app(str(info.get("app", "")), action, self.declared_apps)
            if node_id is not None:
                located = locate_uia_control(window, node_id, cached_elements=getattr(self, "_last_uia_elements", {}).get(canonical))
                if element is not None:
                    validate_live_node(located.node, element)
                control = located.control
        target_control = None
        coordinate_drag = False
        if op == "drag" and action.get("_to_node_id"):
            target_node_id = str(action.get("_to_node_id") or "")
            target_control = locate_uia_control(window, target_node_id, cached_elements=getattr(self, "_last_uia_elements", {}).get(canonical)).control
        elif op == "drag":
            coordinate_drag = True
        if op in ("select_files", "move_files", "copy_files"):
            # Bulk multi-select/transfer by file name: one deterministic server-side pass replaces
            # the find-then-ctrl+click-per-row dance, which is where Explorer copy/move batches
            # bleed turns. Rows are ctrl+clicked in the order given, exactly as a user would.
            names = action.get("names")
            if not isinstance(names, list) or not names or not all(isinstance(n, str) and n.strip() for n in names):
                raise AdapterError("invalid_argument", f"{op} requires names: a non-empty list of file names")
            if op == "select_files":
                result = self._select_files_by_name(window, canonical, names)
            else:
                destination = str(action.get("destination") or "")
                if not destination.strip():
                    raise AdapterError("invalid_argument", f"{op} requires destination: the target subfolder name")
                result = self._transfer_files_to_folder(window, canonical, names, destination, move=(op == "move_files"))
            before_page0 = self._last_pages.get(canonical)
            before0 = {"title": before_page0.title if before_page0 else window.window_text(), "url": before_page0.url if before_page0 else ""}
            receipt0 = {"before": before0, "after": dict(before0), "dispatched_at": time.time(), **result}
            try:
                import win32gui

                handle0 = _window_handle(window)
                receipt0["window_open"] = handle0 is not None and bool(win32gui.IsWindow(handle0))
                receipt0["window_changed"] = not receipt0["window_open"]
            except Exception:
                receipt0["window_open"] = False
                receipt0["window_changed"] = True
            if canonical != surface:
                receipt0["surface_rebound"] = {"from": surface, "to": canonical}
            return receipt0
        before_page = self._last_pages.get(canonical)
        before = {"title": before_page.title if before_page else window.window_text(), "url": before_page.url if before_page else ""}
        shell_chord = uia_shell_chord(action.get("chord")) if op == "key" else None
        shell_before = {str(item["id"]) for item in self.surfaces()} if shell_chord and shell_chord != "WIN+D" else None
        windows_before = _process_window_handles(window) if op in UIA_MODAL_TOLERANT_OPS else None
        try:
            action_window = self._activation_window_for(window) if op == "focus" else window
            if op == "click_at":
                result = self._click_at(window, canonical, action)
            elif coordinate_drag:
                result = self._drag_at(window, canonical, action, control)
            else:
                result = perform_uia_action(action_window, control, action, element, target_control)
            if action.get("discard_created_document") is True:
                self.created_documents.discard(str(info.get("app", "")), str(info.get("title") or info.get("window_title") or ""))
        except AdapterError as exc:
            tolerated = _modal_opened_during_com_error(window, windows_before, exc, op) if exc.code == "action_failed" else None
            if tolerated is None:
                raise
            result = tolerated
        except Exception as exc:
            tolerated = _modal_opened_during_com_error(window, windows_before, exc, op)
            if tolerated is None:
                raise AdapterError("action_failed", str(exc)) from exc
            result = tolerated
        if shell_before is not None:
            self._note_shell_chord_surface(shell_chord or "", shell_before, result)
        receipt = {"before": before, "after": dict(before), "dispatched_at": time.time(), **result}
        # Certify window survival so batch execution can defer per-step re-extraction for
        # non-structural actions. Without this signal every key/type step paid a full tree walk —
        # the dominant instrumented cost in Explorer batches. A dead handle blocks deferral and
        # the strict post-extraction path reports the closure instead.
        try:
            import win32gui

            handle = _window_handle(window)
            alive = handle is not None and bool(win32gui.IsWindow(handle))
        except Exception:
            alive = False
        receipt["window_open"] = alive
        receipt["window_changed"] = not alive
        if canonical != surface:
            receipt["surface_rebound"] = {"from": surface, "to": canonical}
        return receipt

    def _note_shell_chord_surface(self, chord: str, before: set[str], result: dict[str, Any]) -> None:
        """Wait for the window or flyout a Windows-key chord opens and name it in the receipt.

        The shell opens it in its own process (Explorer, Settings, Start), so the generic same-process
        arrival filter would hide it; shell_opened_surfaces lets the server disclose it."""
        timeout = 6.0 if chord in UIA_SHELL_CHORDS_OPENING_WINDOWS else 2.0
        try:
            opened = self.wait_for_new_surface(before, timeout)
        except Exception:
            opened = ""
        if not opened or opened in before:
            self.shell_opened_surfaces = set()
            return
        self.shell_opened_surfaces = {opened}
        title = str((self._surfaces.get(opened) or {}).get("title") or "")
        result["shell_surface"] = {"surface": opened, **({"title": title} if title else {})}

    def _select_files_by_name(self, window: Any, canonical: str, names: list[str]) -> dict[str, Any]:
        """Ctrl+click Explorer rows whose names match `names`, in one deterministic pass.

        Authoritative semantic/path identities override display labels. Hidden-extension fallback
        requires a fresh shell inventory proving that the displayed stem is unique.
        Bounded paging handles virtualized rows; absent or ambiguous identities report as missing.
        A fresh, unique authoritative match for every request avoids the initial top scan.
        """
        handle = _window_handle(window)
        if handle is None or foreground_window_handle() != handle:
            try:
                activate_uia_window(window)
            except Exception:
                pass
        if handle is None or foreground_window_handle() != handle:
            raise AdapterError("unavailable", "the target window did not receive foreground focus; key input is refused")
        if len(set(map(normalize, names))) != len(names):
            raise AdapterError("invalid_argument", "file names must be distinct")
        self.snapshot(canonical)
        rows, cached = self._explorer_cached_rows(canonical)
        viewport = RowIndex([node for _, node in rows])
        exact_visible = all(viewport.match(name) is not None for name in names)

        selected: list[str] = []
        missing: list[str] = []
        clicked_any = False

        # Modifier forwarding through pywinauto's click wrappers is unreliable across versions:
        # when it is silently dropped each click replaces the selection and only the last-clicked
        # row survives — the exact failure observed in live transfer verification. Hold CTRL at
        # the hardware level across every additive click instead; it does not depend on wrapper
        # internals at all.
        ctrl_state = {"held": False}

        def ctrl_hold() -> None:
            if ctrl_state["held"]:
                return
            try:
                import ctypes

                ctypes.windll.user32.keybd_event(0xA2, 0, 0, 0)  # VK_LCONTROL down
                ctrl_state["held"] = True
            except Exception as exc:
                raise AdapterError("action_failed", "could not hold Ctrl for additive selection") from exc

        def ctrl_release() -> None:
            if not ctrl_state["held"]:
                return
            try:
                import ctypes

                ctypes.windll.user32.keybd_event(0xA2, 0, 2, 0)  # VK_LCONTROL up
            except Exception:
                pass
            ctrl_state["held"] = False

        def click_row(node_id: str, cached_elements: Any, requested: str) -> None:
            nonlocal clicked_any
            located = _live_explorer_row(window, node_id, cached_elements, requested)
            control = located.control
            # SelectionItemPattern is the deterministic primitive: Select/AddToSelection are direct
            # UIA calls — no mouse coordinates, no modifier keys, no foreground dependence, and no
            # click-on-already-selected-row semantics (which silently collapse or drag the group).
            try:
                iface = control.iface_selection_item
            except Exception:
                iface = None
            if iface is not None:
                try:
                    if clicked_any:
                        iface.AddToSelection()
                    else:
                        iface.Select()
                    if not iface.CurrentIsSelected:
                        time.sleep(0.1)
                        if not iface.CurrentIsSelected:
                            raise AdapterError("action_failed", "Explorer selection was not confirmed")
                except AdapterError:
                    raise
                except Exception as exc:
                    # An uncertain dispatch must not toggle the same row with a physical click.
                    raise AdapterError("action_failed", "Explorer selection outcome is unknown") from exc
            else:
                if clicked_any:
                    ctrl_hold()
                clicked = _input_click_control(control, window)
                if clicked is None:
                    ctrl_release()
                    raise AdapterError("action_failed", "could not ctrl+click the row")
                time.sleep(0.15)
            clicked_any = True

        pending = list(names)
        # Explorer virtualizes rows: anything below the fold simply does not exist in UIA. Scanning
        # one viewport only would report every lower file missing, so page down and re-extract —
        # the same scan a user performs — until the row set stops changing (the bottom) or the
        # page budget runs out. Selection survives scrolling, so already-clicked rows stay put.
        # Normalize to the top first: scans begun mid-list would miss everything above.
        try:
            if not exact_visible:
                self._scroll_list_to_top(window, canonical)
            previous_signature = None
            for page_num in range(9):
                rows, cached = self._explorer_cached_rows(canonical)
                viewport = RowIndex([node for _, node in rows])
                inventory = None
                if any(viewport.match(name) is None for name in pending):
                    inventory = NameInventory([item[1] for item in explorer_shell_items(window)])
                still_missing: list[str] = []
                for name in pending:
                    index = viewport.match(name, inventory)
                    hit = rows[index] if index is not None else None
                    if hit is None:
                        still_missing.append(name)
                        continue
                    click_row(hit[0], cached, name)
                    selected.append(name)
                pending = still_missing
                if not pending:
                    break
                signature = row_signature(rows)
                if page_num == 8 or signature == previous_signature:
                    break
                previous_signature = signature
                try:
                    # Keyboard paging depends on list focus, which composite callers cannot guarantee;
                    # the scroll op drives the scroll pattern or wheel input directly at the control.
                    anchor = None
                    if rows:
                        try:
                            anchor = locate_uia_control(window, rows[0][0], cached_elements=cached).control
                        except Exception:
                            anchor = None
                    _perform_uia_scroll(window, anchor, {"op": "scroll", "direction": "down", "pages": 1})
                except Exception:
                    break
                time.sleep(0.45)
                try:
                    self.snapshot(canonical)
                except Exception:
                    break
        finally:
            ctrl_release()
        missing = pending
        return {"method": "ctrl+click by name", "selected": selected, "missing": missing, "structure_mutating": False}

    def _explorer_cached_rows(self, canonical: str) -> tuple[list[tuple[str, dict[str, Any]]], Any]:
        cached = getattr(self, "_last_uia_elements", {}).get(canonical) or {}
        rows = [(nid, pair[1]) for nid, pair in cached.items()
                if isinstance(pair, (list, tuple)) and len(pair) == 2 and isinstance(pair[1], dict)
                and str(pair[1].get("control_type", "")).casefold() in {"listitem", "dataitem"}]
        return rows, cached

    def _scroll_list_to_top(self, window: Any, canonical: str) -> None:
        """Normalize a virtualized Explorer listing to its first page.

        Composite scans page downward only, but Explorer sorts folders before files, so a scan
        begun mid-list never sees rows above the current viewport. Scrolling up until the row
        set stops changing costs at most a few hundred milliseconds per extra page."""
        for _ in range(8):
            rows, cached = self._explorer_cached_rows(canonical)
            rows_before = row_signature(rows)
            try:
                anchor = None
                if rows:
                    try:
                        anchor = locate_uia_control(window, rows[0][0], cached_elements=cached).control
                    except Exception:
                        anchor = None
                _perform_uia_scroll(window, anchor, {"op": "scroll", "direction": "up", "pages": 2})
            except Exception:
                break
            time.sleep(0.4)
            try:
                self.snapshot(canonical)
            except Exception:
                break
            rows, _ = self._explorer_cached_rows(canonical)
            rows_after = row_signature(rows)
            if rows_after == rows_before:
                break

    def _find_row_with_paging(self, window: Any, canonical: str, query: str) -> tuple[str, Any] | None:
        """Scan Explorer rows for one exact name match, paging down for virtualized rows."""
        self.snapshot(canonical)
        rows, cached = self._explorer_cached_rows(canonical)
        index = RowIndex([node for _, node in rows]).match(query)
        if index is not None:
            return rows[index][0], cached
        self._scroll_list_to_top(window, canonical)
        previous_signature = None
        for page_num in range(9):
            rows, cached = self._explorer_cached_rows(canonical)
            viewport = RowIndex([node for _, node in rows])
            index = viewport.match(query)
            if index is None:
                index = viewport.match(query, NameInventory([item[1] for item in explorer_shell_items(window)]))
            if index is not None:
                return rows[index][0], cached
            signature = row_signature(rows)
            if page_num == 8 or signature == previous_signature:
                break
            previous_signature = signature
            try:
                anchor = None
                if rows:
                    try:
                        anchor = locate_uia_control(window, rows[0][0], cached_elements=cached).control
                    except Exception:
                        anchor = None
                _perform_uia_scroll(window, anchor, {"op": "scroll", "direction": "down", "pages": 1})
            except Exception:
                break
            time.sleep(0.45)
            try:
                self.snapshot(canonical)
            except Exception:
                break
        return None

    def _transfer_files_to_folder(self, window: Any, canonical: str, names: list[str], destination: str, move: bool) -> dict[str, Any]:
        """Composite file transfer: select `names`, cut/copy, enter `destination` subfolder, paste.

        Replaces the 30-50 call select-cut-navigate-paste-verify dance that dominates Explorer
        multi-file task cost. Anything not verifiable is reported in the receipt rather than
        silently dropped: files absent from the source folder abort before the clipboard is
        touched. Verification requires an absent-to-present destination path transition,
        plus source disappearance for moves, using bounded fresh local filesystem reads."""
        if any(not name or ntpath.basename(name) != name or ":" in name or name.endswith((".", " "))
               for name in [*names, destination]):
            raise AdapterError("invalid_argument", "Explorer transfers require file and subfolder names")
        sel = self._select_files_by_name(window, canonical, names)
        if sel["missing"]:
            raise AdapterError(
                "action_failed",
                "could not uniquely locate these files in the current folder view: " + ", ".join(sel["missing"]),
            )
        if not sel["selected"]:
            raise AdapterError("action_failed", "none of the named files could be selected")
        handle = _window_handle(window)

        def send(keys: str) -> None:
            if handle is None or foreground_window_handle() != handle:
                raise AdapterError("unavailable", "Explorer lost foreground focus; keyboard input was refused")
            _send_key_sequence(window, keys)

        source = _explorer_transfer_view(handle, selection=True) if handle is not None else None
        if not source or sorted(map(normalize, source[1])) != sorted(
            normalize(ntpath.join(source[0], name)) for name in names
        ):
            raise AdapterError("action_failed", "Explorer did not confirm the exact selected files before copy or cut")
        target = ntpath.join(source[0], destination)
        target_path = normalize(target)
        source_paths = [ntpath.join(source[0], name) for name in names]
        destination_paths = [ntpath.join(target, name) for name in names]
        evidence_paths = source_paths + destination_paths
        baseline = _explorer_transfer_presence(evidence_paths)
        if baseline is None:
            raise AdapterError("action_failed", "local transfer arrival evidence is unavailable; clipboard input was refused")
        if any(baseline[normalize(path)] for path in destination_paths):
            raise AdapterError("action_failed", "destination already contains a requested name; clipboard input was refused")
        if not all(baseline[normalize(path)] for path in source_paths):
            raise AdapterError("stale_ref", "source files disappeared before copy or cut")
        if not os.path.isdir(target):
            raise AdapterError("invalid_argument", "the Explorer destination must be an existing subfolder")
        send("^x" if move else "^c")
        time.sleep(0.3)
        found = self._find_row_with_paging(window, canonical, destination)
        if found is None:
            raise AdapterError(
                "action_failed",
                f"could not uniquely locate destination folder '{destination}' after clipboard preparation; paste was not attempted",
            )
        node_id, cached = found
        located = _live_explorer_row(window, node_id, cached, destination)
        if normalize(located.node.get("shell_path")) != target_path or not os.path.isdir(target):
            raise AdapterError("stale_ref", "Explorer destination no longer belongs to the source folder")
        clicked = _input_click_control(located.control, window)
        if clicked is None:
            raise AdapterError("action_failed", "could not click the destination folder row")
        # A click can miss, retain the old selection, or open the folder
        # itself in single-click mode. Only press Enter on the exact folder.
        for attempt in range(2):
            view = _explorer_transfer_view(handle, selection=True)
            if not view or not os.path.isdir(target):
                raise AdapterError("stale_ref", "Explorer destination folder could not be confirmed after click")
            if normalize(view[0]) == target_path:
                break
            if normalize(view[0]) != normalize(source[0]):
                raise AdapterError("stale_ref", "Explorer changed folders after the destination click")
            if len(view[1]) == 1 and normalize(view[1][0]) == target_path:
                send("{ENTER}")
                break
            if attempt:
                raise AdapterError("action_failed", "Explorer did not confirm the destination selection; Enter was refused")
            time.sleep(0.25)
        # A parent title containing the destination name does not prove navigation.
        # Poll the bound folder instead of walking the entire UIA tree on each try.
        def at_destination() -> bool:
            view = _explorer_transfer_view(handle)
            return view is not None and normalize(view[0]) == target_path

        deadline = time.monotonic() + 4.0
        for attempt in range(41):
            if at_destination():
                break
            if attempt == 40 or time.monotonic() >= deadline:
                raise AdapterError("action_failed", "could not confirm the destination folder; paste was refused")
            time.sleep(0.1)
        # Recheck absence immediately before paste as well as before clipboard preparation.
        before_paste = _explorer_transfer_presence(evidence_paths)
        if (before_paste is None or not all(before_paste[normalize(path)] for path in source_paths)
                or any(before_paste[normalize(path)] for path in destination_paths) or not at_destination()):
            raise AdapterError("action_failed", "destination arrival baseline changed; paste was refused")
        send("^v")
        # Check immediately: small local transfers often finish before the first read.
        # Neither cached rows nor a pre-existing name proves a new arrival.
        verified: list[str] = []
        deadline = time.monotonic() + 6.0
        for attempt in range(13):
            if not at_destination():
                verified = []
                break
            evidence = _explorer_transfer_presence(evidence_paths)
            if evidence is None:
                verified = []
                break
            if not at_destination():
                verified = []
                break
            verified = [name for name, old, new in zip(names, source_paths, destination_paths)
                        if evidence[normalize(new)] and (not move or not evidence[normalize(old)])]
            if len(verified) == len(names) or attempt == 12 or time.monotonic() >= deadline:
                break
            time.sleep(0.5)
        unverified = [name for name in names if name not in verified]
        out = {
            "method": "select, " + ("cut" if move else "copy") + ", navigate, paste",
            "transferred": verified,
            "destination": destination,
            "verified": verified,
            "structure_mutating": True,
        }
        if unverified:
            out["unverified"] = unverified
        return out

    def crop_bounds(self, surface: str, node_id: str) -> list[float] | None:
        page = self._last_pages.get(surface) or self.snapshot(surface)
        element = next((e for e in page.elements if e.node_id == node_id), None)
        return list(element.abs_box) if element is not None else None

    # ---- window-bound visual reads and coordinate input --------------------------------

    @staticmethod
    def _uia_window_info(window: Any) -> dict[str, Any]:
        """Fresh binding facts for one window: handle, pid and `[x, y, w, h]` screen-pixel bounds."""
        import win32gui
        import win32process

        handle = _window_handle(window)
        if handle is None or not win32gui.IsWindow(handle) or not win32gui.IsWindowVisible(handle) or win32gui.IsIconic(handle):
            raise AdapterError("unavailable", "the target window is gone, hidden or minimised")
        pid = int(win32process.GetWindowThreadProcessId(handle)[1])
        left, top, right, bottom = win32gui.GetWindowRect(handle)
        return {"handle": handle, "pid": pid, "bounds": [float(left), float(top), float(right - left), float(bottom - top)]}

    @staticmethod
    def _require_same_uia_window(before: dict[str, Any], after: dict[str, Any]) -> None:
        same = (
            before["handle"] == after["handle"] and before["pid"] == after["pid"]
            and all(abs(a - b) <= 1.0 for a, b in zip(before["bounds"], after["bounds"]))
        )
        if not same:
            raise AdapterError("stale_ref", "the window changed while it was being captured")

    def screenshot_frame_unchanged(self, surface: str, frame: dict[str, Any]) -> bool:
        """Whether a prior image still maps to the same visible window geometry."""
        try:
            window = self._window_for(surface)
            current = self._uia_window_info(window)
            bounds = frame.get("window_bounds")
            return (
                isinstance(bounds, list) and len(bounds) == 4
                and int(frame.get("window_id") or 0) == int(current["handle"])
                and int(frame.get("pid") or 0) == int(current["pid"])
                and all(abs(float(left) - float(right)) <= 1.0 for left, right in zip(bounds, current["bounds"]))
            )
        except (AdapterError, TypeError, ValueError, OverflowError):
            return False

    def modal_dialog_for(self, surface: str) -> dict[str, Any] | None:
        """The dialog the surface's window is blocked on: its surface id, title and primary buttons."""
        try:
            window = self._window_for(surface)
        except Exception:
            return None
        modal = _foreground_owned_modal(window)
        if modal is None:
            return None
        handle, title = modal
        out: dict[str, Any] = {"surface": self._surface_id_for_handle(handle), "title": title[:100], "modal": True}
        try:
            buttons = []
            for button in self._wrap_window_handle(handle).descendants(control_type="Button"):
                label = _control_label(button)
                if label and label not in buttons:
                    buttons.append(label[:40])
                if len(buttons) >= 6:
                    break
            if buttons:
                out["buttons"] = buttons
        except Exception:
            pass
        return out

    def surface_image_digest(self, surface: str) -> str | None:
        """Fingerprint of a coarse grayscale grab of the window's screen rectangle (no helper process)."""
        try:
            from PIL import Image, ImageGrab

            info = self._uia_window_info(self._window_for(surface))
            left, top, width, height = [int(round(float(v))) for v in info["bounds"]][:4]
            if width < 2 or height < 2:
                return None
            grab = ImageGrab.grab(bbox=(left, top, left + width, top + height), all_screens=True)
            small = grab.convert("L").resize((96, 64), Image.BILINEAR)
            return hashlib.sha1(small.tobytes()).hexdigest()
        except Exception:
            return None

    def _crop_for_window(self, surface: str, window: Any, node_id: str) -> list[float]:
        """The exact screen-space rectangle of one live crop element, revalidated against the snapshot."""
        element = self._element_for_action(surface, node_id)
        located = locate_uia_control(window, node_id, cached_elements=getattr(self, "_last_uia_elements", {}).get(surface))
        if element is not None:
            validate_live_node(located.node, element)
        rect = located.node.get("rect") or []
        if len(rect) != 4 or float(rect[2]) <= 0 or float(rect[3]) <= 0:
            raise AdapterError("invalid_bounds", "the crop element did not produce a window frame")
        return [float(v) for v in rect]

    def screenshot(self, surface: str, node_id: str | None = None) -> tuple[bytes, dict[str, Any]]:
        window = self._window_for(surface)
        before = self._uia_window_info(window)
        crop = None
        if node_id is not None:
            crop = self._crop_for_window(surface, window, node_id)
        fd, raw_path = tempfile.mkstemp(suffix=".png", prefix="grounder-capture-")
        os.close(fd)
        try:
            try:
                proc = subprocess.run(
                    [sys.executable, "-m", "grounder_tool.server.uia_capture", str(before["handle"]), str(before["pid"]), raw_path],
                    capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=8,
                )
            except subprocess.TimeoutExpired as exc:
                raise AdapterError("timeout", "the UIA capture helper did not finish within 8s") from exc
            if proc.returncode != 0:
                raise AdapterError("unavailable", f"window capture failed: {proc.stderr.strip() or proc.returncode}")
            after = self._uia_window_info(window)
            self._require_same_uia_window(before, after)
            if node_id is not None and self._crop_for_window(surface, window, node_id) != crop:
                raise AdapterError("stale_ref", "the crop element moved while the window was being captured")
            return load_window_png(
                raw_path, before["bounds"], crop, units="screen_pixels",
                pid=before["pid"], window_id=before["handle"],
            )
        finally:
            try:
                os.unlink(raw_path)
            except OSError:
                pass

    def ocr(self, surface: str, node_id: str | None = None) -> dict[str, Any]:
        """Read visible text lines with the inbox WinRT OCR engine.

        Inaccessible surfaces — LibreOffice's grid, Paint's canvas, owner-drawn panels — are blind
        spots in the UIA tree where agents otherwise fall back to full screenshot roundtrips: one
        image token cost per look, permanently resident in context. OCR returns the same reading
        as text lines with click_at-ready centers for a fraction of the mass.
        """
        png, frame = self.screenshot(surface, node_id)
        raw = _run_winrt_ocr(png)
        raw_lines = raw.get("lines", []) if isinstance(raw, dict) and isinstance(raw.get("lines", []), list) else []
        if isinstance(raw_lines, dict):
            # ConvertTo-Json unwraps single-element arrays into bare objects.
            raw_lines = [raw_lines]
        if not raw_lines:
            # Two structurally different silent failures, one disclosure each:
            # 1. A uniform capture means the window does not render into the capture path at all
            #    (GPU-composited content) — no amount of retrying reads pixels that never arrive.
            # 2. A content-bearing capture with zero lines means the text is below the engine's
            #    legibility floor; a 2x upscale rescues borderline sizes often enough to be worth
            #    one retry, and the rescale constant rescales the boxes back below.
            uniform, scaled_png = _capture_is_uniform(png), None
            if uniform:
                raise AdapterError(
                    "unavailable",
                    "the window capture is uniform — this window does not render into static captures "
                    "(GPU-composited or protected content); screenshots of it are equally blank, so drive "
                    "it keyboard-first and verify through readable surfaces or the task's own end state",
                )
            scaled_png = _upscale_png(png, 2.0)
            if scaled_png is not None and scaled_png != png:
                retry = _run_winrt_ocr(scaled_png)
                retry_lines = retry.get("lines", []) if isinstance(retry, dict) and isinstance(retry.get("lines", []), list) else []
                if isinstance(retry_lines, dict):
                    retry_lines = [retry_lines]
                if retry_lines:
                    # Boxes come back in the upscaled image's pixel space; the frame conversion divides
                    # by the backing scale, so pre-scaling the boxes by the upscale factor keeps the
                    # arithmetic exact.
                    raw_lines = [
                        {**line, "box": [v / 2.0 for v in line["box"]]}
                        if isinstance(line.get("box"), list) else line
                        for line in retry_lines
                    ]
        lines = ocr_lines_in_frame_units(raw_lines, frame)
        frame = dict(frame, box_origin="window_top_left")
        return {
            "coordinate_frame": frame,
            "lines": lines[:200],
            "truncated": len(lines) > 200,
        }


    def _drag_at(self, window: Any, surface: str, action: dict[str, Any], control: Any) -> dict[str, Any]:
        """Validate a screenshot-frame drop point with the same freshness/occlusion rules as click_at."""
        frame, x, y = coordinate_target(action)
        info = self._surfaces.get(surface, {})
        page = self._last_pages.get(surface) or self.snapshot(surface)
        px, py = frame_screen_point(frame, x, y)
        int_x, int_y = math.floor(px), math.floor(py)
        bx, by, bw, bh = (float(v) for v in frame["window_bounds"])
        vw, vh = (float(v) for v in frame["viewport"])
        snapped_x = (int_x - bx) * (vw / bw)
        snapped_y = (int_y - by) * (vh / bh)
        enforce_coordinate_safety(
            page, frame, snapped_x, snapped_y, self.safety_policy,
            app=str(info.get("app", "")), window_title=str(info.get("title") or info.get("window_title") or ""),
            created_documents=self.created_documents,
        )
        fresh = self._uia_window_info(window)
        bounds = frame.get("window_bounds") or []
        same = (
            int(frame.get("pid") or -1) == fresh["pid"]
            and int(frame.get("window_id") or -1) == fresh["handle"]
            and len(bounds) == 4 and all(abs(float(a) - float(b)) <= 1.0 for a, b in zip(bounds, fresh["bounds"]))
        )
        if not same:
            raise AdapterError("stale_ref", "the window changed since the screenshot was captured")
        handle = fresh["handle"]
        if foreground_window_handle() != handle:
            raise AdapterError("unavailable", "the captured window is not the foreground window")
        if window_from_point_ancestor((int_x, int_y)) != handle:
            raise AdapterError("invalid_bounds", "the drop pixel is covered by another window")
        return _perform_uia_drag(control, target_point=(int_x, int_y))

    def _click_at(self, window: Any, surface: str, action: dict[str, Any]) -> dict[str, Any]:
        """One validated coordinate click: fresh binding must match the captured frame exactly."""
        frame, x, y = coordinate_target(action)
        info = self._surfaces.get(surface, {})
        page = self._last_pages.get(surface) or self.snapshot(surface)
        px, py = frame_screen_point(frame, x, y)
        int_x, int_y = math.floor(px), math.floor(py)
        # The click lands on the floored pixel: run the label-safety scan at that exact snapped point by
        # converting it back into frame coordinates, so a boundary rounding can never dodge a blocked label.
        bx, by, bw, bh = (float(v) for v in frame["window_bounds"])
        vw, vh = (float(v) for v in frame["viewport"])
        snapped_x = (int_x - bx) * (vw / bw)
        snapped_y = (int_y - by) * (vh / bh)
        enforce_coordinate_safety(
            page, frame, snapped_x, snapped_y, self.safety_policy,
            app=str(info.get("app", "")), window_title=str(info.get("title") or info.get("window_title") or ""),
            created_documents=self.created_documents,
        )
        fresh = self._uia_window_info(window)
        bounds = frame.get("window_bounds") or []
        same = (
            int(frame.get("pid") or -1) == fresh["pid"]
            and int(frame.get("window_id") or -1) == fresh["handle"]
            and len(bounds) == 4 and all(abs(float(a) - float(b)) <= 1.0 for a, b in zip(bounds, fresh["bounds"]))
        )
        if not same:
            raise AdapterError("stale_ref", "the window changed since the screenshot was captured")
        handle = fresh["handle"]
        if foreground_window_handle() != handle:
            raise AdapterError("unavailable", "the captured window is not the foreground window")
        if window_from_point_ancestor((int_x, int_y)) != handle:
            raise AdapterError("invalid_bounds", "the target pixel is covered by another window")
        button = str(action.get("button", "left") or "left").casefold()
        if button not in {"left", "right", "middle"}:
            raise AdapterError("invalid_argument", f"click_at button must be left, right or middle, not {button!r}")
        try:
            clicks = int(action.get("clicks", 1) or 1)
        except (TypeError, ValueError):
            clicks = 1
        clicks = max(1, min(clicks, 3))
        try:
            _mouse_click_at_point((int_x, int_y), button=button, clicks=clicks)
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError("action_failed", str(exc)) from exc
        flavor = ("double " if clicks >= 2 else "") + (button + " " if button != "left" else "")
        return {"method": f"SendInput {flavor}click".replace("  ", " ")}
