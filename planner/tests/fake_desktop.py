"""A fake macOS desktop for conversation tests: a Finder folder and a TextEdit window behind one MCP server.

Same receipt envelope as tiny-grounder (``surface``, ``revision``, ``kind``, ``data``), the bench proxy's
``done`` reply, a focus side channel (FAKE_FOCUS_FILE, what the bench's activate_app hook does) and a test-only ``state`` tool.
"""
from __future__ import annotations

import json
import os

from mcp.server.fastmcp import FastMCP

app = FastMCP("fake-desktop", instructions="Fake desktop for conversation tests. Finish with done.")
FILES = json.loads(os.environ.get("FAKE_FILES", "[]")) or [
    "invoice_CRH-261159.pdf", "invoice_CRH-266886.pdf", "invoice_CRH-266950.pdf", "Tallyloom Invoice Nov 2026.pdf",
    "offsite-agenda.txt",
]
STATE = {"revision": 1, "front": "ax-finder", "files": list(FILES), "focus_steals": 0}
FOCUS_FILE = os.environ.get("FAKE_FOCUS_FILE", "")


def poll_focus() -> None:
    """The test's activate_app hook writes a surface id to FOCUS_FILE; it comes to the front on the next call."""
    if FOCUS_FILE and os.path.exists(FOCUS_FILE):
        wanted = open(FOCUS_FILE).read().strip()
        os.unlink(FOCUS_FILE)
        if wanted:
            STATE["front"] = wanted
            STATE["focus_steals"] += 1


def env(surface: str, kind: str, data: dict) -> str:
    return json.dumps({"surface": surface, "revision": STATE["revision"], "kind": kind, "data": data})


def rows() -> list[dict]:
    r = STATE["revision"]
    return [{"ref": f"ax-finder:r{r}:f{i}", "role": "row", "label": name} for i, name in enumerate(STATE["files"])]


@app.tool(description="Observe a surface (the frontmost when none is given).")
def snapshot(surface: str | None = None) -> str:
    poll_focus()
    target = surface or STATE["front"]
    STATE["front"] = target  # observing a named window attaches and raises it
    if target == "ax-textedit":
        return env("ax-textedit", "snapshot", {"other_controls": [{"ref": f"ax-textedit:r{STATE['revision']}:t1",
                                                                     "role": "text area", "label": "Untitled"}]})
    return env("ax-finder", "snapshot", {"other_controls": rows(), "window": "Downloads"})


@app.tool(description="Find text on a surface.")
def find(text: str, surface: str | None = None) -> str:
    poll_focus()
    target = surface or STATE["front"]
    hits = [row for row in rows() if text.casefold() in row["label"].casefold()] if target == "ax-finder" else []
    return env(target, "find", {"matches": hits})


@app.tool(description="Act on refs.")
def act(actions: list[dict]) -> str:
    poll_focus()
    out = []
    for step in actions:
        ref = str(step.get("ref") or "")
        if ref and f":r{STATE['revision']}:" not in ref:
            return env(STATE["front"], "act", {"status": "stopped", "steps": [
                {"index": 0, "status": "failed", "error": {"code": "stale_revision", "detail": "ref is from an old revision"}}]})
        if STATE["front"] != "ax-finder":
            # focus was stolen: the keystrokes land in TextEdit, Finder is untouched
            STATE["revision"] += 1
            return env("ax-textedit", "act", {"status": "completed", "focus_changed": True, "focus": "TextEdit",
                                              "steps": [{"index": 0, "op": step.get("op"), "status": "settled"}]})
        if step.get("op") == "rename":
            index = int(ref.rsplit(":f", 1)[1])
            old = STATE["files"][index]
            ext = old.rsplit(".", 1)[1]
            name = str(step.get("name"))
            STATE["files"][index] = name if name.endswith("." + ext) else f"{name}.{ext}"
            out.append({"index": 0, "op": "rename", "status": "settled", "readback": {"value": STATE["files"][index]}})
        else:
            out.append({"index": 0, "op": step.get("op"), "status": "settled"})
    STATE["revision"] += 1
    return env("ax-finder", "act", {"status": "completed", "steps": out})


@app.tool(description="Finish.")
def done(result: dict) -> str:
    return json.dumps({"done": True})


@app.tool(description="Test only: the folder.")
def state() -> str:
    return json.dumps({"files": STATE["files"], "front": STATE["front"], "revision": STATE["revision"]})


if __name__ == "__main__":
    app.run()
