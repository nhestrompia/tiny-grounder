"""Planner-run macros: parameterized sequences of existing tiny-grounder calls, offered to the model as extra tools.

A macro is a sub-procedure that Haiku's successful native runs repeat across task families (docs/planner-gap-analysis.md,
Q4): save, save as through the file panel, open through the file panel, menu by path, inline rename, copy then paste,
replace or append text, context menu then pick, click buttons by label, read rows then answer, and on Windows the
find/replace dialog, replace_text and copying into a nested folder. Each one expands into ordinary tiny-grounder
calls (mostly one batched ``act``), follows tiny-grounder's server conventions (grounder_tool/server/mcp_app.py), and
hands the real receipts back to the model. Nothing here talks to the server directly: the session runs each call.

Macros carry no task knowledge: every value comes from the model's arguments or from the receipts.
"""
from __future__ import annotations

import asyncio
import json
import posixpath
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..client import Receipt

MAC, WINDOWS, WEB = "macos", "windows", "web"
DESKTOP = frozenset({MAC, WINDOWS})


class MacroStop(Exception):
    """A macro step failed; the receipts so far go back to the model."""


def covered_first_click(receipt: Receipt, actions: list[dict[str, Any]]) -> bool:
    """The batch stopped at step 0, a click, because another window covers the target (nothing was dispatched)."""
    if receipt.ok or receipt.error_code != "invalid_bounds" or not actions or actions[0].get("op") != "click":
        return False
    data = receipt.data if isinstance(receipt.data, dict) else {}
    if data.get("stopped_at") not in (0, None):
        return False
    details = [receipt.error_detail] + [str((e.get("error") or e).get("detail", "")) for e in receipt.step_errors
                                        if isinstance(e, dict)]
    details += [str((st.get("error") or {}).get("detail", "")) for st in data.get("steps") or [] if isinstance(st, dict)]
    return any("covered by" in d for d in details)


@dataclass
class MacroContext:
    """What a macro sees: the platform, the latest receipt and a ``call`` that runs one tiny-grounder call."""

    platform: str  # macos | windows | web
    call: Callable[[str, dict[str, Any]], Awaitable[Receipt]]
    last: Receipt | None = None
    notes: list[str] = field(default_factory=list)
    memo: dict[str, Any] = field(default_factory=dict)  # what a run saw before acting, for its postcondition check
    cover_wait: float = 5.0  # seconds to let a covering notification banner go before one retry
    settle_wait: float = 0.0  # seconds a check waits before re-reading a listing that may lag (session: 2 s)

    @property
    def mod(self) -> str:
        return "CMD" if self.platform == MAC else "CTRL"

    async def run(self, tool: str, args: dict[str, Any], *, stop_on_error: bool = True) -> Receipt:
        receipt = await self.call(tool, args)
        if receipt.surface or self.last is None:
            self.last = receipt
        if stop_on_error and not receipt.ok:
            raise MacroStop(receipt.error_code or "error")
        return receipt

    async def act(self, *steps: dict[str, Any], stop_on_error: bool = True) -> Receipt:
        args = {"actions": [dict(s) for s in steps]}
        receipt = await self.run("act", args, stop_on_error=False)
        if covered_first_click(receipt, args["actions"]):
            # a transient window (a notification banner) covered the first click target, so nothing ran yet;
            # banners leave on their own, so wait once and rerun the batch
            self.notes.append("the target was covered by another window; waited and retried once")
            await asyncio.sleep(self.cover_wait)
            receipt = await self.run("act", args, stop_on_error=False)
        if stop_on_error and not receipt.ok:
            raise MacroStop(receipt.error_code or "error")
        return receipt

    async def elements(self, refresh: bool = False) -> list[dict[str, Any]]:
        """Labelled elements of the latest receipt; a snapshot when there are none (or ``refresh``)."""
        found = [] if refresh or self.last is None else elements_of(self.last)
        if not found:
            await self.run("snapshot", {})
            found = elements_of(self.last) if self.last else []
        return found


@dataclass(frozen=True)
class Macro:
    name: str
    description: str
    properties: dict[str, Any]
    required: tuple[str, ...]
    platforms: frozenset[str]
    run: Callable[[MacroContext, dict[str, Any]], Awaitable[None]]

    def openai(self) -> dict[str, Any]:
        schema = {"type": "object", "properties": self.properties, "required": list(self.required)}
        return {"type": "function", "function": {"name": self.name, "description": self.description, "parameters": schema}}

    def check(self, args: dict[str, Any]) -> str:
        """An error message for missing or mistyped arguments, else ''."""
        missing = [k for k in self.required if args.get(k) in (None, "", [])]
        if missing:
            return f"{self.name} needs {', '.join(missing)}"
        for key, value in args.items():
            spec = self.properties.get(key)
            if spec is None:
                return f"{self.name} has no argument {key!r}; it takes {', '.join(self.properties)}"
            want = spec.get("type")
            if want == "string" and not isinstance(value, str):
                return f"{self.name}.{key} must be a string"
            if want == "array" and not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
                return f"{self.name}.{key} must be a list of strings"
            if want == "boolean" and not isinstance(value, bool):
                return f"{self.name}.{key} must be true or false"
        return ""


# ---------------------------------------------------------------- receipt helpers


def elements_of(receipt: Receipt) -> list[dict[str, Any]]:
    """Every dict in the receipt payload that has a ref and a label, in document order."""
    out: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            ref, label = node.get("ref"), node.get("label", node.get("name", node.get("text")))
            if isinstance(ref, str) and ref != "-" and isinstance(label, str):
                out.append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(receipt.payload)
    return out


def elem_label(e: dict[str, Any]) -> str:
    """An element's visible name: receipts use label (or name); find matches use text."""
    for key in ("label", "name", "text"):
        if isinstance(e.get(key), str) and e[key]:
            return e[key]
    return ""


def norm_label(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").replace("…", "").replace("...", "")).strip().casefold()


def pick(elements: list[dict[str, Any]], label: str, roles: tuple[str, ...] = ()) -> dict[str, Any] | None:
    """The element whose label equals ``label`` (ignoring case, spacing and a trailing ellipsis); else the first
    whose label starts with it. ``roles`` narrows by role substring when given."""
    want = norm_label(label)
    pool = [e for e in elements if not roles or any(r in str(e.get("role", "")).casefold() for r in roles)]
    for exact in (True, False):
        for e in pool:
            have = norm_label(elem_label(e))
            if (have == want) if exact else (want and have.startswith(want)):
                return e
    # last, the one element that names it as a whole word ('Add “Orange” label' for "Orange")
    word = re.compile(r"(?<!\w)" + re.escape(want) + r"(?!\w)") if want else None
    hits = {e.get("ref"): e for e in pool if word and word.search(norm_label(elem_label(e)))}
    return next(iter(hits.values())) if len(hits) == 1 else None


def text_fields(elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in elements if any(r in str(e.get("role", "")).casefold() for r in ("text field", "textfield", "textbox", "edit", "combo"))]


def ellipsis_variants(path: list[str]) -> list[list[str]]:
    """The menu path, then its last item with "…" and with "..." swapped or added (tiny-grounder needs the exact label)."""
    last = path[-1]
    stem = last.rstrip(".…").rstrip()
    out = [path]
    for variant in (stem + "…", stem + "...", stem):
        candidate = path[:-1] + [variant]
        if candidate not in out:
            out.append(candidate)
    return out


def open_destination(target: str) -> Any:
    """``open`` takes an app name or an exact window target (``App::Window``)."""
    return target if "::" in target else {"app": target}


# ---------------------------------------------------------------- the macros


async def m_save(ctx: MacroContext, a: dict[str, Any]) -> None:
    await ctx.act({"op": "key", "chord": f"{ctx.mod}+S"})


async def _open_panel(ctx: MacroContext, menu: list[str] | None, chord: str) -> None:
    if menu:
        await _menu(ctx, menu)
    else:
        await ctx.act({"op": "key", "chord": chord})


async def m_save_as(ctx: MacroContext, a: dict[str, Any]) -> None:
    path = a["path"].strip()
    if ctx.platform == WINDOWS:
        # Windows file dialogs take a full path (or subpath) straight in the focused filename field.
        await _open_panel(ctx, a.get("menu"), "CTRL+SHIFT+S")
        await ctx.act({"op": "type", "text": path, "replace": True}, {"op": "key", "chord": "ENTER"})
        return
    folder, name = posixpath.split(path.rstrip("/"))
    if a.get("menu"):
        await _menu(ctx, a["menu"])
    else:
        # TextEdit-style apps bind CMD+SHIFT+S to Duplicate; File > Save As… is the panel, CMD+S for an untitled one
        try:
            await _menu(ctx, ["File", "Save As…"])
        except MacroStop:
            await ctx.act({"op": "key", "chord": "CMD+S"})
    if folder:
        # the macOS file-panel convention: CMD+SHIFT+G, then ref-less type of the folder with submit
        await ctx.act({"op": "key", "chord": "CMD+SHIFT+G"}, {"op": "type", "text": folder + "/", "replace": True, "submit": True})
    focused = focus_node(ctx.last)  # after Go to, focus returns to the panel's name field
    els = await ctx.elements(refresh=True)
    fields = text_fields(els)
    field_ = (pick(fields, "Save As") or pick(fields, "Export As") or pick(fields, "Name")
              or next((e for e in fields if focused and node_of(e["ref"]) == focused), None))
    steps: list[dict[str, Any]] = []
    if name and field_ is None:
        # never guess a field: the first text field can be the document itself
        ctx.notes.append("the panel's name field was not found; type the file name into it, then click Save")
        raise MacroStop("not_found")
    if name and norm_label(field_.get("value", "")) != norm_label(name):
        steps.append({"op": "type", "ref": field_["ref"], "text": name, "replace": True})
    commit = pick(els, a.get("button") or "Save", ("button",)) or pick(els, "Export", ("button",))
    steps.append({"op": "click", "ref": commit["ref"]} if commit else {"op": "key", "chord": "RETURN"})
    await ctx.act(*steps)


def node_of(ref: str) -> str:
    """The node part of a desktop ref (ax-app:r4:ax127 -> ax127); it survives revision bumps."""
    return ref.rsplit(":", 1)[-1] if isinstance(ref, str) else ""


def focus_node(receipt: Receipt | None) -> str:
    data = receipt.data if receipt is not None and isinstance(receipt.data, dict) else {}
    focus = data.get("focus") if isinstance(data.get("focus"), dict) else {}
    return node_of(focus.get("ref", "")) if focus else ""


async def m_open_file(ctx: MacroContext, a: dict[str, Any]) -> None:
    path = a["path"].strip()
    if ctx.platform == WINDOWS:
        await _open_panel(ctx, a.get("menu"), "CTRL+O")
        await ctx.act({"op": "type", "text": path, "replace": True}, {"op": "key", "chord": "ENTER"})
        return
    await _open_panel(ctx, a.get("menu"), "CMD+O")
    await ctx.act({"op": "key", "chord": "CMD+SHIFT+G"}, {"op": "type", "text": path, "replace": True, "submit": True})
    els = await ctx.elements(refresh=True)
    commit = pick(els, a.get("button") or "Open", ("button",))
    await ctx.act({"op": "click", "ref": commit["ref"]} if commit else {"op": "key", "chord": "RETURN"})


async def _menu(ctx: MacroContext, path: list[str]) -> Receipt:
    last: Receipt | None = None
    for candidate in ellipsis_variants(list(path)):
        last = await ctx.act({"op": "menu", "path": candidate}, stop_on_error=False)
        if last.ok:
            if candidate != path:
                ctx.notes.append(f"menu item matched as {' > '.join(candidate)}")
            return last
        if last.error_code not in ("not_found", "unknown_control", "invalid_argument"):
            break
    raise MacroStop(last.error_code if last else "error")


async def m_menu(ctx: MacroContext, a: dict[str, Any]) -> None:
    await _menu(ctx, a["path"])


def label_of(ctx: MacroContext, ref: str) -> str:
    """The label (or value) the latest receipt gives a ref, matched by node so a revision bump does not matter."""
    if ctx.last is None:
        return ""
    for e in elements_of(ctx.last):
        if e.get("ref") == ref or (node_of(e.get("ref", "")) == node_of(ref) and node_of(ref)):
            return str(elem_label(e) or e.get("value") or "")
    return ""


async def m_rename(ctx: MacroContext, a: dict[str, Any]) -> None:
    ctx.memo["old"] = label_of(ctx, a["ref"])
    if ctx.platform == WINDOWS:
        await ctx.act({"op": "rename", "ref": a["ref"], "name": a["name"]})
    else:  # inline rename: type the item ref with submit; never click+Enter first
        await ctx.act({"op": "type", "ref": a["ref"], "text": a["name"], "replace": True, "submit": True})


async def m_copy_paste(ctx: MacroContext, a: dict[str, Any]) -> None:
    whole = a.get("select_all", True)
    m = ctx.mod
    source = a.get("source_ref")
    if source:
        hit = next((e for e in (elements_of(ctx.last) if ctx.last else []) if node_of(e.get("ref", "")) == node_of(source)), None)
        if hit:
            ctx.memo["source_text"] = str(hit.get("value") or "") if whole else str(hit.get("label") or "")
    steps: list[dict[str, Any]] = []
    if source:
        steps.append({"op": "focus" if whole else "click", "ref": source})
    if whole:
        steps.append({"op": "key", "chord": f"{m}+A"})
    steps.append({"op": "key", "chord": f"{m}+C"})
    await ctx.act(*steps)
    if a.get("target_app"):
        await ctx.run("open", {"destination": open_destination(a["target_app"])})
    if a.get("new_item"):
        await ctx.act({"op": "key", "chord": f"{m}+N"})
    paste: list[dict[str, Any]] = []
    if a.get("target_ref"):
        paste.append({"op": "focus", "ref": a["target_ref"]})
    elif a.get("new_item") or a.get("target_app"):
        # the new or switched-to window's editor: take the first text area the receipt offers
        area = next((e for e in await ctx.elements(refresh=True)
                     if any(r in str(e.get("role", "")).casefold() for r in ("text area", "textarea", "document", "edit"))), None)
        if area:
            paste.append({"op": "focus", "ref": area["ref"]})
    paste.append({"op": "key", "chord": f"{m}+V"})
    await ctx.act(*paste)


async def m_replace_text(ctx: MacroContext, a: dict[str, Any]) -> None:
    ctx.memo["typed"] = await ctx.act({"op": "type", "ref": a["ref"], "text": a["text"], "replace": True})
    if a.get("save"):
        await m_save(ctx, {})


async def m_append_text(ctx: MacroContext, a: dict[str, Any]) -> None:
    text = ("\n" + a["text"]) if a.get("new_line") else a["text"]
    end = "CMD+DOWN" if ctx.platform == MAC else "CTRL+END"
    # move the caret to the end, then insert there: replace=false never wipes the existing text
    ctx.memo["typed"] = await ctx.act({"op": "focus", "ref": a["ref"]}, {"op": "key", "chord": end},
                                      {"op": "type", "ref": a["ref"], "text": text, "replace": False})
    if a.get("save"):
        await m_save(ctx, {})


async def m_context_menu(ctx: MacroContext, a: dict[str, Any]) -> None:
    item, option = a["item"], a.get("option")
    if ctx.platform == WINDOWS and not option:
        first = await ctx.act({"op": "context_menu", "ref": a["ref"], "path": [item]}, stop_on_error=False)
        if first.ok:
            return
    await ctx.act({"op": "context_menu", "ref": a["ref"]})
    els = await ctx.elements()
    hit = pick(els, item) or pick(await ctx.elements(refresh=True), item)
    if hit is None:
        ctx.notes.append(f"no menu item labelled {item!r} in the open context menu; pick one of the listed refs")
        raise MacroStop("not_found")
    if option:  # a row property: select_option on the submenu ref with the exact option
        await ctx.act({"op": "select_option", "ref": hit["ref"], "values": [option]})
    elif any(r in str(hit.get("role", "")).casefold() for r in ("radio", "checkbox")):
        # Finder's tag circles are radio items ('Add “Orange” label'): they take set_checked, not a click
        ctx.memo["checked_label"] = elem_label(hit)
        done = await ctx.act({"op": "set_checked", "ref": hit["ref"], "checked": True})
        backs = list(done.readback) + [((done.data or {}) if isinstance(done.data, dict) else {}).get("readback") or {}]
        ctx.memo["checked_readback"] = any(isinstance(b, dict) and b.get("checked") is True for b in backs)
    else:
        await ctx.act({"op": "click", "ref": hit["ref"]})


async def m_click_labels(ctx: MacroContext, a: dict[str, Any]) -> None:
    labels = list(a["labels"])
    els = await ctx.elements()
    refs: list[str] = []
    for label in labels:
        hit = pick(els, label, ("button",)) or pick(els, label)
        if hit is None:
            els = await ctx.elements(refresh=True)
            hit = pick(els, label, ("button",)) or pick(els, label)
        if hit is None:
            ctx.notes.append(f"no control labelled {label!r}")
            raise MacroStop("not_found")
        refs.append(hit["ref"])
    for start in range(0, len(refs), 16):
        await ctx.act(*({"op": "click", "ref": r} for r in refs[start:start + 16]))


async def m_read_rows_answer(ctx: MacroContext, a: dict[str, Any]) -> None:
    args: dict[str, Any] = {"collection": a["collection"]}
    if a.get("count"):
        args["measures"] = "count"
    await ctx.run("read_rows", args)
    ctx.notes.append('if these rows answer the goal, call done now with result={"answered": <value>} '
                     '(or {"not_found": "..."} when nothing matches)')


async def m_find_replace_all(ctx: MacroContext, a: dict[str, Any]) -> None:
    """The editor's Find/Replace dialog (CTRL+H): fill both fields, Replace All, close, save."""
    await ctx.act({"op": "key", "chord": "CTRL+H"})
    els = await ctx.elements(refresh=True)
    fields = text_fields(els)
    find_f = pick(fields, "Find what") or pick(fields, "Find") or (fields[0] if fields else None)
    repl_f = pick(fields, "Replace with") or pick(fields, "Replace") or (fields[1] if len(fields) > 1 else None)
    button = pick(els, "Replace All", ("button",)) or pick(els, "Replace all")
    if not (find_f and repl_f and button):
        ctx.notes.append("the Replace dialog's fields or its Replace All button were not found; use the listed refs")
        raise MacroStop("not_found")
    await ctx.act({"op": "type", "ref": find_f["ref"], "text": a["find"], "replace": True},
                  {"op": "type", "ref": repl_f["ref"], "text": a["replace"], "replace": True},
                  {"op": "click", "ref": button["ref"]})
    steps = [{"op": "key", "chord": "ESCAPE"}]
    if a.get("save", True):
        steps.append({"op": "key", "chord": "CTRL+S"})
    await ctx.act(*steps)


async def m_replace_in_text(ctx: MacroContext, a: dict[str, Any]) -> None:
    step: dict[str, Any] = {"op": "replace_text", "text": a["text"]}
    if a.get("ref"):
        step["ref"] = a["ref"]
    if a.get("find"):
        step["find"] = a["find"]
    steps = [step]
    if a.get("save"):
        steps.append({"op": "key", "chord": "CTRL+S"})
    await ctx.act(*steps)


async def m_copy_into_folder(ctx: MacroContext, a: dict[str, Any]) -> None:
    """Explorer: copy a file, open each folder of the destination in turn, paste. copy_files takes only one level."""
    ctx.memo["file"] = label_of(ctx, a["ref"])
    await ctx.act({"op": "click", "ref": a["ref"]}, {"op": "key", "chord": "CTRL+C"})
    for folder in a["folders"]:
        hit = pick(await ctx.elements(), folder) or pick(await ctx.elements(refresh=True), folder)
        if hit is None:
            ctx.notes.append(f"no folder labelled {folder!r} here")
            raise MacroStop("not_found")
        await ctx.act({"op": "click", "ref": hit["ref"]}, {"op": "key", "chord": "ENTER"})
    await ctx.act({"op": "key", "chord": "CTRL+V"})


async def m_move_item(ctx: MacroContext, a: dict[str, Any]) -> None:
    """Move a listed file to another window. Finder has no cut for files: copy, then CMD+OPTION+V moves it."""
    ctx.memo["file"] = label_of(ctx, a["ref"])
    ctx.memo["source_surface"] = ctx.last.surface if ctx.last else ""
    await ctx.act({"op": "click", "ref": a["ref"]}, {"op": "key", "chord": f"{ctx.mod}+{'C' if ctx.platform == MAC else 'X'}"})
    await ctx.run("open", {"destination": open_destination(a["target_window"])})
    ctx.memo["target_surface"] = ctx.last.surface if ctx.last else ""
    await ctx.act({"op": "key", "chord": "CMD+OPTION+V" if ctx.platform == MAC else "CTRL+V"})


async def m_trash_item(ctx: MacroContext, a: dict[str, Any]) -> None:
    ctx.memo["file"] = label_of(ctx, a["ref"])
    await ctx.act({"op": "click", "ref": a["ref"]}, {"op": "key", "chord": "CMD+DELETE" if ctx.platform == MAC else "DELETE"})


async def m_tag_item(ctx: MacroContext, a: dict[str, Any]) -> None:
    """Finder: the row context menu lists the colour tags as items; choosing one applies it."""
    ctx.memo["file"] = label_of(ctx, a["ref"])
    await m_context_menu(ctx, {"ref": a["ref"], "item": a["tag"]})


PALETTE_HINTS = ("similar commands", "recently used", "other commands", "commonly used")


def matches_command(label: str, command: str) -> bool:
    """A palette entry names the command: equal, or the command followed by the entry's extra hint text."""
    have, want = norm_label(label), norm_label(command)
    for hint in PALETTE_HINTS:  # VS Code glues a group hint to the entry label with no space
        if have.endswith(hint):
            have = have[: -len(hint)].rstrip()
            break
    return bool(want) and (have == want or (have.startswith(want) and not have[len(want):len(want) + 1].isalnum()))


def palette_field(receipt: Receipt | None) -> dict[str, Any] | None:
    if receipt is None:
        return None
    return next((e for e in text_fields(elements_of(receipt)) if "command" in norm_label(elem_label(e))), None)


async def m_command_palette(ctx: MacroContext, a: dict[str, Any]) -> None:
    """Editors with a command palette (VS Code and other Electron apps): open it, type the command on the palette's
    own field (e.g. "Type the name of a command to run"), then RETURN. ESCAPE first drops a sign-in or welcome view
    that holds the focus; if the field is not the focus, find it by "command"."""
    field_ = None
    for _ in range(2):
        await ctx.act({"op": "key", "chord": "ESCAPE"}, {"op": "key", "chord": f"{ctx.mod}+SHIFT+P"})
        field_ = palette_field(ctx.last)
        if field_ is None:
            hits = await ctx.run("find", {"text": "command"}, stop_on_error=False)
            field_ = palette_field(hits) if hits.ok else None
        if field_ is not None:
            break
    if field_ is None:
        ctx.notes.append("the command palette field did not open; snapshot and type on its ref")
        raise MacroStop("not_found")
    command = a["command"].lstrip(">").strip()
    typed = await ctx.act({"op": "type", "ref": field_["ref"], "text": ">" + command, "replace": True})
    # RETURN runs the highlighted entry, which is the closest match and not always the command asked for
    focus = ((typed.data or {}) if isinstance(typed.data, dict) else {}).get("focus") or {}
    if matches_command(elem_label(focus), command):
        await ctx.act({"op": "key", "chord": "RETURN"})
        return
    items = [e for e in elements_of(typed) if e.get("ref") != field_["ref"] and "tab" not in str(e.get("role", ""))]
    hit = next((e for e in items if matches_command(elem_label(e), command)), None)
    if hit is None:
        shown = [elem_label(focus)] if focus else []
        ctx.notes.append(f"the palette shows no command named {command!r}; top entry: {shown[0]!r}" if shown else
                         f"the palette shows no command named {command!r}; use the command's exact name")
        raise MacroStop("not_found")
    await ctx.act({"op": "click", "ref": hit["ref"]})


S = {"type": "string"}
B = {"type": "boolean"}
L = {"type": "array", "items": {"type": "string"}}


def _p(desc: str, base: dict[str, Any]) -> dict[str, Any]:
    return {**base, "description": desc}


MACROS: tuple[Macro, ...] = (
    Macro("save_file", "Save the frontmost document with the save shortcut.", {}, (), DESKTOP, m_save),
    Macro("save_as", "Save the document under a new path through the Save panel (or the panel a menu path opens).",
          {"path": _p("complete destination path including the file name", S),
           "menu": _p("optional menu path that opens the panel, e.g. [\"File\", \"Export…\"]", L),
           "button": _p("optional commit button label (default Save)", S)}, ("path",), DESKTOP, m_save_as),
    Macro("open_file", "Open a file through the app's Open panel by its complete path.",
          {"path": _p("complete path of the file", S), "menu": _p("optional menu path that opens the panel", L),
           "button": _p("optional commit button label (default Open)", S)}, ("path",), DESKTOP, m_open_file),
    Macro("menu_path", "Choose a menu-bar item by its path; a trailing ellipsis is matched for you.",
          {"path": _p("menu path from the menu-bar title, e.g. [\"Format\", \"Make Plain Text\"]", L)}, ("path",),
          DESKTOP, m_menu),
    Macro("rename_item", "Rename a listed item (file, collection, row) in place to an exact new name.",
          {"ref": _p("the item's ref", S), "name": _p("exact new name", S)}, ("ref", "name"), DESKTOP, m_rename),
    Macro("copy_paste", "Copy from a source (a text area or a selected item) and paste into a target, switching app if needed.",
          {"source_ref": _p("ref to copy from; omit to copy the current selection", S),
           "select_all": _p("copy the whole content of source_ref (default true); false copies just the clicked item", B),
           "target_app": _p("app name or exact window target to paste into; omit for the same window", S),
           "new_item": _p("create a new document/note with the New shortcut before pasting", B),
           "target_ref": _p("ref to paste into, if already known", S)}, (), DESKTOP, m_copy_paste),
    Macro("replace_all_text", "Replace the whole content of a text field or document with exact text.",
          {"ref": _p("the field or text area ref", S), "text": _p("exact new content", S),
           "save": _p("save afterwards", B)}, ("ref", "text"), DESKTOP, m_replace_text),
    Macro("append_text", "Add text at the end of a document or note without touching the existing text.",
          {"ref": _p("the text area ref", S), "text": _p("exact text to add", S),
           "new_line": _p("start the text on a new line", B), "save": _p("save afterwards", B)},
          ("ref", "text"), DESKTOP, m_append_text),
    Macro("context_menu_pick", "Open a row's context menu and choose an item, or set a row property through a submenu.",
          {"ref": _p("the row or item ref", S), "item": _p("menu item label, e.g. Duplicate or Priority", S),
           "option": _p("for a submenu property, the exact option to set", S)}, ("ref", "item"), DESKTOP, m_context_menu),
    Macro("click_labels", "Click buttons by their labels, in order, in one batch (keypads, toolbars).",
          {"labels": _p("button labels in click order, e.g. [\"1\", \"Add\", \"2\", \"Equals\"]", L)}, ("labels",),
          DESKTOP, m_click_labels),
    Macro("read_rows_answer", "Read a listed collection's rows (or just count them) to answer the goal; filter with read_rows where.",
          {"collection": _p("collection name or id from the receipt", S),
           "count": _p("return the row count instead of rows", B)},
          ("collection",), frozenset({MAC, WINDOWS, WEB}), m_read_rows_answer),
    Macro("move_item", "Move a listed file into another open window (not a copy: it leaves the source).",
          {"ref": _p("the file's ref", S), "target_window": _p("exact target window, e.g. Finder::<title>", S)},
          ("ref", "target_window"), DESKTOP, m_move_item),
    Macro("trash_item", "Move a listed file to the Trash (Recycle Bin).", {"ref": _p("the file's ref", S)}, ("ref",),
          DESKTOP, m_trash_item),
    Macro("tag_item", "Apply a colour tag to a listed file in Finder.",
          {"ref": _p("the file's ref", S), "tag": _p("tag name, e.g. Red or Orange", S)}, ("ref", "tag"),
          frozenset({MAC}), m_tag_item),
    Macro("command_palette", "Run a command from an editor's command palette (VS Code and similar).",
          {"command": _p("the command's name as the palette lists it", S),
           "expect": _p("text that shows once it ran, e.g. the tab or panel title", S)}, ("command",), DESKTOP,
          m_command_palette),
    Macro("find_replace_all", "Replace every occurrence of a word in the open editor through its Replace dialog, then save.",
          {"find": _p("text to find", S), "replace": _p("replacement text", S), "save": _p("save afterwards (default true)", B)},
          ("find", "replace"), frozenset({WINDOWS}), m_find_replace_all),
    Macro("replace_in_text", "Rewrite exact text in an editor (one line, or the whole text when find is omitted).",
          {"text": _p("the new text", S), "find": _p("exact existing text to replace; omit to rewrite everything", S),
           "ref": _p("editor ref", S), "save": _p("save afterwards", B)}, ("text",), frozenset({WINDOWS}), m_replace_in_text),
    Macro("copy_into_folder", "Copy a listed file into a nested folder: opens each folder in turn, then pastes.",
          {"ref": _p("the file's ref", S), "folders": _p("folder names from here down, e.g. [\"a\", \"b\"]", L)},
          ("ref", "folders"), frozenset({WINDOWS}), m_copy_into_folder),
)
BY_NAME = {m.name: m for m in MACROS}


def macros_for(platform: str, desktop_os: str = "") -> list[Macro]:
    key = WEB if platform == "web" else (WINDOWS if desktop_os == "windows" else MAC)
    return [m for m in MACROS if key in m.platforms]


def platform_key(platform: str, desktop_os: str = "") -> str:
    return WEB if platform == "web" else (WINDOWS if desktop_os == "windows" else MAC)


def _brief(text: str, chars: int) -> str:
    flat = re.sub(r"\s+", " ", text or "").strip()
    return flat if len(flat) <= chars else flat[:chars] + " …[earlier receipt of this macro, cut by the planner]"


def describe_result(name: str, receipts: list[tuple[str, dict[str, Any], Receipt]], notes: list[str], error: str,
                    early_chars: int = 600, verified: bool | None = None, evidence: str = "") -> str:
    """The reply to the model: each expanded call with its real receipt (the last one in full, earlier ones cut to
    ``early_chars``: their refs are stale after the later steps anyway), then the planner's notes."""
    head = f"macro {name}: {len(receipts)} call(s)" + (f", stopped at an error ({error})" if error else ", all ok")
    parts = [head]
    for i, (tool, args, receipt) in enumerate(receipts, 1):
        text = receipt.text if i == len(receipts) else _brief(receipt.text, early_chars)
        parts.append(f"[{i}] {tool} {json.dumps(args, ensure_ascii=False)}\n{text}")
    if not error and evidence:
        parts.append(f"verified: {'true' if verified else 'false'} - {evidence}")
    parts.extend(f"note: {n}" for n in notes)
    return "\n".join(parts)
