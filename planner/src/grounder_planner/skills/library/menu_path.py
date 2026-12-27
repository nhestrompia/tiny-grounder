"""menu_path: choose a menu-bar command by its path; a trailing ellipsis is matched for you."""
from __future__ import annotations

from typing import Any

from ...procedures.macros import _menu
from ...procedures.postconditions import changed
from ..base import DESKTOP, Attempt, Skill, SkillContext, arg
from ..common import data_of, window_title


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    ctx.memo["title"] = window_title(ctx.last)
    await _menu(ctx, [p.strip() for p in a["path"] if p.strip()])


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    evidence = changed(ctx.last)
    title = window_title(ctx.last)
    if evidence:
        return True, evidence
    if title and title != ctx.memo.get("title"):
        return True, f"window title is now {title!r}"
    if any("opened" in str(c) or "window" in str(c) for c in data_of(ctx.last).get("changed") or []):
        return True, "a window opened"
    return False, "the menu command reported no visible change; check the result with read_value or find_and_select"


SKILL = Skill("menu_path", "Choose a menu-bar command by its path, e.g. [\"Format\", \"Make Plain Text\"].",
              {"path": arg("menu titles from the menu bar down to the command", "array")}, ("path",),
              (Attempt("menu", run),), check, platforms=DESKTOP)
