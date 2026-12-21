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
    state = {"raw": raw, "typed": {}}

    def dump(*, app: str, **_kw):
        page = copy.deepcopy(state["raw"])
        for element in page.get("elements") or []:
            if str(element.get("id")) in state["typed"]:
                element["value"] = state["typed"][str(element.get("id"))]
        return page_from_dump(page, f"ax-{name.lower()}", name.lower())

    def run_action(*, app: str, action: dict, node_id=None, expected=None, **_kw):
        if action.get("op") == "type" and node_id:
            state["typed"][str(node_id).removeprefix("ax")] = str(action.get("text"))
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
    pool.shutdown(wait=False)


async def main() -> None:
    for path in sorted(Path(sys.argv[2]).glob("*.json")):
        raw = json.loads(path.read_text() or "{}")
        if raw.get("elements"):
            await replay(path.stem, raw)


asyncio.run(main())
