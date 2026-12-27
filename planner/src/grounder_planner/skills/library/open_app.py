"""open_app: bring an app, or one of its open windows, to the front."""
from __future__ import annotations

import re
from typing import Any

from ...procedures.macros import norm_label
from ..base import DESKTOP, Attempt, Skill, SkillContext, arg
from ..common import select_tab, switch_to, window_title


TARGET = re.compile(r"^([A-Za-z][\w .+-]*?)\s*::?\s*(?![\\/])(.+)$")


def split_target(app: str, window: str) -> tuple[str, str]:
    """``Finder:bench scratch`` / ``Finder::bench scratch`` in either field is app Finder, window bench scratch
    (a drive path like C:\\x is no target)."""
    app, window = app.strip(), (window or "").strip()
    m = TARGET.match(app)
    if m and not window:
        return m.group(1).strip(), m.group(2).strip()
    m = TARGET.match(window)
    if m and norm_label(m.group(1)) == norm_label(app):
        return app, m.group(2).strip()
    return app, window


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    a["app"], a["window"] = split_target(a["app"], a.get("window") or "")
    want = a.get("window") or ""
    receipt = await switch_to(ctx, a["app"], want)
    ctx.memo["title"] = window_title(receipt)
    if want and norm_label(want) not in norm_label(ctx.memo["title"]) and await select_tab(ctx, want):
        ctx.memo["title"] = window_title(ctx.last)  # a tab of the front window, not a window of its own


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    title = ctx.memo.get("title") or window_title(ctx.last)
    surface = ctx.last.surface if ctx.last is not None else ""
    want = a.get("window") or ""
    if want and norm_label(want) not in norm_label(title):
        return False, f"the front window is {title!r}, not {want!r}"
    if not surface:
        return False, "no window came to the front"
    return True, f"front window {title!r} ({surface})"


SKILL = Skill(
    "open_app", "Bring an app (or one of its open windows, by title) to the front; use it to switch windows or tabs.",
    {"app": arg("app name, e.g. Finder or Notepad"), "window": arg("title (or part of it) of the window or tab to raise")},
    ("app",), (Attempt("open", run),), check, platforms=DESKTOP)
