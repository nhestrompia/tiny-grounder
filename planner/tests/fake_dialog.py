"""A fake Windows app for the arm-fix tests: Extract opens a dialog window (its own surface); OK closes it, after which
calls on the dialog's surface fail unknown_surface, as uia does once a 7-Zip dialog is dismissed."""
from __future__ import annotations

import json
from typing import Any

from mcp.server.fastmcp import FastMCP

app = FastMCP("fake-dialog", instructions="Fake dialog app for arm tests. Finish with done.")
MAIN, DIALOG = "uia-1", "uia-2"
STATE: dict[str, Any] = {"revision": 1, "current": MAIN, "dialog_open": False, "extracted": False, "calls": []}


def env(kind: str, data: dict) -> str:
    sid = STATE["current"]
    title = "Extract" if sid == DIALOG else "archive.7z - 7-Zip"
    return json.dumps({"surface": sid, "revision": STATE["revision"], "kind": kind,
                       "data": {"surface": {"id": sid, "adapter": "uia", "title": title}, **data}})


def controls() -> list[dict]:
    if STATE["current"] == DIALOG:
        return [{"ref": f"{DIALOG}:r{STATE['revision']}:ok", "role": "button", "label": "OK"}]
    return [{"ref": f"{MAIN}:r{STATE['revision']}:x", "role": "button", "label": "Extract"}]


def unknown() -> str:
    return json.dumps({"error": {"code": "unknown_surface",
                                 "detail": f"unknown surface '{DIALOG}'; known surfaces: ['{MAIN}']"}})


@app.tool(description="Observe.")
def snapshot(surface: str | None = None, root: str | None = None, budget: int | None = None) -> str:
    STATE["calls"].append(["snapshot", surface])
    if STATE["current"] == DIALOG and not STATE["dialog_open"]:
        return unknown()
    return env("snapshot", {"other_controls": controls()})


@app.tool(description="Open a window.")
def open(destination: Any = None) -> str:
    STATE["calls"].append(["open", destination])
    sid = destination.get("surface") if isinstance(destination, dict) else destination
    if sid == DIALOG and STATE["dialog_open"]:
        return env("open", {"other_controls": controls()})
    if sid != MAIN:
        return unknown()
    STATE["current"] = MAIN
    STATE["revision"] += 1
    return env("open", {"other_controls": controls()})


@app.tool(description="Act.")
def act(action: dict | None = None, actions: list[dict] | None = None) -> str:
    steps = actions if actions else [action]
    STATE["calls"].append(["act", steps])
    for step in steps:
        ref = step.get("ref", "")
        if ref.endswith(":x"):
            STATE.update(current=DIALOG, dialog_open=True)
        elif ref.endswith(":ok"):
            STATE.update(dialog_open=False, extracted=True)
    STATE["revision"] += 1
    if STATE["current"] == DIALOG and STATE["dialog_open"]:
        return env("act", {"other_controls": controls(), "windows_opened": [{"surface": DIALOG, "title": "Extract"}]})
    return env("act", {"effects": []})


@app.tool(description="Finish.")
def done(result: Any = None) -> str:
    return json.dumps({"ok": True})


@app.tool(description="Test hook.")
def state() -> str:
    return json.dumps(STATE)


if __name__ == "__main__":
    app.run()
