"""A scripted stand-in for tiny-grounder: same receipt envelope, deterministic state, stdio MCP."""
from __future__ import annotations

import json

from mcp.server.fastmcp import FastMCP

app = FastMCP("fake-grounder", instructions="Fake server for planner unit tests. Finish with done.")
STATE = {"revision": 1}


def receipt(kind: str, data: dict) -> str:
    return json.dumps({"surface": "web-1", "revision": STATE["revision"], "kind": kind, "data": data})


def error(code: str, detail: str) -> str:
    return json.dumps({"surface": "web-1", "revision": STATE["revision"], "error": {"code": code, "detail": detail}})


@app.tool(description="Observe the page.")
def snapshot() -> str:
    r = STATE["revision"]
    return receipt("snapshot", {"other_controls": [{"ref": f"web-1:r{r}:n1", "role": "button", "label": "Next"}],
                                "collections": [{"name": "Rows", "coverage": {"seen": 3, "total": 9, "complete": False}}]})


@app.tool(description="Act on refs.")
def act(actions: list[dict]) -> str:
    ref = str(actions[0].get("ref", ""))
    if ref != f"web-1:r{STATE['revision']}:n1":
        return receipt("act", {"status": "stopped", "steps": [{"index": 0, "op": None, "status": "failed",
                                                              "error": {"code": "stale_ref", "detail": "ref is from an old revision"}}]})
    STATE["revision"] += 1
    return receipt("act", {"status": "completed", "steps": [{"index": 0, "op": "click", "status": "settled",
                                                            "readback": {"enabled": True}}]})


@app.tool(description="Read rows.")
def read_rows(collection: str) -> str:
    if collection != "Rows":
        return error("unknown_collection", f"no collection {collection!r}")
    return receipt("read_rows", {"coverage": {"seen": 9, "total": 9, "complete": True}, "rows": [["a", 1], ["b", 2]]})


@app.tool(description="Finish.")
def done(result: dict) -> str:
    return receipt("done", {"acknowledged": True, "result": {"type": "answered", "value": result.get("answered")}})


if __name__ == "__main__":
    app.run()
