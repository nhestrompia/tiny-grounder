"""Per-app procedure cards: short, generic how-to notes retrieved into the plain arm's system prompt.

Cards live in ``cards/<platform>/<app>.md`` (platform: mac, windows, web), 15 lines at most. A card is picked by the
app names its goal mentions (first mention first, at most ``MAX_CARDS``), or later by the macOS surface the receipts
report (``ax-<app>``). Web goals get the generic web card.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

CARD_DIR = Path(__file__).resolve().parent / "cards"
MAX_LINES = 15
MAX_CARDS = 3

# app slug -> names that select it in a goal (case-sensitive, whole words); longer names are tried first.
ALIASES: dict[str, dict[str, tuple[str, ...]]] = {
    "mac": {
        "finder": ("Finder",),
        "textedit": ("TextEdit",),
        "preview": ("Preview",),
        "notes": ("Notes",),
        "stickies": ("Stickies", "sticky note", "Sticky"),
        "reminders": ("Reminders", "reminder"),
        "calendar": ("Calendar",),
        "font-book": ("Font Book",),
        "shortcuts": ("Shortcuts",),
        "system-settings": ("System Settings",),
        "calculator": ("Calculator",),
        "clock": ("Clock",),
        "vlc": ("VLC",),
        "libreoffice": ("LibreOffice",),
        "vscode": ("Visual Studio Code", "VS Code", "Electron editor", "code editor"),
    },
    "windows": {
        "explorer": ("File Explorer", "Explorer"),
        "notepad-plus-plus": ("Notepad++",),
        "notepad": ("Notepad",),
        "7-zip": ("7-Zip", "7zip"),
        "vlc": ("VLC",),
        "libreoffice": ("LibreOffice",),
        "calculator": ("Calculator",),
        "paint": ("Paint", "MS Paint"),
    },
    "web": {},
}
# macOS AX surface ids (ax-<slug>) that differ from the card slug
SURFACE_SLUGS = {"ax-systempreferences": "system-settings", "ax-system-preferences": "system-settings",
                 "ax-vlc-media-player": "vlc", "ax-soffice": "libreoffice", "ax-code": "vscode"}


@dataclass(frozen=True)
class Card:
    platform: str
    app: str
    text: str

    @property
    def title(self) -> str:
        return self.text.splitlines()[0].lstrip("# ").strip() if self.text else self.app


def card_platform(platform: str, desktop_os: str = "") -> str:
    if platform == "web":
        return "web"
    return "windows" if desktop_os == "windows" else "mac"


@lru_cache(maxsize=None)
def load(platform: str, app: str) -> Card | None:
    path = CARD_DIR / platform / f"{app}.md"
    if not path.exists():
        return None
    return Card(platform, app, path.read_text(encoding="utf-8").strip())


def all_cards() -> list[Card]:
    out = []
    for path in sorted(CARD_DIR.glob("*/*.md")):
        card = load(path.parent.name, path.stem)
        if card:
            out.append(card)
    return out


def _alias_re(name: str) -> re.Pattern[str]:
    # whole word, but "Notepad" must not match inside "Notepad++"
    return re.compile(r"(?<![\w+])" + re.escape(name) + (r"(?![\w])" if name.endswith("+") else r"(?![\w+])"))


def apps_in(goal: str, platform: str) -> list[str]:
    """App slugs the goal names, in order of first mention."""
    hits: dict[str, int] = {}
    for app, names in ALIASES.get(platform, {}).items():
        for name in sorted(names, key=len, reverse=True):
            m = _alias_re(name).search(goal or "")
            if m:
                hits[app] = min(hits.get(app, m.start()), m.start())
    return sorted(hits, key=hits.get)


def cards_for_goal(goal: str, platform: str, desktop_os: str = "") -> list[Card]:
    plat = card_platform(platform, desktop_os)
    if plat == "web":
        card = load("web", "generic")
        return [card] if card else []
    cards = [load(plat, app) for app in apps_in(goal, plat)]
    return [c for c in cards if c][:MAX_CARDS]


def card_for_surface(surface: str, platform: str, desktop_os: str = "") -> Card | None:
    """The card for a macOS AX surface id (``ax-textedit``); None elsewhere."""
    plat = card_platform(platform, desktop_os)
    if plat != "mac" or not surface.startswith("ax-"):
        return None
    slug = SURFACE_SLUGS.get(surface, surface[3:])
    return load("mac", slug)


def render(cards: list[Card]) -> str:
    return "\n\n".join(c.text for c in cards)
