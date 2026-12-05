"""Deterministic fake-AX MCP stdio server used by tests; never touches the host AX tree."""

from __future__ import annotations

import copy
from typing import Any

from grounder.extract.ax import page_from_dump
from grounder_tool.server.ax import AXAdapter
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.mcp_app import build_mcp

ELEMENTS: list[dict[str, Any]] = [
    {
        "id": 0, "role": "other", "text": "alpha.txt", "context": "Fixture", "tag": "AXRow",
        "box": [0.1, 0.1, 0.5, 0.04], "abs_box": [80.0, 60.0, 400.0, 24.0],
        "in_viewport": True, "enabled": True, "selected": False,
    },
    {
        "id": 1, "role": "textbox", "text": "", "context": "Fixture", "tag": "AXTextField",
        "box": [0.1, 0.2, 0.5, 0.04], "abs_box": [80.0, 120.0, 400.0, 24.0],
        "in_viewport": True, "enabled": True, "value": "",
    },
    {
        "id": 2, "role": "checkbox", "text": "Enabled", "context": "Fixture", "tag": "AXCheckBox",
        "box": [0.1, 0.3, 0.5, 0.04], "abs_box": [80.0, 180.0, 400.0, 24.0],
        "in_viewport": True, "enabled": True, "checked": False,
    },
    {
        "id": 3, "role": "other", "text": "Group", "context": "Fixture", "tag": "AXRow",
        "box": [0.1, 0.4, 0.5, 0.04], "abs_box": [80.0, 240.0, 400.0, 24.0],
        "in_viewport": True, "enabled": True, "expanded": False,
    },
    {
        "id": 4, "role": "button", "text": "Open", "context": "Fixture", "tag": "AXButton",
        "box": [0.1, 0.5, 0.5, 0.04], "abs_box": [80.0, 300.0, 400.0, 24.0],
        "in_viewport": True, "enabled": True,
    },
]

STATE: dict[str, Any] = {
    "selected": False,
    "text": "",
    "checked": False,
    "expanded": False,
    "menu_count": 0,
}


def raw_page() -> dict[str, Any]:
    elements = copy.deepcopy(ELEMENTS)
    elements[0]["selected"] = STATE["selected"]
    elements[1]["text"] = STATE["text"]
    elements[1]["value"] = STATE["text"]
    elements[2]["checked"] = STATE["checked"]
    elements[3]["expanded"] = STATE["expanded"]
    if STATE["menu_count"]:
        elements.append({
            "id": 5, "role": "text", "text": "Menu chosen", "context": "Fixture", "tag": "AXStaticText",
            "box": [0.1, 0.6, 0.5, 0.04], "abs_box": [80.0, 360.0, 400.0, 24.0],
            "in_viewport": True, "enabled": True,
        })
    return {
        "viewport": [800, 600], "doc_size": [800, 600], "title": "Fixture", "app": "Fixture",
        "origin": [0, 0], "elements": elements, "collections": [],
    }


def dump(*, app: str):
    assert app == "Fixture"
    return page_from_dump(raw_page(), "ax-fixture", "fixture")


def run_action(*, app: str, action: dict[str, Any], node_id: str | None, expected: dict[str, Any] | None, window_title: str = "", pid: int | None = None) -> dict[str, Any]:
    assert app == "Fixture"
    if expected is not None:
        elements = raw_page()["elements"]
        index = int(str(node_id).removeprefix("ax"))
        current = elements[index]
        assert current["tag"] == expected["tag"]
        assert current.get("text", "") == expected["label"]
    op = action["op"]
    if op == "select":
        STATE["selected"] = True
        method = "AXSelected"
    elif op == "type":
        STATE["text"] = str(action["text"]) if action.get("replace", True) else STATE["text"] + str(action["text"])
        method = "AXValue"
    elif op == "set_checked":
        STATE["checked"] = bool(action["checked"])
        method = "AXPress"
    elif op == "expand":
        STATE["expanded"] = bool(action["expanded"])
        method = "AXDisclosing"
    elif op == "menu":
        assert action["path"] == ["Fixture", "Choose"]
        STATE["menu_count"] += 1
        method = "AXPick menu"
    elif op in {"click", "focus", "scroll", "key"}:
        method = "AX"
    else:
        raise AssertionError(f"unexpected action {op}")
    return {"ok": True, "method": method}


def main() -> int:
    adapter = AXAdapter(opener=lambda app: None, dumper=dump, action_runner=run_action, open_timeout=0.1)
    sid = adapter.open_target("app", "Fixture")
    assert sid == "ax-fixture"
    core = GrounderCore(adapter)
    mcp, pool = build_mcp(core, compat_v1=True)
    try:
        mcp.run("stdio")
    finally:
        pool.submit(core.close).result()
        pool.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
