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
    await call("find", {"text": "nothing-here"})
    await call("snapshot", {})
    await call("context", {})
asyncio.run(go())
pool.shutdown(wait=False)
