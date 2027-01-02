"""An in-process fake desktop for the skill tests: one window with listed items, fields, toggles, an editor and
other windows, answering snapshot/find/act/open/read_rows with tiny-grounder's receipt shapes.

Quirks it keeps from the real servers: find matches carry the same ref twice (a navigation and a row entry); a
search field echoes the typed text as a textbox match; macOS renames inline by typing on the item with submit,
Windows with the rename op; Finder has no file cut; the title marks unsaved changes.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from grounder_planner.client import parse_receipt


@dataclass
class Window:
    title: str
    items: list[str] = field(default_factory=list)
    editor: str | None = None


@dataclass
class MiniDesktop:
    platform: str = "macos"  # macos | windows | web
    items: list[str] = field(default_factory=list)
    fields: dict[str, str] = field(default_factory=dict)
    toggles: dict[str, bool] = field(default_factory=dict)
    popups: dict[str, str] = field(default_factory=dict)
    sliders: dict[str, float] = field(default_factory=dict)
    buttons: list[str] = field(default_factory=list)
    editor: str | None = None
    title: str = "work"
    edited: bool = False
    menus: list[list[str]] = field(default_factory=list)  # menu paths that exist
    windows: dict[str, Window] = field(default_factory=dict)  # other open windows (by title)
    inline_rename: bool = True  # the Mac's inline rename works
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    revision: int = 1
    selected: str = ""
    clipboard: Any = None
    pressed: list[str] = field(default_factory=list)
    pending_name: bool = False  # after Add/New the new item's name takes a ref-less type
    menu_open: str = ""  # the item whose context menu is open
    no_find: bool = False
    texts: list[str] = field(default_factory=list)  # static texts (an alert's message)

    # ------------------------------------------------------------ helpers

    @property
    def surface(self) -> str:
        if self.platform == "web":
            return "web-1"
        return ("ax-finder" if self.platform == "macos" else "uia-1") + ("" if self.title == "work" else f"-{self.title}")

    def surface_of(self, title: str) -> str:
        if self.platform == "web":
            return "web-1"
        return ("ax-finder" if self.platform == "macos" else "uia-1") + ("" if title == "work" else f"-{title}")

    def ref(self, kind: str, i: int) -> str:
        if self.platform == "windows":
            return f"u01:{kind}{i}"
        return f"{self.surface}:r{self.revision}:{kind}{i}"

    def elements(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for i, name in enumerate(self.items):
            out.append({"ref": self.ref("i", i), "role": "row", "label": name, "selected": name == self.selected,
                        "operations": ["select", "type", "context_menu"]})
        for i, (label, value) in enumerate(self.fields.items()):
            out.append({"ref": self.ref("f", i), "role": "textbox", "label": label, "value": value})
        for i, label in enumerate(self.buttons):
            out.append({"ref": self.ref("b", i), "role": "button", "label": label})
        for i, (label, on) in enumerate(self.toggles.items()):
            out.append({"ref": self.ref("t", i), "role": "checkbox", "label": label, "checked": on})
        for i, (label, value) in enumerate(self.popups.items()):
            out.append({"ref": self.ref("p", i), "role": "popup button", "label": label, "value": value})
        for i, (label, value) in enumerate(self.sliders.items()):
            out.append({"ref": self.ref("s", i), "role": "slider", "label": label, "value": value})
        for i, label in enumerate(self.texts):
            out.append({"ref": self.ref("x", i), "role": "text", "label": label})
        if self.editor is not None:
            out.append({"ref": self.ref("e", 0), "role": "text area", "label": "Text editor", "value": self.editor})
        if self.menu_open:
            for i, label in enumerate(["Rename", "Duplicate", "Priority"]):
                out.append({"ref": self.ref("m", i), "role": "menuitem", "label": label})
        return out

    def by_ref(self, ref: str) -> dict[str, Any] | None:
        node = ref.rsplit(":", 1)[-1]
        return next((e for e in self.elements() if e["ref"].rsplit(":", 1)[-1] == node), None)

    def env(self, kind: str, data: dict[str, Any]) -> str:
        shown = ("*" if self.edited and self.platform == "windows" else "") + self.title + (" — Edited" if self.edited and self.platform == "macos" else "")
        base = {"surface": {"id": self.surface, "adapter": "ax", "title": shown}}
        apps = [{"app": "Finder", "target": "Finder", "windows": [self.title, *self.windows]}]
        if self.platform == "windows":
            base["windows"] = [{"surface": self.surface, "title": shown, "active": True}] + [
                {"surface": f"uia-{t}", "title": t} for t in self.windows]
        else:
            base["apps"] = apps
        return json.dumps({"surface": self.surface, "revision": self.revision, "kind": kind, "data": {**base, **data}})

    def err(self, code: str, detail: str = "") -> str:
        return json.dumps({"surface": self.surface, "revision": self.revision, "error": {"code": code, "detail": detail or code}})

    # ------------------------------------------------------------ tools

    async def __call__(self, tool: str, args: dict[str, Any]):
        self.calls.append((tool, json.loads(json.dumps(args))))
        return parse_receipt(tool, self.answer(tool, args))

    def answer(self, tool: str, args: dict[str, Any]) -> str:
        if tool == "snapshot":
            return self.env("snapshot", {"other_controls": self.elements()})
        if tool == "find":
            if self.no_find:
                return self.env("find", {"status": "absent", "matches": []})
            q = args["text"].casefold()
            hits = []
            other = next((w for t, w in self.windows.items() if args.get("surface") == self.surface_of(t)), None)
            if other is not None:
                rows = [{"type": "row", "text": n, "ref": f"{args['surface']}:r1:i{i}"} for i, n in enumerate(other.items)
                        if q in n.casefold()]
                return self.env("find", {"status": "ok" if rows else "absent", "matches": rows})
            for e in self.elements():
                if q in e["label"].casefold() or q in str(e.get("value", "")).casefold():
                    hit = {**e, "text": e["label"], "type": "row" if e["role"] == "row" else "control"}
                    hit.pop("label")
                    if e["role"] == "row":  # the same row also comes back as a navigation entry
                        hits.append({"type": "navigation", "text": e["label"], "ref": e["ref"], "selected": e["selected"]})
                    hits.append(hit)
            return self.env("find", {"status": "ok" if hits else "absent", "matches": hits[: args.get("k", 8)]})
        if tool == "read_rows":
            return self.env("read_rows", {"headers": ["name"], "rows": [[n] for n in self.items],
                                          "coverage": {"seen": len(self.items), "complete": True}})
        if tool == "open":
            dest = args.get("destination")
            title = dest.get("window", "").split("::")[-1] if isinstance(dest, dict) else str(dest).split("::")[-1]
            title = title.removeprefix("uia-")
            if isinstance(dest, dict) and dest.get("app") and not dest.get("window"):
                return self.env("open", {"status": "arrived"})
            if title in self.windows:
                other = self.windows.pop(title)
                self.windows[self.title] = Window(self.title, self.items, self.editor)
                self.title, self.items, self.editor = other.title, other.items, other.editor
                self.revision += 1
                return self.env("open", {"status": "arrived"})
            if title == self.title:
                return self.env("open", {"status": "arrived"})
            return self.err("open_failed", f"Unable to find {title}")
        if tool == "act":
            return self.act(args.get("actions") or [args.get("action")])
        if tool == "done":
            return json.dumps({"done": True})
        return self.err("unknown_tool")

    def act(self, steps: list[dict[str, Any]]) -> str:
        readback: dict[str, Any] | None = None
        changes: list[dict[str, Any]] = []
        out_steps: list[dict[str, Any]] = []
        for i, step in enumerate(steps):
            op, ref = step.get("op"), str(step.get("ref") or "")
            el = self.by_ref(ref) if ref else None
            if ref and el is None:
                return self.err("stale_ref", f"{ref} is gone")
            node = ref.rsplit(":", 1)[-1] if ref else ""
            if op == "type" and el is not None and el["role"] == "row":
                if self.platform == "macos" and self.inline_rename and step.get("submit"):
                    self.items[self.items.index(el["label"])] = step["text"]
                    changes.append({"type": "element_changed", "label": step["text"]})
            elif op == "rename" and el is not None:
                self.items[self.items.index(el["label"])] = step["name"]
                changes.append({"type": "element_changed", "label": step["name"]})
            elif op == "type" and el is not None and el["role"] == "textbox":
                label = el["label"]
                self.fields[label] = step["text"] if step.get("replace") else self.fields[label] + step["text"]
                readback = {"value": self.fields[label]}
            elif op == "type" and el is not None and el["role"] == "text area":
                self.editor = step["text"] if step.get("replace") else (self.editor or "") + step["text"]
                self.edited = True
                readback = {"value": self.editor}
            elif op == "type" and not ref:
                if self.pending_name:
                    self.items.append(step["text"])
                    self.pending_name = False
                    readback = {"value": step["text"]}
                elif self.menu_open == "rename":
                    self.items[self.items.index(self.selected)] = step["text"]
                    self.menu_open = ""
                elif self.editor is not None:
                    self.editor += step["text"]
                    self.edited = True
            elif op == "read_text":
                out_steps.append({"index": i, "op": "read_text", "text": self.editor or ""})
                continue
            elif op == "replace_text":
                if self.editor is None or step["find"] not in self.editor:
                    return self.err("not_found", "find text not in the document")
                self.editor = self.editor.replace(step["find"], step["text"], 1)
                self.edited = True
            elif op in ("click", "select", "focus") and el is not None:
                if el["role"] == "row":
                    self.selected = el["label"]
                    readback = {"selected": True, "value": el["label"]}
                elif el["role"] == "button":
                    self.pressed.append(el["label"])
                    if el["label"] in ("Add", "New", "+") or el["label"].startswith(("New ", "Add ")):
                        self.pending_name = True
                    changes.append({"type": "element_added", "label": el["label"]})
                elif el["role"] == "menuitem":
                    if el["label"] == "Duplicate":
                        stem, dot, ext = self.selected.rpartition(".")
                        self.items.append(f"{stem} copy.{ext}" if dot else f"{self.selected} copy")
                        changes.append({"type": "element_added", "label": self.items[-1]})
                        self.menu_open = ""
                    elif el["label"] == "Rename":
                        self.menu_open = "rename"
            elif op == "context_menu" and el is not None:
                self.selected = el["label"]
                if step.get("path") == ["Rename"]:
                    self.menu_open = "rename"
                else:
                    self.menu_open = el["label"]
            elif op == "set_checked" and el is not None:
                self.toggles[el["label"]] = step["checked"]
                readback = {"checked": step["checked"]}
            elif op == "select_option" and el is not None:
                if el["role"] == "menuitem":
                    readback = {"value": step["values"][0]}
                else:
                    self.popups[el["label"]] = step["values"][0]
                    readback = {"value": step["values"][0]}
            elif op == "adjust" and el is not None:
                self.sliders[el["label"]] = 10.0 if step.get("amount", 0) > 0 else 0.0
                readback = {"value": self.sliders[el["label"]], "min": 0.0, "max": 10.0}
            elif op == "key":
                chord = step["chord"]
                if chord in ("CMD+S", "CTRL+S"):
                    self.edited = False
                    changes.append({"type": "title_changed"})
                elif chord in ("CMD+C", "CTRL+C"):
                    self.clipboard = ("file", self.selected)
                elif chord == "CTRL+X":
                    self.clipboard = ("cut", self.selected)
                elif chord in ("CMD+V", "CTRL+V", "CMD+OPTION+V") and self.clipboard:
                    kind, name = self.clipboard
                    self.items.append(name)
                    for w in self.windows.values():
                        if kind == "cut" or chord == "CMD+OPTION+V":
                            if name in w.items:
                                w.items.remove(name)
                    changes.append({"type": "element_added", "label": name})
                elif chord in ("CMD+DELETE", "DELETE") and self.selected in self.items:
                    self.items.remove(self.selected)
                    changes.append({"type": "element_removed", "label": self.selected})
                elif chord in ("CMD+N", "CTRL+N"):
                    self.pending_name = True
                elif chord in ("CMD+1",):
                    changes.append({"type": "view_changed"})
            elif op == "menu":
                if step["path"] not in self.menus:
                    return self.err("not_found", f"menu path component {step['path'][-1]!r} was not found")
                changes.append({"type": "menu", "label": step["path"][-1]})
            elif op in ("copy_files", "move_files"):
                return self.err("action_failed", "not in this fake")
            out_steps.append({"index": i, "op": op, "status": "settled"})
        self.revision += 1
        data: dict[str, Any] = {"status": "completed", "steps": out_steps}
        if readback is not None:
            data["readback"] = readback
        if changes:
            data["state_changes"] = changes
        if self.menu_open and self.menu_open != "rename":
            data["other_controls"] = [e for e in self.elements() if e["role"] == "menuitem"]
        return self.env("act", data)
