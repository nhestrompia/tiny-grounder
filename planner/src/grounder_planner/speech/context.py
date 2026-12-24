"""Names the user is likely to say next: visible file names in a folder and running app names.

The planner calls ``ContextProvider.collect()`` before each utterance and passes the result as
``context`` to ``SpeechInput.ptt_start`` (recognizer biasing) and as candidates to
``resolve.resolve_entities`` (post-recognition repair). Tests use ``ContextProvider.fixed([...])``.

Nothing here drives the GUI or asks for permissions: folder names come from ``os.scandir`` and
running apps from ``lsappinfo`` (macOS) or ``tasklist`` (Windows), neither of which prompts.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

Runner = Callable[[list[str]], str]

# Apple's guidance for contextual strings is "a short list"; past about 100 they stop helping.
MAX_STRINGS = 100


def _run(argv: list[str]) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=2.0, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def folder_names(folder: Path, *, limit: int = 60) -> list[str]:
    """Visible entries of ``folder`` (no dotfiles), most recently modified first."""
    try:
        entries = [e for e in os.scandir(folder) if not e.name.startswith(".")]
    except OSError:
        return []

    def mtime(e: os.DirEntry) -> float:
        try:
            return e.stat(follow_symlinks=False).st_mtime
        except OSError:
            return 0.0

    entries.sort(key=mtime, reverse=True)
    return [e.name for e in entries[:limit]]


def parse_lsappinfo(text: str) -> list[str]:
    """App names from ``lsappinfo list`` output, foreground apps only (no agents or daemons)."""
    names: list[str] = []
    cur_name = ""
    for line in text.splitlines():
        head = re.match(r'\s*\d+\) "(.*)" ASN:', line)  #  4) "Google Chrome" ASN:0x0-0xe00e: (in front)
        if head:
            cur_name = head.group(1)
            continue
        kind = re.search(r'\btype="([^"]*)"', line)  # pid = 642 type="Foreground" flavor=3 ...
        if kind and cur_name:
            if kind.group(1) == "Foreground":
                names.append(cur_name)
            cur_name = ""
    return names


def parse_tasklist(text: str) -> list[str]:
    """Image names from ``tasklist /fo csv /nh`` output, without ``.exe``."""
    names = []
    for line in text.splitlines():
        if line.startswith('"'):
            image = line.split('","', 1)[0].strip('"')
            names.append(image[:-4] if image.lower().endswith(".exe") else image)
    return names


def running_app_names(runner: Runner = _run) -> list[str]:
    if sys.platform == "darwin":
        return parse_lsappinfo(runner(["lsappinfo", "list"]))
    if sys.platform == "win32":
        return parse_tasklist(runner(["tasklist", "/fo", "csv", "/nh"]))
    return []


def dedupe(names: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    for n in names:
        n = "".join(ch for ch in n if unicodedata.category(ch) != "Cf")  # e.g. the U+200E in "\u200eWhatsApp"
        n = " ".join(n.split())
        if n and n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out


@dataclass
class ContextProvider:
    """Collects the names for one utterance. ``folders`` are scanned each time; ``extra`` is appended."""

    folders: list[Path] = field(default_factory=list)
    apps: bool = True
    extra: list[str] = field(default_factory=list)
    runner: Runner = _run
    max_strings: int = MAX_STRINGS
    _fixed: list[str] | None = None

    @classmethod
    def fixed(cls, names: Iterable[str]) -> "ContextProvider":
        """A provider that always returns ``names`` (tests and benchmarks)."""
        return cls(apps=False, _fixed=dedupe(names))

    def collect(self) -> list[str]:
        if self._fixed is not None:
            return list(self._fixed[: self.max_strings])
        names: list[str] = []
        if self.apps:
            names += running_app_names(self.runner)
        for folder in self.folders:
            names += folder_names(Path(folder))
        names += self.extra
        return dedupe(names)[: self.max_strings]
