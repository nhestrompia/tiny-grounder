"""An in-process fake of the browser-to-document session: tiny-grounder serving the billing portal (web) and TextEdit.

Receipt shapes are copied from the VM's server log of ``inv-portal-session`` (the integration branch's scripted run
and Haiku's TextEdit turn): before anything is open every call but ``open`` fails ``unknown_surface``; ``open`` of the
portal URL needs ``platform: "web"`` (a bare string on this mixed server is not routed to the browser); the home page
lists two "Invoices" links; the list is paginated three rows a page and ``read_rows`` with ``scope: "traverse"`` reads
every page; a detail page carries its line items, the last being "Total"; TextEdit's note is one textbox.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from grounder_planner.client import ToolInfo, parse_receipt

ORIGIN = "http://127.0.0.1:8765"
INVOICES = [  # newest first, as the portal lists them
    ("CH-291795", "2026-12-04", "SSL certificate renewal", 11.14, "Due", [("SSL certificate renewal", "$11.14")]),
    ("CH-221979", "2026-12-02", "Web hosting - Agency plan", 77.61, "Due", [("Web hosting - Agency plan", "$77.61")]),
    ("CH-329290", "2026-11-05", "Web hosting - Agency plan", 99.66, "Paid",
     [("Web hosting - Agency plan", "$92.14"), ("Daily backups", "$7.52")]),
    ("CH-480120", "2026-11-03", "Domain add-on - studio.example", 19.17, "Paid", [("Domain add-on - studio.example", "$19.17")]),
    ("CH-731002", "2026-10-06", "Web hosting - Agency plan", 88.10, "Paid", [("Web hosting - Agency plan", "$88.10")]),
]
TOTALS = {"CH-291795": ("$11.14", "$1.00", "$12.14"), "CH-221979": ("$77.61", "$6.98", "$84.59"),
          "CH-329290": ("$99.66", "$8.97", "$108.63"), "CH-480120": ("$19.17", "$1.73", "$20.90"),
          "CH-731002": ("$88.10", "$7.93", "$96.03")}


@dataclass
class FakePortal:
    revision: int = 0
    surface: str = ""  # "", "web-1" or "ax-textedit"
    url: str = ""
    page: int = 1
    note: str = ""
    saved: str | None = None
    served: list[str] = field(default_factory=list)  # paths the portal served
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    instructions: str = "Fake mixed web and desktop server."

    def __post_init__(self) -> None:
        schema = {"type": "object", "properties": {"action": {"type": "object", "properties": {"op": {"enum": ["click", "type", "key"]}}}}}
        self.tools = {name: ToolInfo(name, name, schema if name == "act" else {"type": "object"})
                      for name in ("snapshot", "act", "open", "ocr", "find", "done", "read_rows")}

    def env(self, surface: str, kind: str, data: dict[str, Any]) -> Any:
        return parse_receipt(kind, json.dumps({"surface": surface, "revision": self.revision, "kind": kind, "data": data}))

    def error(self, code: str, detail: str) -> Any:
        return parse_receipt("act", json.dumps({"surface": self.surface, "revision": self.revision,
                                                "error": {"code": code, "detail": detail}}), is_error=True)

    def nav(self, home: bool = False) -> dict[str, Any]:
        links = [{"label": "Account", "ref": f"web-1:r{self.revision}:n1", "kind": "link"},
                 {"label": "Invoices", "ref": f"web-1:r{self.revision}:n2", "kind": "link"}]
        if home:
            links.append({"label": "Invoices", "ref": f"web-1:r{self.revision}:n3", "kind": "link"})
        return {"navigation": links}

    def rows(self, page: int) -> list[tuple]:
        return INVOICES[(page - 1) * 3: page * 3]

    def home(self, kind: str) -> Any:
        self.url, self.surface = ORIGIN + "/billing/", "web-1"
        self.served.append("/billing/")
        return self.env("web-1", kind, {"status": "arrived", "url": self.url, "title": "Account - Cinderhill Hosting",
                                        "heading": "Account", "handles": self.nav(home=True), "detail": "compact"})

    def listing(self, kind: str) -> Any:
        self.url, self.surface = ORIGIN + "/billing/invoices", "web-1"
        self.served.append(f"/billing/invoices?page={self.page}")
        pages = (len(INVOICES) + 2) // 3
        first = [{"key": f"/billing/invoices/{r[0]}", "cells": {"Invoice": r[0], "Issued": r[1], "Description": r[2],
                                                                 "Amount (excl. tax)": f"${r[3]:.2f}"},
                  "actions": [{"ref": f"web-1:r{self.revision}:n{3 + i}", "label": f"View invoice {r[0]}"}]}
                 for i, r in enumerate(self.rows(self.page))]
        return self.env("web-1", kind, {"status": "completed", "url": self.url,
                                        "title": f"Invoices - page {self.page} of {pages} - Cinderhill Hosting",
                                        "collections": [{"handle": "table-1", "name": f"Invoices - page {self.page} of {pages}",
                                                         "kind": "table", "state": "loaded", "visible": 3, "complete": False,
                                                         "fields": ["Invoice", "Issued", "Description", "Amount (excl. tax)", "Status"],
                                                         "first_rows": first[:2]}],
                                        "handles": self.nav()})

    def detail(self, number: str) -> Any:
        self.url, self.surface = f"{ORIGIN}/billing/invoices/{number}", "web-1"
        self.served.append(f"/billing/invoices/{number}")
        inv = next(r for r in INVOICES if r[0] == number)
        sub, tax, total = TOTALS[number]
        lines = [*inv[5], ("Subtotal", sub), ("Tax (9%)", tax), ("Total", total)]
        return self.env("web-1", "open", {"status": "arrived", "url": self.url, "title": f"Invoice {number} - Cinderhill Hosting",
                                          "heading": f"Invoice {number}",
                                          "collection": {"handle": "C1", "name": f"Invoice {number}", "kind": "table",
                                                         "state": "loaded", "visible": len(lines), "complete": True,
                                                         "headers": ["Item", "Amount"],
                                                         "first_rows": [{"key": f"row-{i}", "cells": {"Item": a, "Amount": b}}
                                                                        for i, (a, b) in enumerate(lines)]},
                                          "handles": self.nav(), "detail": "compact"})

    def textedit(self, kind: str) -> Any:
        self.surface = "ax-textedit"
        control: dict[str, Any] = {"ref": f"ax-textedit:r{self.revision}:ax0", "role": "textbox", "operations": ["type"],
                                   "parent": "portal-note.txt"}
        if self.note:
            control["label"] = self.note
        return self.env("ax-textedit", kind, {"status": "arrived", "url": "ax://textedit", "title": "portal-note.txt",
                                              "handles": {"controls": [control]},
                                              "document": "file:///Users/test/invoice-demo/portal-note.txt",
                                              "apps": [{"app": "Finder", "target": "Finder"},
                                                       {"app": "TextEdit", "target": "TextEdit", "windows": ["portal-note.txt"]}]})

    # ---- the MCP surface ----
    async def call(self, name: str, args: dict[str, Any] | None = None) -> Any:
        args = dict(args or {})
        self.calls.append((name, args))
        if name == "open":
            self.revision += 1
            dest = args.get("destination")
            if isinstance(dest, dict):
                if dest.get("app") == "TextEdit":
                    return self.textedit("open")
                return self.error("unknown_surface", f"no app {dest.get('app')!r} in this fake")
            if args.get("platform") != "web":  # the VM trace: a bare URL string is not routed to the browser
                return self.error("unknown_surface", "no surfaces are open; call open first")
            path = str(dest).replace(ORIGIN, "")
            if path.rstrip("/") == "/billing":
                return self.home("open")
            if path.startswith("/billing/invoices/"):
                return self.detail(path.rsplit("/", 1)[1])
            if path.startswith("/billing/invoices"):
                self.page = int(path.split("page=")[1]) if "page=" in path else 1
                return self.listing("open")
            return self.error("page_not_served", path)
        if not self.surface:
            return self.error("unknown_surface", "no surfaces are open; call open first")
        if name == "snapshot":
            if self.surface == "ax-textedit":
                return self.textedit("snapshot")
            if "/billing/invoices/" in self.url:
                return self.detail(self.url.rsplit("/", 1)[1])
            return self.listing("snapshot") if self.url.endswith("/invoices") else self.home("snapshot")
        if name == "read_rows":
            if args.get("scope") == "traverse":
                rows = INVOICES
            else:
                rows = self.rows(self.page)
            data = {"coverage": {"seen": len(rows), "complete": True}, "partial": False, "collection": "table-1",
                    "headers": ["invoice", "issued", "description", "amount-excl-tax", "status", "c6"],
                    "row_count": len(rows),
                    "rows": [[r[0], r[1], r[2], {"value": r[3], "currency": "USD", "currency_symbol": "$"}, r[4],
                              f"View invoice {r[0]}"] for r in rows],
                    "links": [f"/billing/invoices/{r[0]}" for r in rows],
                    "link_call": {"tool": "open", "arguments": {"destination": "<link>"}}}
            return self.env("web-1", "read_rows", data)
        if name == "find":
            return self.env(self.surface, "find", {"matches": []})
        if name == "act":
            self.revision += 1
            for step in args.get("actions") or [args.get("action")]:
                ref = str(step.get("ref") or "")
                if step.get("op") == "click" and ref.startswith("web-1"):
                    node = ref.rsplit(":n", 1)[1]
                    if node in ("2", "3") and not self.url.endswith("/invoices"):
                        self.page = 1
                        return self.listing("act")
                    if self.url.endswith("/invoices") and int(node) >= 3:
                        return self.detail(self.rows(self.page)[int(node) - 3][0])
                if step.get("op") == "type" and self.surface == "ax-textedit":
                    self.note = str(step.get("text")) if step.get("replace") else self.note + str(step.get("text"))
                if step.get("op") == "key" and step.get("chord") == "CMD+S" and self.surface == "ax-textedit":
                    self.saved = self.note
            if self.surface == "ax-textedit":
                return self.env("ax-textedit", "act", {"status": "settled", "title": "portal-note.txt",
                                                       "readback": {"value": self.note},
                                                       "handles": {"controls": [{"ref": f"ax-textedit:r{self.revision}:ax0",
                                                                                 "role": "textbox", "operations": ["type"],
                                                                                 "label": self.note}]}})
            return self.env(self.surface, "act", {"status": "completed"})
        if name == "done":
            return parse_receipt("done", json.dumps({"done": True, "result": args.get("result")}))
        return self.error("unsupported", name)
