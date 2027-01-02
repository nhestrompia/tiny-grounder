"""copy_text: copy text from the open document (all of it or its first line) into another app's item."""
from __future__ import annotations

from typing import Any

from ...procedures.macros import elements_of
from ...procedures.postconditions import flat
from ..base import DESKTOP, Attempt, Skill, SkillContext, arg, mod_key
from ..common import editor, lines_of, pick_editor, read_text, switch_to, value_of


def part_of(text: str, part: str) -> str:
    if part == "first_line":
        return next((line for line in lines_of(text) if line.strip()), "")
    return text.rstrip("\n")


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    # strict: a whole-document copy out of a document picked by name could paste the wrong text and still verify
    src = await editor(ctx, a.get("source"), documents=False)
    if src is None:
        ctx.fail("not_found", "no text to copy in this window", final=True)
    text = await read_text(ctx, src)
    if not text:
        ctx.fail("empty", "the source has no text", final=True)
    part = a.get("part") or "all"
    want = part_of(text, part)
    ctx.memo["want"] = want
    m = ctx.mod
    if part == "first_line":
        start = "CMD+UP" if ctx.platform == "macos" else "CTRL+HOME"
        to_end = "CMD+SHIFT+RIGHT" if ctx.platform == "macos" else "SHIFT+END"
        await ctx.act({"op": "focus", "ref": src["ref"]}, {"op": "key", "chord": start}, {"op": "key", "chord": to_end},
                      {"op": "key", "chord": f"{m}+C"})
    else:
        await ctx.act({"op": "focus", "ref": src["ref"]}, {"op": "key", "chord": f"{m}+A"}, {"op": "key", "chord": f"{m}+C"})
    await switch_to(ctx, a["target_app"], a.get("target_window") or "")
    if a.get("new_item", True):
        await ctx.act({"op": "key", "chord": mod_key(ctx, "N")})
    snap = await ctx.run("snapshot", {}, stop_on_error=False)
    dest = pick_editor(elements_of(snap)) if snap.ok else None
    paste: list[dict[str, Any]] = [{"op": "focus", "ref": dest["ref"]}] if dest else []
    if dest and not a.get("new_item", True):
        paste.append({"op": "key", "chord": f"{m}+A"})  # an existing item's content is replaced by the copy
    receipt = await ctx.act(*paste, {"op": "key", "chord": f"{m}+V"})
    ctx.memo["dest"] = dest
    ctx.memo["pasted"] = receipt
    got = value_of(receipt, dest["ref"] if dest else "")
    if dest is not None and got is not None and not flat(got):
        # the paste did not land (an empty clipboard): type the copied text instead, exactly as read
        ctx.notes.append("the paste left the target empty; typed the copied text instead")
        ctx.memo["pasted"] = await ctx.act({"op": "type", "ref": dest["ref"], "text": want, "replace": False})


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    want = ctx.memo.get("want", "")
    dest = ctx.memo.get("dest")
    got = value_of(ctx.memo.get("pasted"), dest["ref"] if dest else "")
    if got is None and dest is not None:
        got = await read_text(ctx, dest)
    if got is None:
        return False, "the target gave no readback of its text"
    if flat(want) and flat(want) == flat(got):
        return True, f"the target holds exactly the copied text ({len(flat(want))} characters)"
    if flat(want) and flat(want) in flat(got):
        return True if not a.get("new_item", True) else False, f"the target holds {flat(got)[:80]!r} (more than the copied text)"
    return False, f"the target reads {flat(got)[:80]!r}, not the copied text"


SKILL = Skill(
    "copy_text", "Copy text from the open document or note (all, or its first line) and paste it into another app, "
    "in a new item unless new_item=false.",
    {"target_app": arg("the app to paste into"), "part": arg("all or first_line", enum=["all", "first_line"]),
     "source": arg("the source editor's label; omit for the main editor"),
     "new_item": arg("create a new note/document there first (default true)", "boolean"),
     "target_window": arg("title of the target window, if it is already open")},
    ("target_app",), (Attempt("clipboard", run),), check, platforms=DESKTOP)
