"""save_as: save (or export) the front document under a complete path through the file panel."""
from __future__ import annotations

import asyncio
import posixpath
from typing import Any

from ...procedures.macros import MacroStop, _menu, elem_label, focus_node, m_save_as, node_of, norm_label, pick, text_fields
from ...procedures.postconditions import prompt_open
from ..base import DESKTOP, MAC, Attempt, Skill, SkillContext, arg
from ..common import named_file_check

PANEL_FIELDS = ("Save As", "Export As", "Name")


def panel_parts(els: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The open file panel's name field and its commit button (None, None: no panel is up)."""
    fields = text_fields(els)
    field_ = next((pick(fields, label) for label in PANEL_FIELDS if pick(fields, label)), None)
    commit = pick(els, "Save", ("button",)) or pick(els, "Export", ("button",))
    return field_, commit


async def wait_panel(ctx: SkillContext, tries: int = 4) -> list[dict[str, Any]]:
    """The panel's elements once it is up. A sheet slides in over a moment (the window can even read as gone while
    it does); nothing is typed until it shows, so a missing panel never sends text into the document."""
    for i in range(tries):
        if i:
            await asyncio.sleep(max(ctx.settle_wait, 0.5) if ctx.settle_wait else 0)
        try:
            els = await ctx.elements(refresh=True)
        except MacroStop:
            continue
        field_, commit = panel_parts(els)
        if field_ is not None or commit is not None:
            return els
    ctx.fail("no_panel", "the save panel did not appear", final=True)
    return []


async def open_panel(ctx: SkillContext, menu: list[str] | None) -> None:
    snap = await ctx.run("snapshot", {}, stop_on_error=False)
    if snap.ok and prompt_open(snap) == "a save panel is open":
        ctx.notes.append("a save panel was already open; used it")  # its menu items are disabled while it shows
        return
    if menu:
        try:
            await _menu(ctx, menu)
            return
        except MacroStop:
            ctx.notes.append(f"no menu item {' > '.join(menu)}; used File > Save As")  # a guessed menu is no reason to stop
    # TextEdit-style apps bind CMD+SHIFT+S to Duplicate; File > Save As… is the panel, CMD+S for an untitled one
    try:
        await _menu(ctx, ["File", "Save As…"])
    except MacroStop:
        await ctx.act({"op": "key", "chord": "CMD+S"})


async def mac_panel(ctx: SkillContext, a: dict[str, Any]) -> None:
    """Folder (Go to: CMD+SHIFT+G), the File Format pop-up when given, the name, commit; a 'Replace' confirmation is
    accepted only when the goal itself names the file."""
    if ctx.platform != MAC:
        ctx.fail("skipped", "not macOS")
    folder, name = posixpath.split(a["path"].strip().rstrip("/"))
    if folder and not folder.startswith(("/", "~")):
        ctx.fail("not_absolute", f"{a['path']!r} is not a complete path: give /... or ~/... with the file name", final=True)
    await open_panel(ctx, a.get("menu"))
    await wait_panel(ctx)
    if folder:
        await ctx.act({"op": "key", "chord": "CMD+SHIFT+G"}, {"op": "type", "text": folder + "/", "replace": True, "submit": True})
    focused = focus_node(ctx.last)
    els = await wait_panel(ctx)
    if a.get("format"):
        pops = [e for e in els if any(r in str(e.get("role", "")).casefold() for r in ("popup", "pop up", "combo"))]

        def names_format(e: dict[str, Any]) -> bool:
            # the pop-up's own label, or the label it sits under ("copper.png · Format:" names a pop-up labelled PNG)
            segs = [norm_label(x) for x in str(e.get("parent") or "").split(" · ")[1:2]]
            return any(w in norm_label(str(e.get("label") or "")) or any(seg.startswith(w) for seg in segs)
                       for w in ("format", "file format", "file type", "save as type"))

        popup = next((e for e in pops if names_format(e)), None)
        shown = next((e for e in pops if norm_label(elem_label(e)) == norm_label(a["format"])), None)
        if popup is None and shown is None:
            if not (name and "." in name.strip(".")):
                ctx.fail("not_found", "the panel has no file format pop-up", final=True)
            # a plain-text panel has no format pop-up: the name's extension sets the type (a keep-format prompt
            # that follows is answered by the save check's prompt handling)
            ctx.notes.append("no file format pop-up; the file name's extension sets the type")
        elif popup is None:
            popup = shown  # labelled by its current value, which is the format wanted
        if popup is not None and norm_label(str(popup.get("value") or elem_label(popup))) != norm_label(a["format"]):
            await ctx.act({"op": "select_option", "ref": popup["ref"], "values": [a["format"]]})
            els = await wait_panel(ctx)
    field_, commit = panel_parts(els)
    if field_ is None and focused:
        field_ = next((e for e in text_fields(els) if node_of(e["ref"]) == focused), None)
    if name and field_ is None:
        ctx.fail("not_found", "the panel's name field was not found", final=True)
    steps: list[dict[str, Any]] = []
    if name and norm_label(str(field_.get("value") or "")) != norm_label(name):
        steps.append({"op": "type", "ref": field_["ref"], "text": name, "replace": True})
    steps.append({"op": "click", "ref": commit["ref"]} if commit else {"op": "key", "chord": "RETURN"})
    await ctx.act(*steps)
    from .save import answer_format_prompt
    await answer_format_prompt(ctx)  # "keep the current format?" after naming a file: keep the named type
    after = await ctx.elements(refresh=True)
    exists = any("already exists" in norm_label(elem_label(e)) or "already exists" in norm_label(str(e.get("parent") or ""))
                 for e in after)
    replace = pick(after, "Replace", ("button",))
    if exists and replace is not None:
        if norm_label(name) not in norm_label(ctx.goal):
            ctx.fail("would_replace", f"{name} already exists there and the goal does not name it", final=True)
        await ctx.act({"op": "click", "ref": replace["ref"]})
        ctx.notes.append(f"replaced the existing {name} (the goal names it)")


async def windows_panel(ctx: SkillContext, a: dict[str, Any]) -> None:
    if ctx.platform == MAC:
        ctx.fail("skipped", "macOS")
    await m_save_as(ctx, {"path": a["path"], **({"menu": a["menu"]} if a.get("menu") else {})})


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    from ...procedures.postconditions import fresh, save_error

    err = save_error(await fresh(ctx))
    if err:
        return False, f"saving failed: {err!r} (dismiss the alert; nothing was saved)"
    return await named_file_check(ctx, a["path"])


SKILL = Skill(
    "save_as", "Save or export the front document under a complete path (folder and file name) through the file panel; "
    "menu picks the command (e.g. [\"File\", \"Export…\"]), format the panel's file format.",
    {"path": arg("complete destination path including the file name"),
     "menu": arg("menu path that opens the panel; default File > Save As…", "array"),
     "format": arg("file format to pick in the panel, e.g. PNG or Rich Text Document")},
    ("path",), (Attempt("mac_panel", mac_panel), Attempt("windows_panel", windows_panel)), check, platforms=DESKTOP)
