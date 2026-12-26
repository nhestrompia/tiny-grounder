"""A stand-in server with screenshot (and, unless FAKE_NO_OCR is set, ocr) for the text-only screenshot path."""
from __future__ import annotations

import json
import os

from mcp.server.fastmcp import FastMCP, Image

app = FastMCP("fake-vision", instructions="Fake server with screenshot. Finish with done.")
COUNT = {"snapshot": 0}


def receipt(kind: str, data: dict) -> str:
    return json.dumps({"surface": "ax-app", "revision": 1, "kind": kind, "data": data})


@app.tool(description="Observe the window (its text changes on every call: a loading list).")
def snapshot(surface: str | None = None) -> str:
    COUNT["snapshot"] += 1
    return receipt("snapshot", {"other_controls": [{"ref": "ax-app:r1:ax1", "role": "button", "label": "OK"}],
                                "loaded": COUNT["snapshot"]})


@app.tool(description="Find text.")
def find(text: str, surface: str | None = None) -> str:
    return receipt("find", {"status": "absent", "query": text, "matches": []})


@app.tool(description="Screenshot of a surface.")
def screenshot(surface: str | None = None) -> Image:
    return Image(data=b"\x89PNG\r\n\x1a\nfake", format="png")


if not os.environ.get("FAKE_NO_OCR"):
    @app.tool(description="OCR of a surface.")
    def ocr(surface: str | None = None) -> str:
        return receipt("ocr", {"lines": [{"text": "Flip Horizontal done"}]})


@app.tool(description="Finish.")
def done(result: dict) -> str:
    return json.dumps({"done": True, "result": result})


if __name__ == "__main__":
    app.run()
