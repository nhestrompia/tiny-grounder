"""macOS (ax) parity probe: run one scripted fake-AX MCP session against a checkout and print every tool result.

Usage: cd <empty dir> && <python> tools/ax_parity_probe.py <checkout path> > out.txt
Diff the output of origin/main and this branch; on ax the two must match byte for byte.
"""
import json, sys, re, asyncio
sys.path.insert(0, sys.argv[1])
import tests.support_ax_mcp_server as F
from grounder_tool.server.ax import AXAdapter
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.mcp_app import build_mcp
adapter = AXAdapter(opener=lambda app: None, dumper=F.dump, action_runner=F.run_action, open_timeout=0.1)
sid = adapter.open_target("app", "Fixture")
# Add a stable fake list collection to both checkouts. Rows have matching AX backing nodes so
# read_rows, find and select exercise the collection/navigation path without a live accessibility tree.
F.ELEMENTS.extend([
    {"id": 6, "role": "other", "text": "Invoice Alpha", "context": "Rows", "tag": "AXRow",
     "box": [0.1, 0.7, 0.5, 0.04], "abs_box": [80.0, 420.0, 400.0, 24.0],
     "in_viewport": True, "enabled": True, "selected": False},
    {"id": 7, "role": "other", "text": "Invoice Beta", "context": "Rows", "tag": "AXRow",
     "box": [0.1, 0.8, 0.5, 0.04], "abs_box": [80.0, 480.0, 400.0, 24.0],
     "in_viewport": True, "enabled": True, "selected": False},
])
_raw_page = F.raw_page
_row_selected = {6: False, 7: False}
def _rows_page():
    page = _raw_page()
    for element in page["elements"]:
        if element["id"] in _row_selected:
            element["selected"] = _row_selected[element["id"]]
    page["collections"] = [{
        "id": "invoice-rows", "kind": "list", "label": "Invoices",
        "columns": [{"id": "name", "label": "Name"}],
        "rows": [
            {"key": "invoice-alpha", "key_quality": "source_id", "actions": [6],
             "cells": [{"column": "name", "text": "Invoice Alpha", "ref": 6}]},
            {"key": "invoice-beta", "key_quality": "source_id", "actions": [7],
             "cells": [{"column": "name", "text": "Invoice Beta", "ref": 7}]},
        ], "coverage": {"seen": 2, "total": 2, "complete": True},
    }]
    return page
F.raw_page = _rows_page
_run_action = F.run_action
def _row_action(**kwargs):
    node_id = kwargs.get("node_id") or ""
    action = kwargs.get("action") or {}
    if node_id in {"ax6", "ax7"} and action.get("op") == "select":
        _row_selected[int(node_id.removeprefix("ax"))] = True
        return {"ok": True, "method": "AXSelected"}
    return _run_action(**kwargs)
adapter.action_runner = _row_action
core = GrounderCore(adapter)
mcp, pool = build_mcp(core)
async def go():
    tools = await mcp.list_tools()
    print("TOOLS", sorted(t.name for t in tools))
    async def call(name, args):
        try:
            res = await mcp.call_tool(name, args)
            blocks = res[0] if isinstance(res, tuple) else res
            text = "".join(getattr(b, "text", "") for b in blocks)
        except Exception as e:
            text = "EXC " + repr(e)
        text = re.sub(r'"(ms|[a-z_]*_ms)":\s*[0-9.]+', r'"\1":0', text)
        text = re.sub(r'"revision":\s*\d+', '"revision":0', text)
        print(">>", name, json.dumps(args)[:150]); print("  ", text)
        return text
    snap = await call("snapshot", {})
    refs = dict(re.findall(r'"ref":"([^"]+)"', snap) and [])
    def ref(label):
        m = re.search(r'\{[^{}]*"label":"%s"[^{}]*\}' % re.escape(label), snap)
        mm = m and re.search(r'"ref":"([^"]+)"', m.group(0))
        return mm.group(1) if mm else None
    tb = re.search(r'"ref":"([^"]+)","role":"textbox"', snap) or re.search(r'"ref":"([^"]+)"[^{}]*"role":"textbox"', snap)
    tbr = tb.group(1) if tb else None
    print("REFS", ref("Open"), ref("Enabled"), tbr, ref("Group"), ref("alpha.txt"))
    seq = [
     {"op":"click","ref":ref("Open")},
     {"op":"type","ref":tbr,"text":"hello","replace":True},
     {"op":"set_checked","ref":ref("Enabled"),"checked":True},
     {"op":"key","chord":"CMD+S"},
     {"op":"key","chord":"CMD+S"},
     {"op":"menu","path":["Fixture","Choose"]},
     {"op":"select","ref":ref("alpha.txt")},
     {"op":"expand","ref":ref("Group"),"expanded":True},
     {"op":"click","ref":ref("Open")},
    ]
    for a in seq: await call("act", {"action": a})
    await call("act", {"action": seq[:3]})
    await call("act", {"action": {"op":"wait","seconds":0.1}})
    await call("find", {"text": "Enabled"})
    await call("read_rows", {"collection": "invoice-rows", "columns": ["Name"]})
    row_find = await call("find", {"text": "Invoice Alpha"})
    row_ref_match = re.search(r'"type":"row"[^}]*"ref":"([^"]+)"', row_find)
    if row_ref_match:
        await call("act", {"action": {"op": "select", "ref": row_ref_match.group(1)}})
    await call("find", {"text": "nothing-here"})
    await call("snapshot", {})
    await call("done", {"result": {"answered": "x"}})
    await call("open", {"destination": {"app": "Unknown Fixture App"}})
    await call("context", {})
    # Stub capture, OCR and the same-title sibling result. Calls stay deterministic and cannot
    # invoke screencapture or a desktop accessibility helper on this host.
    from grounder_tool.server.adapter import AdapterError
    adapter.screenshot = lambda surface, node_id=None: (_ for _ in ()).throw(AdapterError("unavailable", "stub capture"))
    adapter.ocr = lambda surface, node_id=None: (_ for _ in ()).throw(AdapterError("unavailable", "stub OCR"))
    sibling = adapter.register_process(4242, "Fixture", "Fixture")
    adapter.dumper = lambda *args, **kwargs: F.page_from_dump(
        _rows_page(), sibling, "fixture",
    )
    await call("screenshot", {"surface": sibling})
    await call("ocr", {"surface": sibling})
    empty_title = adapter._register("Fixture", "")
    await call("screenshot", {"surface": empty_title})
    await call("ocr", {"surface": empty_title})
    await call("screenshot", {"surface": sid})
    await call("ocr", {"surface": sid})
    adapter._surfaces[sid]["window_title"] = ""
    if sid in adapter._last_pages:
        from dataclasses import replace
        adapter._last_pages[sid] = replace(adapter._last_pages[sid], title="")
    await call("screenshot", {"surface": sid})
    await call("ocr", {"surface": sid})
asyncio.run(go())
pool.shutdown(wait=False)
