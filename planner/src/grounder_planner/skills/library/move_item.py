"""move_item: move a listed file to another open window or folder, or to the Trash / Recycle Bin."""
from __future__ import annotations

import asyncio
import re
from typing import Any

from ...procedures.macros import elem_label
from ..base import DESKTOP, MAC, Attempt, Skill, SkillContext, arg, mod_key
from ..common import listed, receipt_surface, relative_folders, switch_to, transfer_verified

TRASH = re.compile(r"^(?:the\s+)?(?:trash|bin|recycle bin|wastebasket)$", re.I)


async def to_trash(ctx: SkillContext, a: dict[str, Any]) -> None:
    if not TRASH.match(a["destination"].strip()):
        ctx.fail("skipped", "not the trash")
    el = await ctx.resolve(a["item"], "item")
    ctx.memo.update(file=elem_label(el), trash=True)
    await ctx.act({"op": "click", "ref": el["ref"]}, {"op": "key", "chord": "CMD+DELETE" if ctx.platform == MAC else "DELETE"})


async def to_window(ctx: SkillContext, a: dict[str, Any]) -> None:
    if TRASH.match(a["destination"].strip()) or not any(a["destination"].casefold() in t.casefold() for t in ctx.window_targets):
        ctx.fail("skipped", "the destination is not an open window")
    el = await ctx.resolve(a["item"], "item")
    ctx.memo.update(file=elem_label(el), source=receipt_surface(ctx))
    # Finder cannot cut files: copy, then CMD+OPTION+V moves; Windows cuts with CTRL+X
    await ctx.act({"op": "click", "ref": el["ref"]}, {"op": "key", "chord": mod_key(ctx, "C" if ctx.platform == MAC else "X")})
    await switch_to(ctx, "Finder" if ctx.platform == MAC else "File Explorer", a["destination"])
    ctx.memo["target"] = receipt_surface(ctx)
    await ctx.act({"op": "key", "chord": "CMD+OPTION+V" if ctx.platform == MAC else "CTRL+V"})


async def to_folder(ctx: SkillContext, a: dict[str, Any]) -> None:
    """The server's one-level move_files (it moves into a subfolder of the current folder and opens it), chained."""
    if TRASH.match(a["destination"].strip()):
        ctx.fail("skipped", "the trash")
    from .copy_files import file_name

    name = await file_name(ctx, a["item"])
    ctx.memo.update(file=name, source=receipt_surface(ctx))
    folders = relative_folders(ctx, a["destination"])
    if not folders:
        ctx.fail("same_folder", "the destination is the folder already open", final=True)
    for i, folder in enumerate(folders):
        await ctx.act({"op": "move_files", "names": [name], "destination": folder})
        if ctx.on_windows and not transfer_verified(ctx.last, name):
            ctx.fail("move_failed", f"{name!r} did not move into {folder!r}"
                     + (f" (it is in {'/'.join(folders[:i])!r} now)" if i else ""), final=True)
    ctx.memo["target"] = receipt_surface(ctx)


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    name = ctx.memo.get("file", "")
    if not name:
        return False, "the file's name was not known"
    if ctx.memo.get("trash"):
        if await listed(ctx, name):
            await asyncio.sleep(ctx.settle_wait)
            if await listed(ctx, name):
                return False, f"{name!r} is still listed here"
        return True, f"{name!r} is no longer listed here"
    if transfer_verified(ctx.last, name) and not ctx.memo.get("source") == ctx.memo.get("target"):
        return True, f"the transfer's own listing check shows {name!r} in {a['destination']}"
    if not await listed(ctx, name, ctx.memo.get("target", "")):
        return False, f"find({name!r}) shows nothing in {a['destination']}"
    src = ctx.memo.get("source", "")
    if src and src != ctx.memo.get("target") and await listed(ctx, name, src):
        await asyncio.sleep(ctx.settle_wait)
        if await listed(ctx, name, src):
            return False, f"{name!r} is in {a['destination']} but still in the source (copied, not moved)"
    return True, f"{name!r} is in {a['destination']} and gone from the source"


SKILL = Skill(
    "move_item", "Move a listed file into another open window, a folder path, or the Trash / Recycle Bin.",
    {"item": arg("the file's name"), "destination": arg("window title, folder names like a/b, or Trash")},
    ("item", "destination"), (Attempt("trash", to_trash), Attempt("window", to_window), Attempt("folder", to_folder)),
    check, platforms=DESKTOP)
