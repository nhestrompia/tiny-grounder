"""click: press a button, link, tab or menu item that the screen shows, by its label."""
from __future__ import annotations

from typing import Any

from ...procedures.postconditions import changed
from ..base import ALL, Attempt, Skill, SkillContext, arg
from ..common import asked, data_of, window_title
from ..guards import goal_ambiguous


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    el = await ctx.resolve(a["target"], "control")
    goal_ambiguous(ctx, el)
    ctx.memo["before"] = (ctx.state.url if ctx.state is not None else "", window_title(ctx.last))
    await ctx.act({"op": "click", "ref": el["ref"]})


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    if asked(ctx.last):
        return None, asked(ctx.last)
    data = data_of(ctx.last)
    url, title = str(data.get("url") or ""), window_title(ctx.last)
    before_url, before_title = ctx.memo.get("before", ("", ""))
    if url and url != before_url:
        return True, f"navigated to {url}"
    if title and title != before_title:
        return True, f"window title is now {title!r}"
    evidence = changed(ctx.last)
    if evidence or any("changed" in str(c) and "same revision" not in str(c) for c in data.get("changed") or []):
        return True, evidence or "the receipt reports a change"
    return False, "the click reported no change"


SKILL = Skill("click", "Press a button, link, tab or menu item shown on screen, by its visible label.",
              {"target": arg("the label of the button, link or tab")}, ("target",), (Attempt("click", run),), check,
              platforms=ALL)
