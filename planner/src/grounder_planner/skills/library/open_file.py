"""open_file: open a file through the front app's Open panel by its complete path."""
from __future__ import annotations

import asyncio
from typing import Any

from ...procedures.macros import MacroStop, _open_panel, m_open_file, pick
from ..base import DESKTOP, MAC, Attempt, Skill, SkillContext, arg
from ..common import named_file_check


async def mac_panel(ctx: SkillContext, a: dict[str, Any]) -> None:
    """CMD+O, wait for the panel's Open button (nothing is typed before it shows), Go to the path, Open."""
    await _open_panel(ctx, None, "CMD+O")
    for i in range(4):
        if i:
            await asyncio.sleep(max(ctx.settle_wait, 0.5) if ctx.settle_wait else 0)
        try:
            els = await ctx.elements(refresh=True)
        except MacroStop:
            continue
        if pick(els, "Open", ("button",)) or pick(els, "Cancel", ("button",)):
            break
    else:
        ctx.fail("no_panel", "the Open panel did not appear", final=True)
    await ctx.act({"op": "key", "chord": "CMD+SHIFT+G"}, {"op": "type", "text": a["path"].strip(), "replace": True, "submit": True})
    els = await ctx.elements(refresh=True)
    commit = pick(els, "Open", ("button",))
    await ctx.act({"op": "click", "ref": commit["ref"]} if commit else {"op": "key", "chord": "RETURN"})


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    if ctx.platform == MAC:
        await mac_panel(ctx, a)
    else:
        await m_open_file(ctx, {"path": a["path"]})


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    return await named_file_check(ctx, a["path"])


SKILL = Skill("open_file", "Open a file in the front app through its Open panel, by its complete path (~ allowed).",
              {"path": arg("the file's complete path")}, ("path",), (Attempt("open_panel", run),), check, platforms=DESKTOP)
