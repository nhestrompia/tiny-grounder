"""File-operation safety (voice-v6): a copy, move, zip, duplicate, rename or delete never acts on a drive, a system
folder or the whole home folder, and asks first when the item is very large.

The v5 incident it answers: File Explorer marks the navigation pane's current folder as selected too, and a copy
acted on "Local Disk (C:)" and copied the drive into itself. ``protected_target`` decides by an element's label or a
spoken name; ``file_keys`` says whether an act batch carries a key that copies, cuts, pastes or deletes files;
``size_script`` builds the bounded shell check for the item's size.
"""
from __future__ import annotations

import re
import shlex
from typing import Any

MAX_ITEMS = 1000  # more files than this in one item: ask first
MAX_BYTES = 2 * 1024 ** 3  # 2 GB

# a drive or volume: "Local Disk (C:)", "C:", "C:\", "New Volume (D:)", "Macintosh HD", "This PC", "the C drive"
DRIVE = re.compile(r"(?i)^(?:local disk(?:\s*\([a-z]:\))?|[a-z]:\\?|.*\([a-z]:\)|(?:the\s+)?[a-z]\s+drive|"
                   r"(?:the\s+)?(?:hard|system|boot|main)\s+(?:drive|disk)|macintosh hd(?:\s*-\s*data)?|this pc|"
                   r"my computer|/|/volumes(?:/[^/]+)?/?)$")
# system folders, by name or path, on either OS
SYSTEM = re.compile(r"(?i)^(?:(?:[a-z]:\\)?(?:windows|program files(?: \(x86\))?|programdata|system32|syswow64|"
                    r"winsxs|recovery|\$recycle\.bin|boot)|"
                    r"/?(?:system|library|applications)(?:/.*)?|/(?:private|usr|bin|sbin|etc|var|cores|opt)(?:/.*)?|"
                    r"(?:the\s+)?(?:system|windows|program files|applications|library)\s+folder)$")
# the home folder itself (its name varies: also "Users", "Home", "my home folder", "~")
HOME = re.compile(r"(?i)^(?:~|~/|home|my home(?:\s+folder)?|(?:the\s+)?home\s+folder|(?:the\s+)?user(?:s)?(?:\s+folder)?|"
                  r"[a-z]:\\users(?:\\[^\\]+)?\\?|/users(?:/[^/]+)?/?)$")

FILE_CHORDS = re.compile(r"(?i)^(?:ctrl|cmd)\+(?:option\+)?(?:c|x|v|d|delete|backspace)$|^(?:delete|shift\+delete)$")
FILE_OPS = {"copy_files", "move_files", "delete", "trash", "compress"}


def _norm(label: str) -> str:
    text = re.sub(r"\s+", " ", str(label or "")).strip().strip("'\"")
    return re.sub(r"(?i)^(?:the|my)\s+(?=\S+\s+(?:folder|drive|disk)$)", "", text)


def protected_target(label: str, home_name: str = "") -> str:
    """Why acting on this item would be unsafe ("" when it isn't): a drive, a system folder, the home folder."""
    text = _norm(label)
    if not text:
        return ""
    if DRIVE.match(text):
        return f"{text!r} is a whole drive"
    if SYSTEM.match(text):
        return f"{text!r} is a system folder"
    if HOME.match(text) or (home_name and text.casefold() == home_name.casefold()):
        return f"{text!r} is the whole home folder"
    return ""


def file_keys(actions: list[dict[str, Any]]) -> bool:
    """An act batch that copies, cuts, pastes, duplicates or deletes files (by key or by op)."""
    for a in actions:
        op = str(a.get("op") or "")
        if op in FILE_OPS:
            return True
        if op == "key" and FILE_CHORDS.match(str(a.get("chord") or "").replace(" ", "")):
            return True
    return False


def acted_refs(actions: list[dict[str, Any]]) -> list[str]:
    """The refs an act batch selects, clicks or names before a file key: what that key acts on."""
    return [str(a["ref"]) for a in actions if a.get("ref") and str(a.get("op") or "") in ("select", "click", "key", "focus")
            or (a.get("ref") and str(a.get("op") or "") in FILE_OPS)]


def size_script(path: str, os_key: str) -> str:
    """Count the item's files (stopping just past MAX_ITEMS) and their bytes; print COUNT= and BYTES=. Bounded: it never
    walks more than MAX_ITEMS + 1 entries."""
    if os_key == "windows":
        p = path.replace("'", "''")
        return (f"$p = '{p}'; if ($p.StartsWith('~')) {{ $p = $env:USERPROFILE + $p.Substring(1) }}; "
                f"if (-not (Test-Path -LiteralPath $p)) {{ $c = Get-Item -Path ($p + '.*') -Force -ErrorAction SilentlyContinue | "
                f"Select-Object -First 1; if ($c) {{ $p = $c.FullName }} }}; "
                f"if (-not (Test-Path -LiteralPath $p)) {{ 'COUNT=-1'; 'BYTES=0'; exit 0 }}; "
                f"$i = Get-Item -LiteralPath $p -Force; if (-not $i.PSIsContainer) {{ 'COUNT=1'; \"BYTES=$($i.Length)\"; exit 0 }}; "
                f"$f = @(Get-ChildItem -LiteralPath $p -Recurse -Force -File -ErrorAction SilentlyContinue | Select-Object -First {MAX_ITEMS + 1}); "
                f"\"COUNT=$($f.Count)\"; \"BYTES=$(($f | Measure-Object -Property Length -Sum).Sum + 0)\"")
    q = shlex.quote(path)
    return (f"p={q}; p=\"${{p/#\\~/$HOME}}\"; [ -e \"$p\" ] || for c in \"$p\".*; do [ -e \"$c\" ] && {{ p=\"$c\"; break; }}; done; "
            f"[ -e \"$p\" ] || {{ echo COUNT=-1; echo BYTES=0; exit 0; }}; "
            f"n=$(find \"$p\" -type f 2>/dev/null | head -n {MAX_ITEMS + 1} | wc -l | tr -d ' '); echo COUNT=$n; "
            f"if [ \"$n\" -le {MAX_ITEMS} ]; then echo BYTES=$(( $(du -sk \"$p\" 2>/dev/null | cut -f1) * 1024 )); "
            f"else echo BYTES=0; fi")


def too_large(got: dict[str, Any] | None) -> str:
    """Why a size readback is too large to act on without asking ("" when it is fine or unknown)."""
    if not got:
        return ""
    try:
        n, size = int(got.get("COUNT", 0)), int(float(got.get("BYTES", 0)))
    except (TypeError, ValueError):
        return ""
    if n > MAX_ITEMS:
        return f"it holds more than {MAX_ITEMS} files"
    if size > MAX_BYTES:
        return f"it is {size / 1024 ** 3:.1f} GB"
    return ""


__all__ = ["MAX_BYTES", "MAX_ITEMS", "acted_refs", "file_keys", "protected_target", "size_script", "too_large"]
