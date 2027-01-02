"""copy_files: copy a listed file into another open window or into a (nested) folder; the original stays."""
from __future__ import annotations

from typing import Any

from ...procedures.macros import elem_label
from ..base import DESKTOP, MAC, WINDOWS, Attempt, Skill, SkillContext, SkillStop, arg, mod_key
from ..common import listed, receipt_surface, relative_folders, switch_to, transfer_verified


def destination_window(ctx: SkillContext, dest: str) -> bool:
    """The destination names an open window (a Finder window title), not a folder path."""
    return any(dest.strip().casefold() in t.casefold() for t in ctx.window_targets)


async def via_windows(ctx: SkillContext, a: dict[str, Any]) -> None:
    """Copy, raise the destination window, paste (the clipboard copy works across file-manager windows)."""
    if not destination_window(ctx, a["destination"]):
        ctx.fail("skipped", "the destination is not an open window")
    el = await ctx.resolve(a["item"], "item")
    ctx.memo.update(file=elem_label(el), source=receipt_surface(ctx))
    await ctx.act({"op": "click", "ref": el["ref"]}, {"op": "key", "chord": mod_key(ctx, "C")})
    app = "Finder" if ctx.platform == MAC else "File Explorer"
    await switch_to(ctx, app, a["destination"])
    ctx.memo["target"] = receipt_surface(ctx)
    await ctx.act({"op": "key", "chord": mod_key(ctx, "V")})


async def via_copy_op(ctx: SkillContext, a: dict[str, Any]) -> None:
    """The server's verified one-level copy_files, chained: it copies into a subfolder of the current folder and opens
    it; each deeper level is a move_files of the copy, so no stray copy stays behind in the folders on the way."""
    if destination_window(ctx, a["destination"]):
        ctx.fail("skipped", "the destination is a window")
    folders = relative_folders(ctx, a["destination"])
    if not folders:
        ctx.fail("same_folder", "the destination is the folder already open", final=True)
    name = await file_name(ctx, a["item"])
    ctx.memo.update(file=name, source=receipt_surface(ctx), folders=folders)
    await ctx.act({"op": "copy_files", "names": [name], "destination": folders[0]})
    if not transfer_verified(ctx.last, name):
        # never go on to move steps: without a verified copy they would move the original itself
        ctx.fail("copy_failed", f"copying {name!r} into {folders[0]!r} did not verify", final=True)
    for i, folder in enumerate(folders[1:], 1):
        await ctx.act({"op": "move_files", "names": [name], "destination": folder})
        if not transfer_verified(ctx.last, name):
            ctx.fail("move_failed", f"the copy of {name!r} reached {'/'.join(folders[:i])!r} but did not move on "
                     f"into {folder!r}", final=True)
    ctx.memo["target"] = receipt_surface(ctx)
    ctx.memo["moved_into"] = True


async def file_name(ctx: SkillContext, item: str) -> str:
    """A file's exact listed name. File Explorer rows may have no refs (read_rows lists them), and the transfer ops
    take names, so a row the listing shows counts as resolved."""
    try:
        return elem_label(await ctx.resolve(item, "item"))
    except SkillStop as exc:
        listed = [el.name for el in getattr(ctx.state, "elements", {}).values() if el.role == "file"] if ctx.state else []
        exact = [n for n in listed if n.casefold() == item.strip().casefold()]
        if exact:
            return exact[0]
        raise exc


async def via_clipboard(ctx: SkillContext, a: dict[str, Any]) -> None:
    """Copy, open each folder of the destination in turn, paste."""
    if destination_window(ctx, a["destination"]):
        ctx.fail("skipped", "the destination is a window")
    folders = relative_folders(ctx, a["destination"])
    el = await ctx.resolve(ctx.memo.get("file") or a["item"], "item")
    ctx.memo.setdefault("file", elem_label(el))
    await ctx.act({"op": "click", "ref": el["ref"]}, {"op": "key", "chord": mod_key(ctx, "C")})
    for folder in folders:
        hit = await ctx.resolve(folder, "item")
        await ctx.act({"op": "click", "ref": hit["ref"]}, {"op": "key", "chord": "ENTER" if ctx.on_windows else "CMD+DOWN"})
    await ctx.act({"op": "key", "chord": mod_key(ctx, "V")})
    ctx.memo["target"] = receipt_surface(ctx)


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    name = ctx.memo.get("file", "")
    if not name:
        return False, "the copied file's name was not known"
    if ctx.memo.get("moved_into") and transfer_verified(ctx.last, name):
        return True, f"the transfer's own listing check shows {name!r} in {a['destination']}"
    if not await listed(ctx, name, ctx.memo.get("target", "")):
        return False, f"{name!r} is not listed in {a['destination']}"
    src = ctx.memo.get("source", "")
    if src and src != ctx.memo.get("target") and not await listed(ctx, name, src):
        return False, f"{name!r} is in {a['destination']} but no longer in the source window (moved, not copied)"
    return True, f"{name!r} is listed in {a['destination']}" + (" and still in the source" if src != ctx.memo.get("target") else "")


SKILL = Skill(
    "copy_files", "Copy a listed file into another open window (its title) or into a folder path like a/b/c; the "
    "original stays where it is.",
    {"item": arg("the file's name"), "destination": arg("the destination window's title, or folder names like reports/2025/May")},
    ("item", "destination"), (Attempt("windows", via_windows, DESKTOP), Attempt("copy_op", via_copy_op, frozenset({WINDOWS})),
                              Attempt("clipboard", via_clipboard, DESKTOP)), check, platforms=DESKTOP)
