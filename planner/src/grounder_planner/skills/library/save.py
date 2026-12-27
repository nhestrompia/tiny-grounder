"""save: save the front document with the save shortcut, then the File menu; a keep-format prompt keeps the
document's own format."""
from __future__ import annotations

import re
from typing import Any

from ...procedures.macros import _menu, elem_label, elements_of, norm_label
from ...procedures.postconditions import EDITED_RE, fresh, title_of
from ..base import DESKTOP, Attempt, Skill, SkillContext, mod_key

SAVE_ERROR = re.compile(r"(?:could\s*n[o'\u2019]?t|can[\u2019']?t|cannot)\s+be\s+saved|\bsave failed\b|don[\u2019']?t have permission", re.I)
KEEP = re.compile(r"^(?:keep|use)\b.*\bformat\b|^keep current", re.I)


def buttons(receipt: Any) -> dict[str, dict[str, Any]]:
    return {norm_label(elem_label(e)): e for e in elements_of(receipt) if "button" in str(e.get("role", "")).casefold()}


def save_error(receipt: Any) -> str:
    """The text of an error alert the save raised ("The document ... could not be saved."), else ""."""
    return next((elem_label(e) for e in elements_of(receipt) if SAVE_ERROR.search(elem_label(e))), "") if receipt else ""


def prompt_open(receipt: Any) -> str:
    """A save panel or an unanswered save/format prompt, from what the window shows: a Save button together with
    Cancel or Don't Save, or a "Save As" name field. A lone toolbar Save button is no prompt."""
    names = buttons(receipt)
    fields = [e for e in elements_of(receipt) if any(r in str(e.get("role", "")).casefold() for r in ("text", "edit"))
              and norm_label(elem_label(e)).rstrip(":") in ("save as", "export as")]
    if fields or ("save" in names and ({"cancel", "don't save", "dont save"} & set(names))):
        return "a save panel is open"
    if any(KEEP.match(n) for n in names):
        return "a format prompt is open"
    return ""


async def answer_format_prompt(ctx: SkillContext) -> None:
    """A "keep the current format?" prompt after saving: keep the document's own format (its own file type)."""
    receipt = await fresh(ctx)
    names = buttons(receipt)
    title, _ = title_of(receipt)
    ext = title.rsplit(".", 1)[-1].casefold() if "." in title else ""
    keep = [e for n, e in names.items() if KEEP.match(n) and (not ext or ext in n or "keep" in n or "odf" in n and ext.startswith("od"))]
    if len(keep) == 1:
        await ctx.act({"op": "click", "ref": keep[0]["ref"]})
        ctx.notes.append(f"answered the format prompt with {elem_label(keep[0])!r}")


async def by_key(ctx: SkillContext, a: dict[str, Any]) -> None:
    await ctx.act({"op": "key", "chord": mod_key(ctx, "S")})
    await answer_format_prompt(ctx)


async def by_menu(ctx: SkillContext, a: dict[str, Any]) -> None:
    await _menu(ctx, ["File", "Save"])
    await answer_format_prompt(ctx)


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    receipt = await fresh(ctx)
    title, doc = title_of(receipt)
    err = save_error(receipt)
    if err:
        return False, f"saving failed: {err!r} (dismiss the alert; the document is not saved)"
    why = prompt_open(receipt)
    if why:
        return False, f"{why} (window {title!r}); the document is not saved yet"
    if not title:
        return False, "the window title could not be read"
    if EDITED_RE.search(title):
        return False, f"the window title {title!r} still shows unsaved changes"
    data = receipt.data if receipt is not None and isinstance(receipt.data, dict) else {}
    surf = data.get("surface") if isinstance(data.get("surface"), dict) else {}
    if surf.get("document_edited") is True or data.get("document_edited") is True:
        return False, "the window reports unsaved changes"
    return True, f"window title {title!r} shows no unsaved changes" + (f"; document {doc}" if doc else "")


SKILL = Skill("save", "Save the front document (when it was never saved, use save_as with a path instead).", {}, (),
              (Attempt("shortcut", by_key), Attempt("menu", by_menu)), check, platforms=DESKTOP, retry_unverified=True)
