"""open_file: open a file through the front app's Open panel by its complete path."""
from __future__ import annotations

import asyncio
import re
from typing import Any

from ...procedures.macros import MacroStop, _menu, _open_panel, elem_label, elements_of, m_open_file, pick
from ..base import DESKTOP, MAC, WINDOWS, Attempt, Skill, SkillContext, arg
from ...procedures.macros import text_fields
from ..common import data_of, named_file_check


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


WIN_ABSOLUTE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")
REFUSED = re.compile(r"not valid|cannot find|can't find|check the file name|does not exist", re.I)


async def windows_panel(ctx: SkillContext, a: dict[str, Any]) -> None:
    """CTRL+O, the complete path, ENTER; a path the dialog refuses closes the dialog again (nothing left open)."""
    path = a["path"].strip()
    if not WIN_ABSOLUTE.match(path):
        ctx.fail("not_absolute", f"{path!r} is not a complete Windows path: give C:\\...\\name, or select the file "
                 "in File Explorer and press RETURN", final=True)
    await m_open_file(ctx, {"path": path})
    await asyncio.sleep(ctx.settle_wait or 0)
    snap = await ctx.run("snapshot", {}, stop_on_error=False)
    said = next((elem_label(e) for e in elements_of(snap) if REFUSED.search(elem_label(e))), "") if snap.ok else ""
    if said:
        await ctx.act({"op": "key", "chord": "ESCAPE"}, stop_on_error=False)
        await ctx.act({"op": "key", "chord": "ESCAPE"}, stop_on_error=False)
        ctx.fail("path_refused", f"the Open dialog refused the path: {said!r}", final=True)


async def windows_refs(ctx: SkillContext, a: dict[str, Any]) -> None:
    """File > Open, then the dialog's File name box and Open button by their refs: for a window that refuses
    keyboard focus (element actions need none)."""
    path = a["path"].strip()
    if not WIN_ABSOLUTE.match(path):
        ctx.fail("not_absolute", f"{path!r} is not a complete Windows path", final=True)
    opened = await _menu(ctx, ["File", "Open..."])
    surface = next((str(w.get("surface")) for w in (data_of(opened).get("windows_opened") or [])
                    if isinstance(w, dict) and w.get("surface")), "")
    if not surface:
        surface = next((str(w.get("surface")) for w in (data_of(opened).get("windows") or [])
                        if isinstance(w, dict) and w.get("active") and "open" in str(w.get("title", "")).casefold()), "")
    snap = await ctx.run("snapshot", {"budget": 1500, **({"surface": surface} if surface else {})}, stop_on_error=False)
    els = elements_of(snap) if snap.ok else []
    name_box = pick(text_fields(els), "File name")
    button = pick(els, "Open", ("button",))
    if not (name_box and button):
        ctx.fail("no_panel", "the Open dialog's File name box or Open button was not found", final=True)
    await ctx.act({"op": "type", "ref": name_box["ref"], "text": path, "replace": True},
                  {"op": "click", "ref": button["ref"]})


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    if ctx.platform == MAC:
        await mac_panel(ctx, a)
    else:
        await windows_panel(ctx, a)


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    return await named_file_check(ctx, a["path"])


SKILL = Skill("open_file", "Open a file in the front app through its Open panel, by its complete path (on the Mac ~ is allowed; on Windows C:\\...).",
              {"path": arg("the file's complete path")}, ("path",), (Attempt("open_panel", run), Attempt("file_menu", windows_refs, frozenset({WINDOWS}))), check,
              platforms=DESKTOP)
