"""Shared steps and reads for the skill bodies: element and editor lookup, text reads, window switching.

Everything here is a tiny-grounder call or a reading of its receipts; nothing names an app, a file or a task.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any

from ..client import Receipt
from ..procedures.macros import elem_label, elements_of, norm_label, node_of, open_destination
from ..procedures.postconditions import confirm_open, flat, names_file, readback_value
from .base import SkillContext, SkillStop
from .ranker import INPUT_ROLES, has, role_of

EDITOR_ROLES = ("text area", "textarea", "document", "edit", "text view", "textview", "editor")


def data_of(receipt: Receipt | None) -> dict[str, Any]:
    return receipt.data if receipt is not None and isinstance(receipt.data, dict) else {}


def window_title(receipt: Receipt | None) -> str:
    data = data_of(receipt)
    surf = data.get("surface") if isinstance(data.get("surface"), dict) else {}
    post = data.get("post_state") if isinstance(data.get("post_state"), dict) else {}
    return str(surf.get("title") or data.get("title") or post.get("title") or "")


def current_title(ctx: SkillContext) -> str:
    return window_title(ctx.last) or (getattr(ctx.state, "title", "") if ctx.state is not None else "")


def is_editor(e: dict[str, Any]) -> bool:
    role = role_of(e)
    label = norm_label(elem_label(e))
    return has(role, EDITOR_ROLES) or (has(role, INPUT_ROLES) and ("editor" in label or "document" in label))


def pick_editor(elements: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The window's main text editor: a text area or document; of several, the one holding the most text."""
    editors = [e for e in elements if is_editor(e)]
    if not editors:
        # any text input, but not a search box or a dialog's labelled form field ("Find what:")
        editors = [e for e in elements if has(role_of(e), INPUT_ROLES) and "search" not in norm_label(elem_label(e))
                   and not elem_label(e).rstrip().endswith(":")]
    if not editors:
        return None
    return max(editors, key=lambda e: len(str(e.get("value") or "")))


DOC_WORDS = re.compile(r"^\s*(?:the\s+)?(?:open\s+|main\s+)?(?:document|editor|text\s*(?:area|view|editor)?|body|"
                       r"page|note|content)(?:\s+(?:body|area|text|window))?\s*$", re.I)


TAB_STATE = re.compile(r"[.\s]+(?:un)?modified\.?\s*$", re.I)
DOC_NAME = re.compile(r"^[\w .()-]+\.[A-Za-z0-9]{1,5}$")


def document_name(target: str | None) -> str:
    """The file name a target means when it names an open document by its tab or title ("memo.md. Modified.",
    "*memo.md - Editor"), else ""."""
    name = TAB_STATE.sub("", APP_SUFFIX.sub("", str(target or "").strip())).strip().lstrip("*").strip()
    name = re.split(r"[\\/]", name)[-1].strip()  # a title that shows the full path (C:\...\memo.txt)
    return name if DOC_NAME.match(name) else ""


async def bring_document(ctx: SkillContext, target: str | None) -> bool:
    """Bring forward the open document a target names (its window, else its tab). True when it is in front now."""
    name = document_name(target)
    if not name:
        return False
    if names_file(current_title(ctx), "", name):
        return True
    wins = [t for t in ctx.window_targets if names_file(t, "", name)]
    if len(wins) == 1:
        try:
            await switch_to(ctx, "", wins[0])
            return True
        except SkillStop:
            pass
    if len(wins) > 1:
        raise SkillStop("ambiguous", f"{len(wins)} open windows show {name!r}: " + ", ".join(repr(t) for t in wins[:5]), final=True)
    return await select_tab(ctx, name)


async def editor(ctx: SkillContext, target: str | None, documents: bool = True) -> dict[str, Any] | None:
    """The element a text skill writes to: the named field, else the main editor (None: type at the focus). With
    ``documents``, a target that names an open document (its tab or window) means that document's editor."""
    if target:
        try:
            return await ctx.resolve(target, "field")
        except SkillStop as stop:
            # "document", "the editor", "text area": a generic name for the open document's editor, not a label
            if stop.code != "not_found":
                raise
            if not DOC_WORDS.search(target) and not (documents and await bring_document(ctx, target)):
                raise
    found = pick_editor(elements_of(ctx.last)) if ctx.last is not None else None
    if found is None:
        snap = await ctx.run("snapshot", {}, stop_on_error=False)
        found = pick_editor(elements_of(snap)) if snap.ok else None
        if found is None and snap.ok and (data_of(snap).get("omitted") or {}):
            # the default budget left controls out (a toolbar-heavy editor window): look again with room for them
            snap = await ctx.run("snapshot", {"budget": 2000}, stop_on_error=False)
            found = pick_editor(elements_of(snap)) if snap.ok else None
    return found


def value_of(receipt: Receipt | None, ref: str = "") -> str | None:
    """The text a receipt reports for ``ref`` (readback, a read_text result, or the element's value), with line
    ends as \n (Windows editors read back \r or \r\n)."""
    text = raw_value(receipt, ref)
    return text.replace("\r\n", "\n").replace("\r", "\n") if isinstance(text, str) else text


def raw_value(receipt: Receipt | None, ref: str = "") -> str | None:
    if receipt is None:
        return None
    data = data_of(receipt)
    for step in data.get("steps") or []:
        if isinstance(step, dict) and isinstance(step.get("text"), str):
            return step["text"]
    value = readback_value(receipt)
    if value is not None:
        return value
    if ref:
        for change in data.get("state_changes") or []:  # macOS: {"ref", "changes": {"value": {"after": ...}}}
            if isinstance(change, dict) and node_of(str(change.get("ref") or "")) == node_of(ref):
                after = ((change.get("changes") or {}).get("value") or {}).get("after")
                if isinstance(after, str):
                    return after
        focus = data.get("focus") if isinstance(data.get("focus"), dict) else {}
        if node_of(str(focus.get("ref") or "")) == node_of(ref) and isinstance(focus.get("value"), str):
            return focus["value"]
        for e in elements_of(receipt):
            if node_of(e.get("ref", "")) == node_of(ref) and isinstance(e.get("value"), str):
                return e["value"]
    return None


async def read_text(ctx: SkillContext, el: dict[str, Any] | None) -> str | None:
    """An editor's text now. ``read_text`` is an act op (Windows editors, and whatever else serves it); a macOS
    element's AX value is the fallback. Logged as read evidence."""
    step: dict[str, Any] = {"op": "read_text"}
    if el is not None:
        step["ref"] = el["ref"]
    receipt = await ctx.run("act", {"actions": [step]}, stop_on_error=False)
    text = value_of(receipt) if receipt.ok else None
    if text is None and el is not None:
        hits = await ctx.run("find", {"text": elem_label(el) or "text"}, stop_on_error=False)
        text = next((str(e.get("value")) for e in elements_of(hits) if node_of(e.get("ref", "")) == node_of(el["ref"])
                     and isinstance(e.get("value"), str)), None)
        if text is None:
            snap = await ctx.run("snapshot", {}, stop_on_error=False)
            text = value_of(snap, el["ref"])
        if text is None and isinstance(el.get("value"), str):
            text = el["value"]
    if text is not None:
        ctx.read(text)
    return text


async def field_value(ctx: SkillContext, typed: Receipt | None, ref: str) -> str | None:
    """A field's text after typing: the act's own report, else the element's value in a fresh snapshot."""
    value = value_of(typed, ref)
    if value is None and ref:
        snap = await ctx.run("snapshot", {}, stop_on_error=False)
        value = value_of(snap, ref) if snap.ok else None
    return value


def lines_of(text: str) -> list[str]:
    return [line for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]


async def switch_to(ctx: SkillContext, app: str, window: str = "") -> Receipt:
    """Raise an app or one of its windows. A window is matched to the open windows the receipts list: exactly, else
    the one title that contains it; several candidates are refused (a decoy window looks like the target)."""
    titles = dict(ctx.window_targets)
    want = window or ""
    if want and titles:
        exact = [t for t in titles if norm_label(t) == norm_label(want)]
        part = [t for t in titles if norm_label(want) in norm_label(t)]
        pool = exact or part
        if len(pool) > 1:
            raise SkillStop("ambiguous", f"{len(pool)} open windows match {want!r}: "
                            + ", ".join(repr(t) for t in pool[:5]), final=True)
        if pool and titles.get(pool[0]):
            receipt = await ctx.run("open", {"destination": titles[pool[0]]}, stop_on_error=False)
            if receipt.ok:
                return receipt
    if want and app:
        receipt = await ctx.run("open", {"destination": {"window": f"{app}::{want}"}}, stop_on_error=False)
        if receipt.ok:
            return receipt
        receipt = await ctx.run("open", {"destination": f"{app}::{want}"}, stop_on_error=False)
        if receipt.ok:
            return receipt
    target = app or want
    receipt = await ctx.run("open", {"destination": open_destination(target)}, stop_on_error=False)
    if not receipt.ok and not window and app:
        receipt = await ctx.run("open", {"destination": app}, stop_on_error=False)
    if not receipt.ok:
        raise SkillStop(receipt.error_code or "open_failed", receipt.error_detail[:160])
    return receipt


APP_SUFFIX = re.compile(r"\s+[-–—]\s+[^-–—]+$")


async def select_tab(ctx: SkillContext, want: str) -> bool:
    """Select the one document tab whose label starts with ``want`` (a file name; " - Notepad" style suffixes are
    ignored). Tabs of one window are not windows, so switch_to cannot raise them. False when no single tab fits."""
    name = APP_SUFFIX.sub("", want.strip()).lstrip("*")
    if not name:
        return False
    receipt = await ctx.run("find", {"text": name, "k": 20}, stop_on_error=False)
    key = norm_label(name)
    tabs = [e for e in elements_of(receipt) if ("tab" in role_of(e) or str(e.get("type") or "") == "view_control")
            and norm_label(elem_label(e)).lstrip("*").startswith(key)]
    refs = {e["ref"] for e in tabs}
    if len(refs) != 1:
        return False
    await ctx.act({"op": "click", "ref": tabs[0]["ref"]})
    return True


async def found_exact(ctx: SkillContext, text: str, surface: str = "", kind: str = "item") -> list[dict[str, Any]]:
    """Elements whose label (or value) equals ``text`` on a surface, the typing echo of a text field excluded."""
    args: dict[str, Any] = {"text": text, "k": 20}
    if surface:
        args["surface"] = surface
    receipt = await ctx.run("find", args, stop_on_error=False)
    want = norm_label(text)
    out = []
    for e in elements_of(receipt):
        if kind == "item" and has(role_of(e), INPUT_ROLES):
            continue
        if norm_label(elem_label(e)) == want or norm_label(str(e.get("value") or "")) == want:
            out.append(e)
    return out


def same_text(a: str | None, b: str | None) -> bool:
    return a is not None and b is not None and flat(a) == flat(b)


def contains_text(hay: str | None, needle: str) -> bool:
    return hay is not None and flat(needle) in flat(hay)


def receipt_surface(ctx: SkillContext) -> str:
    return ctx.last.surface if ctx.last is not None else ""


def split_folders(destination: str) -> list[str]:
    return [p for p in re.split(r"[\\/]+|\s*>\s*", destination.strip()) if p]


async def listed(ctx: SkillContext, name: str, surface: str = "") -> bool:
    """The item is listed now: an exact find match, else a row of the window's main list (File Explorer rows may
    have no refs, and find's index can lag a listing)."""
    try:
        if await found_exact(ctx, name, surface):
            return True
    except SkillStop:
        pass
    cols = dict(getattr(ctx.state, "collections", {}) or {}) if ctx.state is not None else {}
    here = surface or (ctx.last.surface if ctx.last is not None else "")
    for handle, c in cols.items():
        if c.get("surface") not in ("", here) or str(c.get("name", "")).casefold() in ("navigation pane", "sidebar"):
            continue
        try:
            receipt = await ctx.run("read_rows", {"collection": handle}, stop_on_error=False)
        except SkillStop:
            continue
        rows = data_of(receipt).get("rows") or []
        cells = [str(c) for row in rows for c in (row if isinstance(row, list) else
                                                  (row.get("cells") or {}).values() if isinstance(row, dict) else [row])]
        if any(norm_label(c if isinstance(c, str) else str(c)) == norm_label(name) for c in cells):
            return True
    return False


def transfer_verified(receipt: Receipt | None, name: str) -> bool:
    """A Windows copy_files/move_files receipt lists the names its destination listing verified (in data.result or
    in the step itself)."""
    data = data_of(receipt)
    result = data.get("result")
    if isinstance(result, dict) and name in (result.get("verified") or []):
        return True
    steps = data.get("steps") or []
    return any(isinstance(st, dict) and st.get("status") != "failed" and name in (st.get("verified") or [])
               for st in steps)


def relative_folders(ctx: SkillContext, destination: str) -> list[str]:
    """The destination's folders below the folder the window shows now. A full path is cut after the current
    folder's name; a full path that does not pass through it cannot be reached from here (final SkillStop)."""
    parts = split_folders(destination)
    here = str(getattr(ctx.state, "current_folder", "") or "") if ctx.state is not None else ""
    here_name = split_folders(here)[-1] if here else ""
    absolute = bool(re.match(r"^(?:[A-Za-z]:|[\\/]|~)", destination.strip()))
    if here_name:
        idx = [i for i, p in enumerate(parts) if p.casefold() == here_name.casefold()]
        if idx:
            return parts[idx[-1] + 1:]
    if absolute and here:
        # a path that skips the open folder ("...\\wpf\\reports\\x" for "...\\wpf\\task\\reports\\x") is taken below
        # it only when its first folder after the shared part is listed here
        hp, n = split_folders(here), 0
        while n < min(len(hp), len(parts)) and hp[n].casefold() == parts[n].casefold():
            n += 1
        rest = parts[n:]
        shown = {str(getattr(e, "name", "") or "").casefold() for e in (getattr(ctx.state, "elements", {}) or {}).values()}
        if n and rest and rest[0].casefold() in shown:
            ctx.notes.append(f"{destination!r} read as {'/'.join(rest)} below the open folder")
            return rest
    if absolute:
        raise SkillStop("unreachable", f"{destination!r} is not below the open folder {here or '(unknown)'}; give the "
                        "folders below the open one (like reports/2025/May)", final=True)
    return parts


async def named_file_check(ctx: SkillContext, path: str) -> tuple[bool | None, str]:
    name = re.split(r"[\\/]", path.strip().rstrip("/\\"))[-1]
    where = ""
    for attempt in range(2):  # a window title can lag the open by a moment
        if attempt:
            await asyncio.sleep(max(ctx.settle_wait, 0.5) if ctx.settle_wait else 0)
        snap = await ctx.run("snapshot", {}, stop_on_error=False)
        data = data_of(snap)
        surf = data.get("surface") if isinstance(data.get("surface"), dict) else {}
        title = str(surf.get("title") or data.get("title") or "")
        doc = str(surf.get("document") or data.get("document") or "")
        where = f"window title {title!r}" + (f", document {doc}" if doc else "")
        if names_file(title, doc, path):
            return True, f"{where} names {name}"
    return False, f"{where} does not name {name}"




SEARCH_TARGET = re.compile(r"^\s*(?:the\s+)?(?:window'?s?\s+)?search(?:\s+(?:field|box|bar))?\s*$", re.I)


async def search_field(ctx: SkillContext) -> dict[str, Any] | None:
    """The window's search field; a toolbar Search button that reveals it is clicked first (Finder). None: the
    revealed field has focus and takes ref-less typing."""
    try:
        return await ctx.resolve("Search", "field")
    except SkillStop:
        button = await ctx.resolve("Search", "control")
        opened = await ctx.act({"op": "click", "ref": button["ref"]})
        # only an input labelled as the search field: the click also adds toolbar controls ("more toolbar items",
        # a combo box) that take no typing; else the revealed field has the focus and takes ref-less typing
        inputs = [e for e in elements_of(opened) if has(role_of(e), INPUT_ROLES) and re.search(r"(?i)search", elem_label(e) or "")]
        return inputs[0] if inputs else None


def asked(receipt: Any) -> str:
    """Evidence for an act whose receipt shows an unanswered confirmation: the command has not taken effect yet."""
    q = confirm_open(receipt)
    return (f"a confirmation is open and unanswered: {q!r}; the command takes effect only after it is answered "
            "(press_buttons with the answer the goal wants, or Cancel)") if q else ""
