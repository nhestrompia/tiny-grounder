"""Postconditions for the planner macros: after a macro runs, the planner checks its effect in the app with
tiny-grounder's own reads (receipt readback, find, snapshot, read_text) and reports ``verified`` with evidence.

A small model cannot tell from the transcript whether a goal is met (docs/planner-cascade.md), so the session lets
``done`` with ``completed`` through after a macro only when that macro was verified; an unverified result goes back
to the model with the evidence. A check returns ``(True, evidence)``, ``(False, evidence)``, or ``(None, "")`` for a
macro with nothing to check (read_rows_answer answers rather than changes).

Every check uses existing tiny-grounder calls only, and reads what the app shows now:

| macro | postcondition |
|---|---|
| save_file | the window title has no unsaved marker ("Edited", a leading "*") and no save panel is open |
| save_as, open_file | the window title or document URL names the file, with the same extension |
| rename_item | find(new name) has an exact match; find(old name) has none |
| replace_all_text | the act's readback.value (or read_text on Windows) equals the text |
| append_text | readback.value (or read_text) ends with the text |
| menu_path, context_menu_pick, click_labels | the receipt reports a change (state_changes, record_diff, an opened window, a readback) |
| copy_paste | the paste target's readback contains the copied text (or, for files, find(file) in the target) |
| find_replace_all | read_text no longer holds the old word and holds the new one |
| replace_in_text | read_text holds the new text |
| copy_into_folder | find(file name) in the destination folder has an exact match |
| move_item | find(file) matches in the target window and no longer in the source (else "copied, not moved") |
| trash_item | find(file) no longer lists the item |
| tag_item | the file's row shows the tag name in its fields |
| command_palette | a non-textbox element names the command's result (the palette's own echo does not count) |
"""
from __future__ import annotations

import asyncio
import json
import posixpath
import re
from typing import Any, Awaitable, Callable

from ..client import Receipt
from .macros import WINDOWS, MacroContext, elem_label, elements_of, norm_label

Check = Callable[[MacroContext, dict[str, Any]], Awaitable[tuple[bool | None, str]]]
EDITED_RE = re.compile(r"(^\*|\bEdited\b|\bunsaved\b|•)", re.IGNORECASE)


def flat(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "").replace("\r", "")).strip()


def readback_value(receipt: Receipt | None) -> str | None:
    if receipt is None:
        return None
    values = [r.get("value") for r in receipt.readback if isinstance(r.get("value"), str)]
    if values:
        return values[-1]
    data = receipt.data if isinstance(receipt.data, dict) else {}
    for key in ("text", "content", "value"):
        if isinstance(data.get(key), str):
            return data[key]
    return None


def changed(receipt: Receipt | None) -> str:
    """Evidence that an act changed something, or '' when the receipt reports nothing."""
    if receipt is None or not receipt.ok:
        return ""
    data = receipt.data if isinstance(receipt.data, dict) else {}
    if data.get("state_changes"):
        kinds = [str(c.get("type", "change")) for c in data["state_changes"] if isinstance(c, dict)]
        return "state_changes: " + ", ".join(kinds[:3] or ["change"])
    diff = data.get("record_diff")
    if isinstance(diff, dict) and diff.get("changed"):
        return "record_diff changed"
    for step in data.get("steps") or []:
        if isinstance(step, dict) and step.get("opened"):
            return "opened " + ", ".join(str(o.get("target") or o.get("window") or "") for o in step["opened"] if isinstance(o, dict))
    value = readback_value(receipt) if receipt.readback else None
    # a readback value is evidence; a bare readback (selected=false, enabled=true) is not: a RETURN that only
    # echoed the focused button once counted as a change and cleared the unverified flag
    return f"readback {flat(value)[:80]!r}" if value else ""


def title_of(receipt: Receipt | None) -> tuple[str, str]:
    data = receipt.data if receipt is not None and isinstance(receipt.data, dict) else {}
    surf = data.get("surface") if isinstance(data.get("surface"), dict) else {}
    return str(surf.get("title") or data.get("title") or ""), str(surf.get("document") or data.get("document") or "")


async def fresh(ctx: MacroContext) -> Receipt | None:
    await ctx.run("snapshot", {}, stop_on_error=False)
    return ctx.last


async def found(ctx: MacroContext, text: str) -> bool:
    receipt = await ctx.run("find", {"text": text}, stop_on_error=False)
    want = norm_label(text)
    return any(norm_label(elem_label(e)) == want for e in elements_of(receipt))


async def editor_text(ctx: MacroContext, ref: str | None) -> str | None:
    """The editor's text now: the typing step's readback (authoritative), else the latest act readback, else
    (Windows, where readback can echo doubled text) an act read_text on the ref."""
    value = readback_value(ctx.memo.get("typed")) if ctx.memo.get("typed") is not None else readback_value(ctx.last)
    if value is not None and ctx.platform != WINDOWS:
        return value
    if ctx.platform == WINDOWS:
        step: dict[str, Any] = {"op": "read_text"}
        if ref:
            step["ref"] = ref
        receipt = await ctx.run("act", {"actions": [step]}, stop_on_error=False)
        return readback_value(receipt) if receipt.ok else value
    return value


# ---------------------------------------------------------------- per-macro checks


SAVE_ERROR = re.compile(r"(?:could\s*n[o'\u2019]?t|can[\u2019']?t|cannot)\s+be\s+saved|\bsave failed\b|"
                        r"don[\u2019']?t have permission", re.I)
KEEP_FORMAT = re.compile(r"^(?:keep|use)\b.*\bformat\b|^keep current", re.I)


def buttons(receipt: Receipt | None) -> dict[str, dict[str, Any]]:
    return {norm_label(elem_label(e)): e for e in elements_of(receipt) if "button" in str(e.get("role", "")).casefold()} \
        if receipt is not None else {}


def save_error(receipt: Receipt | None) -> str:
    """The text of an error alert a save raised ("The document ... could not be saved."), else ""."""
    return next((elem_label(e) for e in elements_of(receipt) if SAVE_ERROR.search(elem_label(e))), "") if receipt else ""


def prompt_open(receipt: Receipt | None) -> str:
    """A save panel or an unanswered save/format prompt: a Save button together with Cancel or Don't Save, a
    "Save As" name field, or a keep-format button. A lone toolbar Save button is no prompt."""
    if receipt is None:
        return ""
    names = buttons(receipt)
    fields = [e for e in elements_of(receipt) if any(r in str(e.get("role", "")).casefold() for r in ("text", "edit"))
              and norm_label(elem_label(e)).rstrip(":") in ("save as", "export as")]
    if fields or ("save" in names and ({"cancel", "don't save", "dont save"} & set(names))):
        return "a save panel is open"
    if any(KEEP_FORMAT.match(n) for n in names):
        return "a format prompt is open"
    return ""


def confirm_open(receipt: Receipt | None) -> str:
    """An unanswered confirmation ("Convert this document to plain text?" with OK and Cancel): the question
    text, else "". The command that raised it has not taken effect until the question is answered."""
    if receipt is None:
        return ""
    names = buttons(receipt)
    if "cancel" not in names or len(names) < 2:
        return ""
    return next((elem_label(e).strip() for e in elements_of(receipt)
                 if str(e.get("role", "")).casefold() in ("text", "statictext", "static text", "label")
                 and elem_label(e).strip().endswith("?")), "")


def names_file(title: str, document: str, path: str) -> bool:
    """The window title or document URL names the file: the full name, or its stem as a whole word when the title
    shows no other extension for it ("out.png" is not "out.jpg"; "note.txt" is not "Notepad")."""
    from urllib.parse import unquote

    name = re.split(r"[\\/]", path.strip().rstrip("/\\"))[-1]
    stem = name.rsplit(".", 1)[0] if "." in name else name
    hay = norm_label(title + " " + unquote(document or ""))
    if norm_label(name) and re.search(r"(?<![\w.-])" + re.escape(norm_label(name)) + r"(?![\w-])", hay):
        return True
    t = norm_label(title)
    m = re.search(r"(?<![\w.-])" + re.escape(norm_label(stem)) + r"(?:\.(\w{1,5}))?(?![\w-])", t) if stem else None
    return bool(m) and m.group(1) is None


async def v_save(ctx: MacroContext, a: dict[str, Any]) -> tuple[bool | None, str]:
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
    return True, f"window title {title!r} shows no unsaved changes" + (f"; document {doc}" if doc else "")


async def v_named_file(ctx: MacroContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    name = posixpath.basename(a["path"].replace("\\", "/").rstrip("/"))
    receipt = await fresh(ctx)
    title, doc = title_of(receipt)
    if names_file(title, doc, name):
        return True, f"window title {title!r}" + (f", document {doc}" if doc else "") + f" names {name}"
    return False, f"window title {title!r}" + (f", document {doc}" if doc else "") + f" does not name {name}"


async def v_rename(ctx: MacroContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    new, old = a["name"], ctx.memo.get("old", "")
    typed = readback_value(ctx.last)  # a name field (Shortcuts, an editor title) reads back but is not a find hit
    if not await found(ctx, new):
        if typed is not None and flat(typed) == flat(new) and not (old and await found(ctx, old)):
            return True, f"the name field reads back {new!r}" + (f" and {old!r} is gone" if old else "")
        return False, f"find({new!r}) found no item with exactly that name"
    if old and norm_label(old) != norm_label(new) and await found(ctx, old):
        return False, f"{new!r} is present but {old!r} is still listed"
    return True, f"find({new!r}) matches" + (f" and {old!r} is gone" if old else "")


async def v_replace_all(ctx: MacroContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    text = await editor_text(ctx, a.get("ref"))
    if text is None:
        return False, "no readback of the editor's text to check"
    if flat(text) == flat(a["text"]):
        return True, f"readback equals the text ({len(flat(text))} characters)"
    return False, f"readback is {flat(text)[:120]!r}, not the requested text"


async def v_append(ctx: MacroContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    text = await editor_text(ctx, a.get("ref"))
    if text is None:
        return False, "no readback of the editor's text to check"
    if flat(text).endswith(flat(a["text"])):
        return True, f"readback ends with the added text ({len(flat(text))} characters in all)"
    return False, f"readback ends with {flat(text)[-120:]!r}, not the added text"


async def v_changed(ctx: MacroContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    evidence = changed(ctx.last)
    if evidence:
        return True, evidence
    return False, "unverified: the receipt reports no change; check the app before calling done"


async def v_context_menu(ctx: MacroContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    option = a.get("option")
    if option:
        value = readback_value(ctx.last)
        if value is not None and norm_label(value) == norm_label(option):
            return True, f"readback value is {value!r}"
    return await v_changed(ctx, a)


async def v_copy_paste(ctx: MacroContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    source = ctx.memo.get("source_text", "")
    if a.get("select_all", True) is False and source:  # a file or item: it must now be listed in the target
        if await found(ctx, source):
            return True, f"find({source!r}) matches in the target"
        return False, f"find({source!r}) found nothing in the target"
    value = readback_value(ctx.last)
    if value is None:
        return False, "the paste receipt has no readback of the target; read the target before calling done"
    if source and flat(source) not in flat(value):
        return False, f"target readback {flat(value)[:120]!r} does not contain the copied text"
    if not flat(value):
        return False, "the target is empty after the paste"
    return True, f"target readback {flat(value)[:80]!r}" + (" contains the copied text" if source else "")


async def v_find_replace(ctx: MacroContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    text = await editor_text(ctx, None)
    if text is None:
        return False, "read_text gave no editor text to check"
    old, new = a["find"], a["replace"]
    if re.search(rf"\b{re.escape(old)}\b", text) or new not in text:
        return False, f"the text still holds {old!r} or lacks {new!r}"
    return True, f"read_text: no {old!r} left, {new!r} present"


async def v_replace_in_text(ctx: MacroContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    text = await editor_text(ctx, a.get("ref"))
    if text is None:
        return False, "read_text gave no editor text to check"
    if flat(a["text"]) in flat(text):
        return True, "read_text holds the new text"
    return False, f"read_text is {flat(text)[:120]!r}, without the new text"


async def v_copy_into(ctx: MacroContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    name = ctx.memo.get("file", "")
    if not name:
        return False, "the copied file's name was not known; check the destination listing"
    if await found(ctx, name):
        return True, f"find({name!r}) matches in {' > '.join(a['folders'])}"
    return False, f"find({name!r}) found nothing in the destination"


async def found_on(ctx: MacroContext, text: str, surface: str) -> bool:
    args: dict[str, Any] = {"text": text}
    if surface:
        args["surface"] = surface
    receipt = await ctx.run("find", args, stop_on_error=False)
    want = norm_label(text)
    return any(norm_label(elem_label(e)) == want for e in elements_of(receipt))


async def v_move(ctx: MacroContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    name = ctx.memo.get("file", "")
    if not name:
        return False, "the moved file's name was not known; check both windows"
    if not await found_on(ctx, name, ctx.memo.get("target_surface", "")):
        return False, f"find({name!r}) found nothing in {a['target_window']}"
    src = ctx.memo.get("source_surface", "")
    if src and await found_on(ctx, name, src):
        await asyncio.sleep(ctx.settle_wait)  # an unfocused Finder window can list a moved file for a moment
        if await found_on(ctx, name, src):
            return False, (f"{name!r} is in {a['target_window']} and still listed in the source window, so it may "
                           "have been copied; re-check the source window before changing anything")
    return True, f"{name!r} is in {a['target_window']} and gone from the source"


async def v_trash(ctx: MacroContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    name = ctx.memo.get("file", "")
    if not name:
        return False, "the file's name was not known; check the folder listing"
    if await found(ctx, name):
        await asyncio.sleep(ctx.settle_wait)
        if await found(ctx, name):
            return False, f"{name!r} is still listed in this folder"
    return True, f"{name!r} is no longer listed in this folder"


async def v_tag(ctx: MacroContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    """The tag must show on the file's own row (label, value or tags); a menu click alone proves nothing."""
    name, tag = ctx.memo.get("file", ""), norm_label(a["tag"])
    receipt = await ctx.run("find", {"text": name}, stop_on_error=False) if name else await fresh(ctx)
    for e in elements_of(receipt):
        if name and norm_label(elem_label(e)) != norm_label(name):
            continue
        shown = norm_label(json.dumps({k: v for k, v in e.items() if k not in ("ref",)}, ensure_ascii=False))
        if tag and tag in shown:
            return True, f"{name!r} row shows the {a['tag']} tag"
    checked = ctx.memo.get("checked_label", "")
    if checked and tag in norm_label(checked) and ctx.memo.get("checked_readback"):
        return True, f"the tag control {checked!r} reads checked for {name!r}"
    return False, f"unverified: no row for {name!r} shows the {a['tag']} tag"


async def v_palette(ctx: MacroContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    expect = a.get("expect") or a["command"].lstrip(">").split(":")[-1].strip()
    receipt = await ctx.run("find", {"text": expect}, stop_on_error=False)
    hits = [e for e in elements_of(receipt) if norm_label(expect) in norm_label(elem_label(e))
            and "textbox" not in str(e.get("role", "")) and "text field" not in str(e.get("role", ""))]
    if hits:
        return True, f"{expect!r} shows as {hits[0].get('role', 'an element')} {hits[0].get('label', '')!r}"
    return False, f"unverified: nothing outside the palette shows {expect!r}"


async def v_none(ctx: MacroContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    return None, ""


CHECKS: dict[str, Check] = {
    "save_file": v_save, "save_as": v_named_file, "open_file": v_named_file, "menu_path": v_changed,
    "rename_item": v_rename, "copy_paste": v_copy_paste, "replace_all_text": v_replace_all, "append_text": v_append,
    "context_menu_pick": v_context_menu, "click_labels": v_changed, "read_rows_answer": v_none,
    "move_item": v_move, "trash_item": v_trash, "tag_item": v_tag, "command_palette": v_palette,
    "find_replace_all": v_find_replace, "replace_in_text": v_replace_in_text, "copy_into_folder": v_copy_into,
}


async def verify(name: str, ctx: MacroContext, args: dict[str, Any]) -> tuple[bool | None, str]:
    check = CHECKS.get(name, v_none)
    try:
        return await check(ctx, args)
    except Exception as exc:  # a check must never break the run; it just cannot vouch for the result
        return False, f"the check could not run ({type(exc).__name__}: {exc})"
