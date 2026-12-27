"""save: save the front document with the save shortcut, then the File menu."""
from __future__ import annotations

from typing import Any

from ...procedures.macros import _menu
from ...procedures.postconditions import v_save
from ..base import DESKTOP, Attempt, Skill, SkillContext, mod_key


async def by_key(ctx: SkillContext, a: dict[str, Any]) -> None:
    await ctx.act({"op": "key", "chord": mod_key(ctx, "S")})


async def by_menu(ctx: SkillContext, a: dict[str, Any]) -> None:
    await _menu(ctx, ["File", "Save"])


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    return await v_save(ctx, {})


SKILL = Skill("save", "Save the front document (when it was never saved, use save_as with a path instead).", {}, (),
              (Attempt("shortcut", by_key), Attempt("menu", by_menu)), check, platforms=DESKTOP, retry_unverified=True)
