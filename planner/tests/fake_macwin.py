"""A fake macOS Finder for the arm-fix tests: two windows of one app; open {"app": <window title>} fails as the AX
server does ("Unable to find application named ..."), open {"window": "Finder::<title>"} raises that window."""
from __future__ import annotations

import json
from typing import Any

from mcp.server.fastmcp import FastMCP

app = FastMCP("fake-macwin", instructions="Fake Finder for arm tests. Finish with done.")
STATE: dict[str, Any] = {"front": "harbor-decoy", "calls": []}


def env(kind: str) -> str:
    sid = "ax-finder" if STATE["front"] == "harbor-decoy" else "ax-finder-harbor-source"
    return json.dumps({"surface": sid, "revision": 1, "kind": kind, "data": {
        "surface": {"id": sid, "adapter": "ax", "title": STATE["front"]},
        "other_controls": [{"ref": f"{sid}:r1:ax1", "role": "row", "label": f"{STATE['front']} file.txt"}]}})


@app.tool(description="Observe.")
def snapshot(surface: str | None = None, root: str | None = None, budget: int | None = None) -> str:
    return env("snapshot")


@app.tool(description="Open.")
def open(destination: Any = None) -> str:
    STATE["calls"].append(destination)
    if isinstance(destination, dict) and destination.get("window") == "Finder::harbor-source":
        STATE["front"] = "harbor-source"
        return env("open")
    name = destination.get("app") if isinstance(destination, dict) else destination
    if name == "Finder":
        return env("open")
    return json.dumps({"surface": "", "revision": 0, "error": {"code": "open_failed",
                       "detail": f"Unable to find application named '{name}'"}})


@app.tool(description="Act.")
def act(action: dict | None = None, actions: list[dict] | None = None) -> str:
    return env("act")


@app.tool(description="Finish.")
def done(result: Any = None) -> str:
    return json.dumps({"ok": True})


@app.tool(description="Test hook.")
def state() -> str:
    return json.dumps(STATE)


if __name__ == "__main__":
    app.run()
