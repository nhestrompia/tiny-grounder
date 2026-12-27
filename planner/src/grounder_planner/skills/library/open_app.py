"""open_app: bring an app, or one of its open windows, to the front."""
from __future__ import annotations

from typing import Any

from ...procedures.macros import norm_label
from ..base import DESKTOP, Attempt, Skill, SkillContext, arg
from ..common import switch_to, window_title


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    receipt = await switch_to(ctx, a["app"], a.get("window") or "")
    ctx.memo["title"] = window_title(receipt)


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
