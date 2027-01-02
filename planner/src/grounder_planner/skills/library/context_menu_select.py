"""context_menu_select: open an item's context menu and choose a command (or set a property in a submenu)."""
from __future__ import annotations

from typing import Any

from ...procedures.macros import elem_label, m_context_menu
from ...procedures.postconditions import v_context_menu
from ..base import DESKTOP, Attempt, Skill, SkillContext, arg


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    el = await ctx.resolve(a["item"], "item")
    ctx.memo["file"] = elem_label(el)
    await m_context_menu(ctx, {"ref": el["ref"], "item": a["command"], **({"option": a["value"]} if a.get("value") else {})})


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    return await v_context_menu(ctx, {"option": a.get("value")})


SKILL = Skill(
    "context_menu_select", "Right-click a listed item and choose a command (Duplicate, Rename, Get Info, a tag), or "
    "set a property through a submenu (command=Priority, value=High).",
    {"item": arg("the item's name"), "command": arg("the menu command's label"),
     "value": arg("for a submenu property, the option to choose")},
    ("item", "command"), (Attempt("context_menu", run),), check, platforms=DESKTOP)
