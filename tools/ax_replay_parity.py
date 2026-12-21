"""Replay real axdump JSON through the MCP tools of one checkout and print every result (host-safe, no AX).

Usage: cd <empty dir> && <python> tools/ax_replay_parity.py <checkout> <dumps dir> > out.txt
Run for origin/main and this branch and diff: on ax the outputs must match byte for byte.
Dumps come from `axdump --app <App>` inside the macOS VM; they are not committed.
"""
import asyncio, copy, json, re, sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from grounder.extract.ax import page_from_dump  # noqa: E402
from grounder_tool.server.ax import AXAdapter  # noqa: E402
from grounder_tool.server.core import GrounderCore  # noqa: E402
from grounder_tool.server.mcp_app import build_mcp  # noqa: E402


def norm(text: str) -> str:
    return re.sub(r'"(ms|[a-z_]*_ms)":\s*[0-9.]+', r'"\1":0', text)


async def replay(name: str, raw: dict) -> None:
    app = raw.get("app") or name
    state = {"raw": raw, "typed": {}, "selected": set(), "step": 0}

    def dump(*, app: str, **_kw):
        page = copy.deepcopy(state["raw"])
        elements = page.setdefault("elements", [])
        for element in elements:
            if str(element.get("id")) in state["typed"]:
                element["value"] = state["typed"][str(element.get("id"))]
            if str(element.get("id")) in state["selected"]:
                element["selected"] = True
        step = state["step"]
        if step:
            # Deterministic state change per action so receipts exercise diff/menu/collection paths.
            next_id = max((int(e.get("id", 0)) for e in elements), default=0) + 1
            base = dict(elements[0]) if elements else {}
            new_ids = []
            for index in range(1 + step % 3):
                item = {**base, "id": next_id, "role": "menuitem", "tag": "AXMenuItem", "text": f"Menu item {index}",
                        "nonvisual_text": "", "visible_text": f"Menu item {index}", "context": "menu", "enabled": True}
                elements.append(item); new_ids.append(next_id); next_id += 1
            row_el = {**base, "id": next_id, "role": "other", "tag": "AXRow", "text": f"Added row {step}",
                      "nonvisual_text": "", "visible_text": f"Added row {step}", "enabled": True}
            elements.append(row_el)
            collections = page.setdefault("collections", [])
            if collections and collections[0].get("rows"):
                coll = collections[0]
                column = (coll.get("columns") or [{"id": "c"}])[0]["id"]
                coll["rows"].append({"actions": [next_id], "cells": [{"column": column, "href": "", "ref": next_id, "state": {"selected": False}, "text": f"Added row {step}", "unit": ""}],
                                     "depth": 0, "key": f"Added row {step}@{len(coll['rows']) + 1}", "key_quality": "position", "selected": False})
                coverage = coll.setdefault("coverage", {})
                coverage["seen"] = coverage["total"] = len(coll["rows"])
            elif step % 2 == 0:
                collections.append({"columns": [{"id": "Items", "label": "Items"}], "coverage": {"complete": True, "seen": 1, "total": 1}, "filter": "",
                                    "id": "mac-added", "kind": "list", "label": "Items",
                                    "rows": [{"actions": [next_id], "cells": [{"column": "Items", "href": "", "ref": next_id, "state": {"selected": False}, "text": f"Added row {step}", "unit": ""}],
                                              "depth": 0, "key": f"Added row {step}@1", "key_quality": "position", "selected": False}]})
            page["document_edited"] = bool(step % 2)
        return page_from_dump(page, f"ax-{name.lower()}", name.lower())

    def run_action(*, app: str, action: dict, node_id=None, expected=None, **_kw):
        if action.get("op") == "type" and node_id:
            state["typed"][str(node_id).removeprefix("ax")] = str(action.get("text"))
        if action.get("op") in {"click", "select"} and node_id:
            state["selected"].add(str(node_id).removeprefix("ax"))
        state["step"] += 1
        return {"ok": True, "method": "AX"}

    adapter = AXAdapter(opener=lambda app: None, dumper=dump, action_runner=run_action, open_timeout=0.1)
    adapter.open_target("app", app)
    core = GrounderCore(adapter)
    mcp, pool = build_mcp(core)

    async def call(tool: str, args: dict) -> str:
        try:
            res = await mcp.call_tool(tool, args)
            blocks = res[0] if isinstance(res, tuple) else res
            text = "".join(getattr(b, "text", "") for b in blocks)
        except Exception as exc:  # noqa: BLE001
            text = "EXC " + repr(exc)
        print(f">> {name} {tool} {json.dumps(args)}")
        print("   " + norm(text))
        return text

    snap = await call("snapshot", {})
    await call("snapshot", {"budget": 300})
    await call("snapshot", {"budget": 4000})
    refs = re.findall(r'\{"ref":"([^"]+)","role":"([a-z]+)","label":"([^"]*)"', snap)
    labels = [label for _, _, label in refs if label][:3]
    for label in labels:
        await call("find", {"text": label})
    await call("find", {"text": "zz-no-such-control"})
    for handle in re.findall(r'"handle":"(C\d+)"', snap)[:2]:
        await call("read_rows", {"collection": handle})
    clicks = [ref for ref, role, _ in refs if role in {"button", "checkbox", "other", "row", "tab", "radio"}][:3]
    for ref in clicks:
        await call("act", {"action": {"op": "click", "ref": ref}})
    boxes = [ref for ref, role, _ in refs if role in {"textbox", "searchbox"}][:1]
    for ref in boxes:
        await call("act", {"action": {"op": "type", "ref": ref, "text": "parity", "replace": True}})
    await call("act", {"action": {"op": "key", "chord": "CMD+S"}})
    await call("act", {"action": {"op": "key", "chord": "CMD+S"}})
    if clicks:
        await call("act", {"action": [{"op": "click", "ref": clicks[0]}, {"op": "key", "chord": "ESC"}]})
    await call("act", {"action": {"op": "click", "ref": "ax-nope:r1:ax99999"}})
    later = await call("snapshot", {})
    menu = re.findall(r'\{"ref":"([^"]+)","role":"menuitem"', later)[:1]
    for ref in menu:
        await call("act", {"action": {"op": "click", "ref": ref}})
    rows = re.findall(r'"ref":"([^"]+)"[^{}]*"label":"Added row', later)[:1]
    for ref in rows:
        await call("act", {"action": [{"op": "click", "ref": ref}, {"op": "key", "chord": "Return"}]})
    await call("act", {"action": {"op": "menu", "path": ["File", "Save"]}})
    await call("snapshot", {})
    pool.shutdown(wait=False)


async def main() -> None:
    for path in sorted(Path(sys.argv[2]).glob("*.json")):
        raw = json.loads(path.read_text() or "{}")
        if raw.get("elements"):
            await replay(path.stem, raw)


asyncio.run(main())
