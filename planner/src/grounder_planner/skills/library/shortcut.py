"""shortcut: press a key chord (optionally several times)."""
from __future__ import annotations

import re
from typing import Any

from ...procedures.postconditions import changed
from ..base import ALL, Attempt, Skill, SkillContext, arg
from ..common import asked, window_title

MODS = {"cmd": "CMD", "command": "CMD", "ctrl": "CTRL", "control": "CTRL", "alt": "ALT", "option": "OPTION",
        "opt": "OPTION", "shift": "SHIFT", "mod": "MOD"}


def chord(ctx: SkillContext, text: str) -> str:
    parts = [p for p in re.split(r"\s*\+\s*", text.strip()) if p]
    out = [MODS.get(p.casefold(), p.upper() if len(p) > 1 else p.upper()) for p in parts]
    return "+".join(ctx.mod if p == "MOD" else p for p in out)


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    ctx.memo["title"] = window_title(ctx.last)
    step: dict[str, Any] = {"op": "key", "chord": chord(ctx, a["keys"])}
    if (a.get("times") or 1) > 1:
        step["amount"] = min(int(a["times"]), 100)
    await ctx.act(step)


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    if asked(ctx.last):
        return None, asked(ctx.last)
    evidence = changed(ctx.last)
    if evidence:
        return True, evidence
    title = window_title(ctx.last)
    if title and title != ctx.memo.get("title"):
        return True, f"window title is now {title!r}"
    return None, "sent; the key press shows no visible change (check its effect with a read)"


SKILL = Skill("shortcut", "Press a key chord such as MOD+S, F2, RETURN or SPACE (MOD is CMD on the Mac, CTRL on Windows).",
              {"keys": arg("the chord, e.g. MOD+1 or SPACE"), "times": arg("how many times (default 1)", "integer")},
              ("keys",), (Attempt("key", run),), check, platforms=ALL)
