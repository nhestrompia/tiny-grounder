"""save_as: save (or export) the front document under a complete path through the file panel."""
from __future__ import annotations

import posixpath
from typing import Any

from ...procedures.macros import (MacroStop, _menu, focus_node, m_save_as, node_of, norm_label, pick, text_fields)
from ..common import named_file_check
from ..base import DESKTOP, MAC, Attempt, Skill, SkillContext, arg


async def plain(ctx: SkillContext, a: dict[str, Any]) -> None:
    if a.get("format") and ctx.platform == MAC:
        ctx.fail("skipped", "a format was given")
    await m_save_as(ctx, {"path": a["path"], **({"menu": a["menu"]} if a.get("menu") else {})})


async def with_format(ctx: SkillContext, a: dict[str, Any]) -> None:
    """The macOS panel with a File Format pop-up: folder, format, name, commit."""
    if not a.get("format") or ctx.platform != MAC:
        ctx.fail("skipped", "no format")
    folder, name = posixpath.split(a["path"].strip().rstrip("/"))
    if a.get("menu"):
        await _menu(ctx, a["menu"])
    else:
        try:
            await _menu(ctx, ["File", "Save As…"])
        except MacroStop:
            await ctx.act({"op": "key", "chord": "CMD+S"})
    if folder:
        await ctx.act({"op": "key", "chord": "CMD+SHIFT+G"}, {"op": "type", "text": folder + "/", "replace": True, "submit": True})
    focused = focus_node(ctx.last)
    els = await ctx.elements(refresh=True)
    popup = next((e for e in els if any(r in str(e.get("role", "")).casefold() for r in ("popup", "pop up", "combo"))
                  and any(w in norm_label(str(e.get("label") or "")) for w in ("format", "type", "file format"))), None)
    if popup is not None and norm_label(str(popup.get("value") or "")) != norm_label(a["format"]):
        await ctx.act({"op": "select_option", "ref": popup["ref"], "values": [a["format"]]})
        els = await ctx.elements(refresh=True)
    fields = text_fields(els)
    field_ = (pick(fields, "Save As") or pick(fields, "Export As") or pick(fields, "Name")
              or next((e for e in fields if focused and node_of(e["ref"]) == focused), None))
    if field_ is None:
        ctx.fail("not_found", "the panel's name field was not found")
    steps: list[dict[str, Any]] = [{"op": "type", "ref": field_["ref"], "text": name, "replace": True}]
    commit = pick(els, "Save", ("button",)) or pick(els, "Export", ("button",))
    steps.append({"op": "click", "ref": commit["ref"]} if commit else {"op": "key", "chord": "RETURN"})
    await ctx.act(*steps)


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    return await named_file_check(ctx, a["path"])


SKILL = Skill(
    "save_as", "Save or export the front document under a complete path (folder and file name) through the file panel; "
    "menu picks the command (e.g. [\"File\", \"Export…\"]), format the panel's file format.",
    {"path": arg("complete destination path including the file name"),
     "menu": arg("menu path that opens the panel; default File > Save As…", "array"),
     "format": arg("file format to pick in the panel, e.g. PNG or Rich Text Document")},
    ("path",), (Attempt("panel", plain), Attempt("panel_with_format", with_format)), check, platforms=DESKTOP)
