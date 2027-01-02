"""rename: give a listed item a new exact name; inline edit, then the context menu, then the rename key."""
from __future__ import annotations

from typing import Any

from ...procedures.macros import elem_label, pick, elements_of
from ..base import ALL, MAC, Attempt, Skill, SkillContext, arg
from ..common import listed


async def target(ctx: SkillContext, a: dict[str, Any]) -> dict[str, Any]:
    # resolved afresh for every attempt (an earlier attempt bumped the revision); by its exact name once known
    el = await ctx.resolve(ctx.memo.get("old") or a["item"], "item")
    ctx.memo.setdefault("old", elem_label(el))
    return el


async def inline(ctx: SkillContext, a: dict[str, Any]) -> None:
    el = await target(ctx, a)
    if ctx.platform == MAC or ctx.web:
        await ctx.act({"op": "type", "ref": el["ref"], "text": a["new_name"], "replace": True, "submit": True})
    else:
        await ctx.act({"op": "rename", "ref": el["ref"], "name": a["new_name"]})


async def via_context_menu(ctx: SkillContext, a: dict[str, Any]) -> None:
    el = await target(ctx, a)
    if ctx.on_windows:
        await ctx.act({"op": "context_menu", "ref": el["ref"], "path": ["Rename"]})
    else:
        menu = await ctx.act({"op": "context_menu", "ref": el["ref"]})
        item = pick(elements_of(menu), "Rename") or pick(await ctx.elements(refresh=True), "Rename")
        if item is None:
            ctx.fail("not_found", "the context menu has no Rename item")
        await ctx.act({"op": "click", "ref": item["ref"]})
    await ctx.act({"op": "type", "text": a["new_name"], "replace": True, "submit": True})


async def via_key(ctx: SkillContext, a: dict[str, Any]) -> None:
    el = await target(ctx, a)
    key = "RETURN" if ctx.platform == MAC else "F2"
    await ctx.act({"op": "click", "ref": el["ref"]}, {"op": "key", "chord": key},
                  {"op": "type", "text": a["new_name"], "replace": True}, {"op": "key", "chord": "ENTER" if ctx.on_windows else "RETURN"})


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    new, old = a["new_name"], ctx.memo.get("old", "")
    if not await listed(ctx, new):
        return False, f"no item is listed with exactly the name {new!r}"
    if old and old.casefold() != new.casefold() and await listed(ctx, old):
        return False, f"{new!r} is listed but {old!r} is still there"
    return True, f"find({new!r}) matches" + (f" and {old!r} is gone" if old else "")


def already_named(ctx: SkillContext, a: dict[str, Any]) -> str:
    if a.get("item", "").strip().casefold() == a.get("new_name", "").strip().casefold():
        return "the item already has that name"
    return ""


SKILL = Skill(
    "rename", "Rename a listed item (file, folder, note, collection) to an exact new name. Fails with ambiguous when "
    "several items match, or not_found when none does.",
    {"item": arg("the item's current name (or the words that pick it out)"), "new_name": arg("the exact new name")},
    ("item", "new_name"), (Attempt("inline", inline), Attempt("context_menu", via_context_menu),
                           Attempt("rename_key", via_key)), check, platforms=ALL, preconditions=(already_named,),
    retry_unverified=True)
