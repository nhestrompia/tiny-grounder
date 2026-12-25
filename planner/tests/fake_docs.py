"""An in-process fake macOS desktop for the multi-document reader: a Finder folder, Preview and TextEdit.

Receipts use tiny-grounder's envelope and the shapes seen in the VM: Finder rows are ``textbox`` nodes labelled with
the file name, only ``view`` rows are exposed at a time (scroll pages them), a click selects, CMD+O opens the
selection in its app as a new front window, ``open {"app": X}`` raises X's front window (``X::<name>`` a named one),
``ocr`` returns the front Preview window's text lines (title bar lines first), CMD+W closes the front window, and an
inline rename is ``type`` with ``submit`` on a row ref.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from grounder_planner.client import ToolInfo, parse_receipt

OPS = ["click", "type", "key", "scroll", "select", "context_menu", "menu"]


def invoice(vendor: str, number: str, date: str, item: str, total: str) -> str:
    return "\n".join([vendor, "12 Some Road, Example City (fictional)", "INVOICE", f"Invoice number: {number}",
                      f"Invoice date: {date}", "Bill to: Otterbrook Workshop", f"{item}    $10.00", "Sales tax (8%) $0.80",
                      f"Total due    {total}"])


DEFAULT_FILES = {
    "invoice_CRH-261159.pdf": invoice("Cobaltreef Hosting", "CRH-261159", "14 December 2026", "Managed VPS hosting - 2 vCPU", "$84.10"),
    "invoice_CRH-266886.pdf": invoice("Cobaltreef Hosting", "CRH-266886", "25 November 2026", "Domain renewal - otterbrook.example (1 year)", "$123.33"),
    "invoice_CRH-266950.pdf": invoice("Cobaltreef Hosting", "CRH-266950", "2 November 2026", "Managed VPS hosting - 2 vCPU", "$84.30"),
    "Tallyloom Invoice Nov 2026.pdf": invoice("Tallyloom", "TLM-269389", "21 November 2026", "Analytics add-on", "$58.08"),
    "hosting-migration-notes.txt": "Notes on moving the studio site to a new host.\nCompare plans before renewal.\nNo invoice here.",
    "brand-assets.zip": "",
}


@dataclass
class FakeDocs:
    files: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_FILES))
    view: int = 50  # rows exposed at once
    windows: list[tuple[str, str]] = field(default_factory=list)  # (app, file), front last
    revision: int = 1
    top: int = 0
    selected: str = ""
    finder_front: bool = True
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    instructions: str = "Fake desktop."

    def __post_init__(self) -> None:
        schema = {"type": "object", "properties": {"action": {"type": "object", "properties": {"op": {"enum": OPS}}}}}
        self.tools = {name: ToolInfo(name, name, schema if name == "act" else {"type": "object"})
                      for name in ("snapshot", "act", "open", "ocr", "find", "done", "read_rows")}

    # ---- helpers ----
    def names(self) -> list[str]:
        return sorted(self.files, key=str.casefold)

    def ref(self, i: int) -> str:
        return f"ax-finder:r{self.revision}:ax{100 + 4 * i}"

    def env(self, surface: str, kind: str, data: dict[str, Any]) -> Any:
        text = json.dumps({"surface": surface, "revision": self.revision, "kind": kind, "data": data})
        return parse_receipt(kind if kind != "act" else "act", text)

    def error(self, surface: str, code: str, detail: str) -> Any:
        return parse_receipt("act", json.dumps({"surface": surface, "revision": self.revision, "error": {"code": code, "detail": detail}}),
                             is_error=True)

    def finder(self, kind: str = "snapshot") -> Any:
        names = self.names()
        shown = names[self.top:self.top + self.view]
        controls = [{"ref": "ax-finder:r%d:ax38" % self.revision, "role": "other", "label": "list view"}]
        for name in shown:
            i = names.index(name)
            controls.append({"ref": self.ref(i), "role": "textbox", "label": name, "operations": ["type", "select"],
                             "selected": name == self.selected})
        data = {"surface": {"id": "ax-finder", "title": "Downloads"}, "other_controls": controls,
                "collections": [{"name": "list view", "handle": "C2", "kind": "table",
                                 "coverage": {"complete": True, "seen": len(names) + 1, "total": len(names) + 1}}]}
        return self.env("ax-finder", kind, data)

    def front(self) -> tuple[str, str] | None:
        return None if self.finder_front or not self.windows else self.windows[-1]

    def window_receipt(self, app: str, name: str, kind: str = "open") -> Any:
        surface = "ax-" + app.casefold()
        data: dict[str, Any] = {"status": "arrived", "title": f"{name} – 1 page" if app == "Preview" else name,
                                "document": "file:///Users/test/Downloads/" + name.replace(" ", "%20")}
        if app == "TextEdit":
            data["handles"] = {"controls": [{"ref": f"{surface}:r{self.revision}:ax0", "role": "textbox",
                                             "label": self.files[name][:60], "value": self.files[name]}]}
        return self.env(surface, kind, data)

    # ---- the MCP surface ----
    async def call(self, name: str, args: dict[str, Any] | None = None) -> Any:
        args = dict(args or {})
        self.calls.append((name, args))
        return getattr(self, "t_" + name)(args)

    def t_snapshot(self, args: dict[str, Any]) -> Any:
        if args.get("surface") == "ax-finder" or self.front() is None:
            return self.finder()
        app, name = self.front()  # type: ignore[misc]
        return self.window_receipt(app, name, "snapshot")

    def t_open(self, args: dict[str, Any]) -> Any:
        dest = args.get("destination")
        app = dest.get("app") if isinstance(dest, dict) else str(dest).split("::", 1)[0]
        want = None if isinstance(dest, dict) else str(dest).split("::", 1)[1] if "::" in str(dest) else None
        if app == "Finder":
            self.finder_front = True
            return self.finder("open")
        mine = [w for w in self.windows if w[0] == app and (want is None or w[1] == want or want.startswith(w[1]))]
        if not mine:
            return self.error("", "unknown_target", f"no window {dest}")
        win = mine[-1]
        self.windows.remove(win)
        self.windows.append(win)
        self.finder_front = False
        return self.window_receipt(*win)

    def t_ocr(self, args: dict[str, Any]) -> Any:
        front = self.front()
        if front is None or front[0] != "Preview":
            return self.env("ax-finder", "ocr", {"lines": [{"text": "Downloads", "center": [100, 20]}]})
        lines = [{"text": front[1][:16] + "...", "center": [230, 22]}, {"text": "1 page", "center": [190, 35]}]
        lines += [{"text": ln, "center": [150, 70 + 15 * i]} for i, ln in enumerate(self.files[front[1]].splitlines())]
        return self.env("ax-preview", "ocr", {"lines": lines})

    def t_act(self, args: dict[str, Any]) -> Any:
        names = self.names()
        readback: dict[str, Any] = {}
        surface = "ax-finder" if self.front() is None else "ax-" + self.front()[0].casefold()  # type: ignore[index]
        for step in args.get("actions") or [args.get("action")]:
            op, ref = step.get("op"), str(step.get("ref") or "")
            if ref.startswith("ax-finder"):
                i = (int(ref.rsplit("ax", 1)[1]) - 100) // 4 if not ref.endswith("ax38") else -1
                if i >= 0 and not (self.top <= i < self.top + self.view):
                    return self.error("ax-finder", "invalid_bounds", "the row is outside the visible list")
                surface = "ax-finder"
                was_front = self.finder_front
                self.finder_front = True
                if op == "click" and i >= 0:
                    if was_front:
                        self.selected = names[i]
                    readback = {"selected": self.selected == names[i], "value": names[i]}
                elif op == "scroll":
                    self.top = max(0, min(len(names) - self.view, self.top + (self.view if step.get("direction") == "down" else -self.view * int(step.get("pages") or 1))))
                elif op == "type" and step.get("submit"):
                    old = names[i]
                    self.files[str(step["text"])] = self.files.pop(old)
                    readback = {"value": step["text"]}
            elif op == "key" and step.get("chord") == "CMD+O" and self.finder_front and self.selected:
                app = {"pdf": "Preview", "txt": "TextEdit", "rtf": "TextEdit"}[self.selected.rsplit(".", 1)[1]]
                self.windows.append((app, self.selected))
                self.finder_front = True  # the new window appears a moment later; open brings it forward
            elif op == "key" and step.get("chord") == "CMD+W" and self.front() is not None:
                self.windows.pop()
                self.finder_front = not self.windows
        self.revision += 1
        return self.env(surface, "act", {"status": "completed", "readback": readback} if readback else {"status": "completed"})

    def t_find(self, args: dict[str, Any]) -> Any:
        return self.env("ax-finder", "find", {"matches": []})

    def t_read_rows(self, args: dict[str, Any]) -> Any:
        return self.env("ax-finder", "read_rows", {"rows": []})

    def t_done(self, args: dict[str, Any]) -> Any:
        return parse_receipt("done", json.dumps({"done": True, "result": args.get("result")}))
