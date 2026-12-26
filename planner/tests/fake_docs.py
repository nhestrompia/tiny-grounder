"""An in-process fake macOS desktop for the multi-document reader: a Finder folder, Preview and TextEdit.

Receipts use tiny-grounder's envelope and the shapes seen in the VM: Finder rows are ``textbox`` nodes labelled with
the file name; the snapshot lists every row, but only ``view`` rows are in the window (scroll pages them), OCR of
``ax-finder`` shows the header and the rows in view (a partly covered row just under the header, and a misread
extension), a click on a row out of view misfires (counted in ``misfires``, nothing selected), a click selects, CMD+O opens the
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
    selection: list[str] = field(default_factory=list)  # a click adds to Finder's selection, as in the VM
    opened: list[list[str]] = field(default_factory=list)  # files each CMD+O opened
    finder_front: bool = True
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    misfires: int = 0
    lazy: int | None = None  # when set, the snapshot lists only rows within this many rows of the view
    pages: dict[str, int] = field(default_factory=dict)  # page counts other than 1
    listed_cap: int = 99  # receipts list at most this many of an app's windows (the VM's list was a stale cache)
    open_lists_rows: bool = True  # the VM's open {"app": "Finder"} receipt lists no rows
    icons: bool = False  # the folder window is in icon view (CMD+2 switches it to list view)
    stale_after: int = 0  # when >0, row refs older than this many revisions are stale
    inactive_clicks: int = 0  # the next this many row clicks only activate the window: nothing is selected
    late_readback: bool = False  # a batch ending in CMD+O reads the row back unselected (the new window is in front)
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
        shown = names  # AX lists rows scrolled out of view too...
        if self.lazy is not None:  # ...but only those near the view
            shown = names[max(0, self.top - self.lazy): self.top + self.view + self.lazy]
        controls = [] if self.icons else [{"ref": "ax-finder:r%d:ax38" % self.revision, "role": "other", "label": "list view"}]
        for name in shown:
            i = names.index(name)
            controls.append({"ref": self.ref(i), "role": "image" if self.icons else "textbox", "label": name,
                             "operations": ["type", "select"], "selected": name == self.selected})
        data = {"surface": {"id": "ax-finder", "title": "Downloads"}, "other_controls": controls,
                "collections": [{"name": "list view", "handle": "C2", "kind": "table",
                                 "coverage": {"complete": True, "seen": len(names) + 1, "total": len(names) + 1}}]}
        return self.env("ax-finder", kind, data)

    def front(self) -> tuple[str, str] | None:
        return None if self.finder_front or not self.windows else self.windows[-1]

    def title(self, app: str, name: str) -> str:
        n = self.pages.get(name, 1)
        return f"{name} – {n} page{'s' if n > 1 else ''}" if app == "Preview" else name

    def window_receipt(self, app: str, name: str, kind: str = "open") -> Any:
        surface = "ax-" + app.casefold()
        data: dict[str, Any] = {"status": "arrived", "title": self.title(app, name),
                                "document": "file:///Users/test/Downloads/" + name.replace(" ", "%20"),
                                "windows": [{"title": self.title(a, n), "target": f"{a}::{self.title(a, n)}"}
                                            for a, n in reversed(self.windows) if a == app][: self.listed_cap]}
        data["handles"] = {"controls": [{"ref": f"{surface}:r{self.revision}:ax1", "role": "button", "label": "close window"}]}
        if app == "TextEdit":
            data["handles"]["controls"].append({"ref": f"{surface}:r{self.revision}:ax0", "role": "textbox",
                                                "label": self.files[name][:60], "value": self.files[name]})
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
            if not self.open_lists_rows:
                return self.env("ax-finder", "open", {"status": "arrived", "title": "Downloads"})
            return self.finder("open")
        mine = [w for w in self.windows if w[0] == app and (want is None or self.title(*w) == want)]  # exact titles only
        if not mine and want is not None:
            titles = [self.title(a, n) for a, n in self.windows if a == app]
            return self.error("", "open_failed", f"'{app}' window '{want}' did not become observable: unavailable: "
                              f"pid 1 has no accessible window titled '{want}'; its open windows are {titles}")
        if not mine:
            return self.error("", "unknown_target", f"no window {dest}")
        win = mine[-1]
        self.windows.remove(win)
        self.windows.append(win)
        self.finder_front = False
        return self.window_receipt(*win)

    def finder_ocr(self) -> Any:
        names = self.names()
        lines = [{"text": "Downloads", "center": [550, 26.8]}, {"text": "Name", "center": [483, 64.9]}]
        if self.icons:  # icon view: names under icons in a grid, no column header
            lines = [{"text": "Downloads", "center": [550, 26.8]}]
            lines += [{"text": n, "center": [120 + 140 * (k % 4), 140 + 110 * (k // 4)]} for k, n in enumerate(names)]
            return self.env("ax-finder", "ocr", {"coordinate_frame": {"scope": "window", "viewport": [920.0, 600.0]},
                                                 "lines": lines})
        if self.top > 0:  # the row above the view peeks out under the header
            lines.append({"text": names[self.top - 1], "center": [543, 70.0]})
        for k, name in enumerate(names[self.top:self.top + self.view]):
            lines.append({"text": name.replace(".pdf", ".paf") if k == 1 else name, "center": [543, 86.9 + 20 * k]})
        frame = {"scope": "window", "viewport": [920.0, 100.0 + 20 * self.view]}
        return self.env("ax-finder", "ocr", {"coordinate_frame": frame, "lines": lines})

    def t_ocr(self, args: dict[str, Any]) -> Any:
        front = self.front()
        if args.get("surface") == "ax-finder" or front is None or front[0] != "Preview":
            return self.finder_ocr()
        lines = [{"text": front[1][:16] + "...", "center": [230, 22]}, {"text": "1 page", "center": [190, 35]}]
        lines += [{"text": ln, "center": [150, 70 + 15 * i]} for i, ln in enumerate(self.files[front[1]].splitlines())]
        return self.env("ax-preview", "ocr", {"lines": lines})

    def t_act(self, args: dict[str, Any]) -> Any:
        names = self.names()
        readback: dict[str, Any] = {}
        surface = "ax-finder" if self.front() is None else "ax-" + self.front()[0].casefold()  # type: ignore[index]
        for step in args.get("actions") or [args.get("action")]:
            op, ref = step.get("op"), str(step.get("ref") or "")
            if self.stale_after and ref.startswith("ax-finder") and self.revision - int(ref.split(":")[1][1:]) > self.stale_after:
                return self.error("ax-finder", "stale_ref", "the ref is from an old revision")
            if ref.startswith("ax-finder"):
                i = (int(ref.rsplit("ax", 1)[1]) - 100) // 4 if not ref.endswith("ax38") else -1
                if i >= 0 and not (self.top <= i < self.top + self.view):
                    self.misfires += 1  # the click lands on whatever is at the row's old position
                    self.finder_front = True
                    surface = "ax-finder"
                    readback = {"selected": False, "value": names[i]}
                    continue
                surface = "ax-finder"
                was_front = self.finder_front
                self.finder_front = True
                if op == "click" and i >= 0 and self.inactive_clicks > 0:
                    self.inactive_clicks -= 1
                    readback = {"selected": False, "value": names[i]}
                elif op == "click" and i >= 0:
                    if was_front:
                        self.selected = names[i]
                        if names[i] not in self.selection:
                            self.selection.append(names[i])
                    readback = {"selected": self.selected == names[i], "value": names[i]}
                elif op == "scroll":
                    self.top = max(0, min(len(names) - self.view, self.top + self.view * int(step.get("pages") or 1) * (1 if step.get("direction") == "down" else -1)))
                elif op == "type" and step.get("submit"):
                    old = names[i]
                    self.files[str(step["text"])] = self.files.pop(old)
                    readback = {"value": step["text"]}
            elif op == "key" and step.get("chord") == "CMD+2" and self.finder_front:
                self.icons = False
            elif op == "key" and step.get("chord") == "CMD+OPTION+A" and self.finder_front:
                self.selection = []
            elif op == "key" and step.get("chord") == "CMD+O" and self.finder_front and self.selection:
                self.opened.append(list(self.selection))
                for item in self.selection:
                    app = {"pdf": "Preview", "txt": "TextEdit", "rtf": "TextEdit"}[item.rsplit(".", 1)[1]]
                    if (app, item) in self.windows:  # an open document's window is raised, not opened twice
                        self.windows.remove((app, item))
                    self.windows.append((app, item))
                self.finder_front = True  # the new window appears a moment later; open brings it forward
            elif op == "key" and step.get("chord") == "CMD+W" and self.front() is not None:
                self.windows.pop()
                self.finder_front = not self.windows
        self.revision += 1
        steps = args.get("actions") or []
        if self.late_readback and readback and steps and steps[-1].get("chord") == "CMD+O":
            readback = {**readback, "selected": False}
        return self.env(surface, "act", {"status": "completed", "readback": readback} if readback else {"status": "completed"})

    def t_find(self, args: dict[str, Any]) -> Any:
        return self.env("ax-finder", "find", {"matches": []})

    def t_read_rows(self, args: dict[str, Any]) -> Any:
        return self.env("ax-finder", "read_rows", {"rows": []})

    def t_done(self, args: dict[str, Any]) -> Any:
        return parse_receipt("done", json.dumps({"done": True, "result": args.get("result")}))
