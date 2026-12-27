"""A fake macOS app for the arm-fix tests: one window with a field, a button and a list row, behind one MCP server.

Behaviours the planner must absorb (tiny-grounder's real quirks): menu items match only with their trailing
ellipsis ("Export…"); refs from before a listing step return stale_revision; a menu act settles with "same revision
content" although it worked; find returns at most k matches without saying more exist.
"""
from __future__ import annotations

import json
from typing import Any

from mcp.server.fastmcp import FastMCP

app = FastMCP("fake-arm", instructions="Fake app for arm tests. Finish with done.")
STATE: dict[str, Any] = {"revision": 1, "field": "", "exported": False, "pressed": 0, "stale_once": True, "calls": []}
ITEMS = [f"item {i}" for i in range(12)]


def env(kind: str, data: dict) -> str:
    return json.dumps({"surface": "ax-app", "revision": STATE["revision"], "kind": kind, "data": data})


def controls() -> list[dict]:
    r = STATE["revision"]
    return [{"ref": f"ax-app:r{r}:f1", "role": "textbox", "label": "Title", "value": STATE["field"]},
            {"ref": f"ax-app:r{r}:b1", "role": "button", "label": "Save"},
            {"ref": f"ax-app:r{r}:row1", "role": "row", "label": "draft.txt", "operations": ["select", "context_menu"]}]


@app.tool(description="Observe.")
def snapshot(surface: str | None = None, root: str | None = None, budget: int | None = None) -> str:
    STATE["calls"].append(["snapshot", {"budget": budget}])
    return env("snapshot", {"other_controls": controls()})


@app.tool(description="Find text.")
def find(text: str, k: int = 8, surface: str | None = None) -> str:
    hits = [{"type": "text", "text": t} for t in ITEMS if text in t]
    return env("find", {"status": "ok", "matches": hits[:k]})


@app.tool(description="OCR the window.")
def ocr(surface: str | None = None, ref: str | None = None) -> str:
    return env("ocr", {"coordinate_frame": {"scope": "window"}, "lines": ['"Export done" @40,12', '"Title" @10,30']})


@app.tool(description="Act.")
def act(action: dict | None = None, actions: list[dict] | None = None) -> str:
    steps = actions if actions else [action]
    STATE["calls"].append(["act", steps])
    out = []
    changes: list[dict] = []
    for i, step in enumerate(steps):
        ref = str(step.get("ref") or "")
        if ref and STATE["stale_once"] and ":r1:" in ref and STATE["revision"] > 1:
            STATE["stale_once"] = False
            return json.dumps({"surface": "ax-app", "revision": STATE["revision"],
                               "error": {"code": "stale_revision", "detail": "reference revision 1 is stale"}})
        op = step.get("op")
        if op == "menu":
            path = step.get("path") or []
            if path and path[-1] == "Export":
                return json.dumps({"surface": "ax-app", "revision": STATE["revision"], "error": {
                    "code": "not_found", "detail": "menu path component 'Export' was not found"}})
            if path and path[-1] == "Export…":
                STATE["exported"] = True
            out.append({"index": i, "op": "menu", "status": "settled"})
            continue
        if op == "type" and ref.endswith(":f1"):
            STATE["field"] = step.get("text", "") if step.get("replace") else STATE["field"] + step.get("text", "")
            STATE["revision"] += 1
            changes.append({"type": "element_changed", "ref": f"ax-app:r{STATE['revision']}:f1", "role": "textbox",
                            "label": "Title", "changes": {"value": {"after": STATE["field"]}}})
        elif op == "click" and ref.endswith(":b1"):
            STATE["pressed"] += 1
            STATE["revision"] += 1
            changes.append({"type": "element_added", "role": "statictext", "label": "Saved"})
        out.append({"index": i, "op": op, "status": "settled"})
    data: dict[str, Any] = {"status": "settled", "steps": out}
    if changes:
        data.update(changed=["page content changed"], state_changes=changes)
    else:
        data["changed"] = ["same revision content; no record changes observed"]
    return env("act", data)


@app.tool(description="Finish.")
def done(result: dict) -> str:
    return json.dumps({"done": True})


@app.tool(description="Test only: the app's state.")
def state() -> str:
    return json.dumps(STATE)


if __name__ == "__main__":
    app.run()
