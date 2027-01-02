"""Platform detection and the few words of the prompts that depend on it.

The planner keeps one decision format on every platform. Only three things differ by desktop OS: what the surface
is called, which modifier the shortcuts use (CMD on macOS, CTRL on Windows) and which ref shape the server hands
out (``ax-…`` vs ``uia-…``). The desktop OS comes from the caller (``--platform windows``) or, for
``--platform desktop``, from what the server says about itself: its instructions and tool descriptions name the
platform, and its refs carry the adapter prefix. Nothing here imports tiny-grounder.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

DESKTOP_ALIASES = {"windows": "windows", "win": "windows", "macos": "macos", "mac": "macos"}
SURFACE_LABELS = {"web": "web browser", "macos": "macOS desktop", "windows": "Windows desktop"}
MODIFIER = {"macos": "CMD", "windows": "CTRL"}

_WINDOWS_HINTS = re.compile(r"\bWindows UIA\b|\buia-h?<|\buia-[A-Za-z0-9]|\bUI Automation\b|\bCTRL/ALT\b|Windows desktop", re.I)
_MAC_HINTS = re.compile(r"\bmacOS\b|\bax-<app>|\bAX refs\b", re.I)


def split_platform(platform: str) -> tuple[str, str]:
    """(planner platform, desktop os) for a CLI platform: ``windows`` -> (desktop, windows); ``desktop`` -> (desktop,
    "" = detect from the server); ``web`` -> (web, "")."""
    p = (platform or "web").strip().casefold()
    if p in DESKTOP_ALIASES:
        return "desktop", DESKTOP_ALIASES[p]
    return p, ""


def detect_desktop_os(instructions: str = "", tools: Iterable[Any] = (), refs: Iterable[str] = ()) -> str:
    """``windows`` or ``macos``. Refs decide when present; else the server's own words; macOS is the default,
    because it was the first desktop platform and its prompts are the measured baseline."""
    for ref in refs:
        if str(ref).startswith("uia-"):
            return "windows"
        if str(ref).startswith("ax-"):
            return "macos"
    texts = [instructions or ""]
    for tool in tools:
        texts.append(str(getattr(tool, "description", "") or ""))
    blob = "\n".join(texts)
    win = len(_WINDOWS_HINTS.findall(blob))
    mac = len(_MAC_HINTS.findall(blob))
    return "windows" if win > mac else "macos"


def surface_label(platform: str, desktop_os: str = "") -> str:
    if platform == "web":
        return SURFACE_LABELS["web"]
    return SURFACE_LABELS.get(desktop_os or "macos", SURFACE_LABELS["macos"])


def modifier(desktop_os: str) -> str:
    return MODIFIER.get(desktop_os or "macos", "CMD")


def localize_chords(text: str, desktop_os: str) -> str:
    """Prompt text written for macOS, with Windows modifiers when the desktop is Windows (CMD+S -> CTRL+S)."""
    if desktop_os != "windows":
        return text
    return re.sub(r"\bCMD\+", "CTRL+", text)


def normalize_chord(chord: str, desktop_os: str) -> str:
    """A chord a model wrote for the wrong OS, mapped to this one: on Windows CMD/COMMAND/⌘ become CTRL and
    OPTION/OPT become ALT; on macOS CTRL+<letter> shortcuts stay as written (CTRL is a real macOS modifier)."""
    text = (chord or "").strip()
    if desktop_os != "windows" or not text:
        return text
    parts = [p.strip() for p in re.split(r"\s*\+\s*", text)]
    mapped = []
    for part in parts:
        up = part.upper()
        if up in ("CMD", "COMMAND", "⌘"):
            mapped.append("CTRL")
        elif up in ("OPTION", "OPT", "⌥"):
            mapped.append("ALT")
        else:
            mapped.append(part)
    return "+".join(mapped)
