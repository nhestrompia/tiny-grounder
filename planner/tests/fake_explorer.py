"""A fake Windows File Explorer for the arm-fix tests: rows have no refs (read_rows lists them), copy_files and
move_files take one subfolder level (and open it, as the server's transfer does), and the address bar (CTRL+L, type,
ENTER) goes to any folder path."""
from __future__ import annotations

import json
import sys
from typing import Any

from mcp.server.fastmcp import FastMCP

app = FastMCP("fake-explorer", instructions="Fake Explorer for arm tests. Finish with done.")
ROOT = "C:\\work"
TREE: dict[str, list[str]] = {ROOT: ["onyx-summary.txt", "reports"], ROOT + "\\reports": ["2024"],
                              ROOT + "\\reports\\2024": ["November"], ROOT + "\\reports\\2024\\November": []}
# --empty (the VM's copy-into): the command bar's Copy and Paste are omitted from snapshots (find lists them); CTRL+C
# copies nothing (only the Copy button does), and CTRL+V pastes only when the act clicked the Items View first (in an
# empty folder the focus sits on "This folder is empty.")
EMPTY = "--empty" in sys.argv
STATE: dict[str, Any] = {"revision": 1, "folder": ROOT, "selected": [], "clipboard": [], "address": None, "calls": []}


def env(kind: str, data: dict) -> str:
    title = STATE["folder"].rsplit("\\", 1)[-1] + " - File Explorer"
    return json.dumps({"surface": "uia-5", "revision": STATE["revision"], "kind": kind, "data": {
        "surface": {"id": "uia-5", "adapter": "uia", "title": title},
        "current_folder": ROOT, **data}})  # uia keeps the launch folder here after an address-bar jump; the title moves


def listing() -> dict:
    stale = [{"name": "Old View", "handle": "C7", "kind": "list", "fields": ["Name"]}] if "--stale" in sys.argv else []
    return {"collections": [{"name": "Items View", "handle": "C2", "kind": "list", "fields": ["Name"],
                             "coverage": {"seen": len(TREE[STATE["folder"]]), "complete": True}}, *stale],
            "other_controls": [{"ref": "u01:03f", "role": "other", "label": "Items View"}] if EMPTY
            else [{"ref": "u01:02q", "role": "button", "label": "Paste"}],
            "windows": [{"surface": "uia-5", "title": "Explorer", "active": True, "path": STATE["folder"]}]}


@app.tool(description="Observe.")
def snapshot(surface: str | None = None, root: str | None = None, budget: int | None = None) -> str:
    return env("snapshot", listing())


@app.tool(description="Read rows.")
def read_rows(collection: str, scope: str | None = None, where: Any = None, measures: Any = None,
              sort: Any = None, limit: int | None = None) -> str:
    if collection != "C2":
        return json.dumps({"error": {"code": "unknown_collection", "detail": f"unknown collection {collection!r}"}})
    names = TREE[STATE["folder"]]
    return env("read_rows", {"collection": "list-2", "headers": ["name"], "row_count": len(names),
                             "rows": [[n] for n in names], "coverage": {"seen": len(names), "complete": True}})


@app.tool(description="Act.")
def act(action: dict | None = None, actions: list[dict] | None = None) -> str:
    steps = actions if actions else [action]
    STATE["calls"].append(steps)
    for step in steps:
        op = step.get("op")
        if op == "select_files":
            STATE["selected"] = list(step["names"])
        elif op == "click" and step.get("ref") == "u01:02c":  # the command bar's Copy
            STATE["clipboard"] = [(STATE["folder"], n) for n in STATE["selected"]]
        elif op == "key" and step["chord"] == "CTRL+C" and not EMPTY:
            STATE["clipboard"] = [(STATE["folder"], n) for n in STATE["selected"]]
        elif op == "key" and step["chord"] == "CTRL+L":
            STATE["address"] = ""
        elif op == "type" and STATE["address"] is not None:
            STATE["address"] = step["text"]
        elif op == "key" and step["chord"] == "ENTER" and STATE["address"] is not None:
            if STATE["address"] in TREE:
                STATE["folder"] = STATE["address"]
                STATE["revision"] += 1
            STATE["address"] = None
        elif op == "key" and step["chord"] == "CTRL+V":
            if EMPTY and not any(s.get("ref") == "u01:03f" for s in steps):
                continue
            TREE[STATE["folder"]] += [n for _, n in STATE["clipboard"]]
            STATE["revision"] += 1
        elif op in ("copy_files", "move_files"):
            sub = STATE["folder"] + "\\" + step["destination"]
            if EMPTY or step["destination"] not in TREE[STATE["folder"]] or sub not in TREE:
                return json.dumps({"surface": "uia-5", "revision": STATE["revision"], "error": {
                    "code": "action_failed", "detail": f"the destination folder '{step['destination']}' is not in the "
                                                       "current folder view"}})
            # the server's one-level transfer: copy or move the rows, open the subfolder, paste, verify its listing
            names = [n for n in step["names"] if n in TREE[STATE["folder"]]]
            if op == "move_files":
                TREE[STATE["folder"]] = [n for n in TREE[STATE["folder"]] if n not in names]
            TREE[sub] += names
            STATE["folder"] = sub
            STATE["revision"] += 1
            return env("act", {"result": {"method": "select, copy, navigate, paste", "transferred": names,
                                          "destination": step["destination"], "verified": names}})
    return env("act", {"status": "settled", "changed": ["page content changed"]})


if EMPTY:
    @app.tool(description="Find.")
    def find(text: str, k: int = 8, surface: str | None = None) -> str:
        buttons = {"Paste": "u01:02q", "Copy": "u01:02c"}
        hits = [{"type": "control", "ref": buttons[text], "role": "button", "text": text}] if text in buttons else []
        return env("find", {"status": "ok" if hits else "absent", "matches": hits})


@app.tool(description="Finish.")
def done(result: dict) -> str:
    return json.dumps({"done": True})


@app.tool(description="Test only: the app's state.")
def state() -> str:
    return json.dumps({**STATE, "tree": TREE})


if __name__ == "__main__":
    app.run()
