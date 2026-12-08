"""Screenshot-only native MCP baseline for canary desktop tasks.

The server deliberately exposes no accessibility tree, refs, find, rows, or OCR: window-bound screenshots,
coordinate clicks, explicit window focus, keyboard text entry, and done. Its JSONL contract matches
BenchRecorder so canary accounting is identical across arms.
"""
from __future__ import annotations

import base64
import copy
import json
import signal
import sys
from pathlib import Path
from typing import Any

from grounder.extract.ax import AXDUMP
from grounder_tool.server.ax import AXAdapter
from grounder_tool.server.bench import BenchRecorder
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.serialization import jsonable
from tools.canary import Target
from tools.canary_desktop import ScopedAX, ScopedUIA, enable_click_at, normalize_png_to_logical_viewport


def windows_type_sequence(text: str) -> str:
    escaped = {"+", "^", "%", "~", "(", ")"}
    out = []
    for character in text:
        if character in escaped:
            out.append("{" + character + "}")
        elif character == "{":
            out.append("{{}")
        elif character == "}":
            out.append("{}}")
        else:
            out.append(character)
    return "".join(out)


def normalize_typed_text(text: str, press_enter: bool = False) -> str:
    value = text.replace("\r\n", "\n").replace("\r", "\n")
    return value + ("\n" if press_enter else "")


def dumps(payload: Any) -> str:
    return json.dumps(jsonable(payload), ensure_ascii=False, separators=(",", ":"))


def surface_rows(adapter) -> list[dict[str, Any]]:
    return [
        {"surface": surface, "title": target.title or target.app}
        for surface, target in sorted(adapter.targets.items())
    ]


def focus_surface(adapter, surface: str) -> dict[str, Any]:
    if surface not in adapter.targets:
        raise ValueError("unknown prepared surface")
    if sys.platform == "darwin":
        AXAdapter.act(adapter, surface, {"op": "focus"})
    else:
        window = adapter._window_for(surface)
        window.set_focus()
        if not window.is_active():
            raise ValueError("the target window did not receive foreground focus")
    target = adapter.targets[surface]
    return {"surface": surface, "title": target.title or target.app, "focused": True}


def checked_type_target(core, adapter, surface: str, revision: int) -> Target:
    target = adapter.targets.get(surface)
    if target is None:
        raise ValueError("unknown prepared surface")
    if target.read_only:
        raise ValueError("type_text is disabled in a read-only canary window")
    state = core.states.get(surface)
    if state is None or state.revision != revision:
        raise ValueError("type_text requires the current revision from a fresh screenshot")
    return target


def mac_type_text(adapter, surface: str, text: str) -> None:
    page = adapter.snapshot(surface)
    node = next(
        (element for element in page.elements
         if element.focused and (element.role in {"textbox", "searchbox"} or element.tag in {"AXTextArea", "AXTextField"})),
        None,
    )
    if node is None:
        raise ValueError("no focused editable AX text control exists in the prepared window")
    AXAdapter.act(adapter, surface, {"op": "type", "text": text, "replace": False}, node.node_id)


def make_screenshot_only_tools(adapter, core, recorder, Image) -> dict[str, Any]:
    """Construct the exact tools registered by serve; extracted so fake adapters can test them."""

    def simple(name: str, args: dict[str, Any], operation) -> str:
        return recorder.invoke(name, lambda: dumps(operation()), args)

    def focus(surface: str) -> str:
        return simple("focus", {"surface": surface}, lambda: focus_surface(adapter, surface))

    def screenshot(surface: str | None = None):
        args = {"surface": surface}
        holder: dict[str, Any] = {}

        def operation() -> str:
            chosen = surface or sorted(adapter.targets)[0]
            focus_surface(adapter, chosen)
            payload = core.screenshot(chosen, None, False)
            data = payload.get("data") or {}
            path = data.get("path")
            rows = surface_rows(adapter)
            if not path:
                if isinstance(payload.get("data"), dict):
                    payload["data"]["surfaces"] = rows
                return dumps(payload)
            png = Path(path).read_bytes()
            holder["png"] = png
            logged = copy.deepcopy(payload)
            logged["data"]["image_base64"] = base64.b64encode(png).decode("ascii")
            logged["data"]["surfaces"] = rows
            agent_payload = copy.deepcopy(payload)
            agent_data = agent_payload.get("data") or {}
            agent_data.pop("path", None)
            agent_data["surfaces"] = rows
            holder["agent_payload"] = agent_payload
            return dumps(logged)

        logged_text = recorder.invoke("screenshot", operation, args)
        png = holder.get("png")
        if png is None:
            return [logged_text]
        return [dumps(holder["agent_payload"]), Image(data=png, format="png")]

    def click_at(x: float, y: float, surface: str, revision: int) -> str:
        args = {"x": x, "y": y, "surface": surface, "revision": revision}
        action = {"op": "click_at", "x": x, "y": y, "surface": surface, "revision": revision}

        def operation() -> dict[str, Any]:
            payload = core.act(action)
            if "error" in payload:
                return payload
            return {"surface": surface, "revision": payload.get("revision", revision), "clicked": True}

        return simple("act", args, operation)

    def key(chord: str, surface: str, revision: int) -> str:
        args = {"chord": chord, "surface": surface, "revision": revision}
        action = {"op": "key", "chord": chord, "surface": surface, "revision": revision}

        def operation() -> dict[str, Any]:
            target = adapter.targets.get(surface)
            state = core.states.get(surface)
            if target is None:
                raise ValueError("unknown prepared surface")
            if state is None or state.revision != revision:
                raise ValueError("key requires the current revision from a fresh screenshot")
            payload = core.act(action)
            if "error" in payload:
                return payload
            return {"surface": surface, "revision": payload.get("revision", revision), "keyed": True}

        return simple("key", args, operation)

    def type_text(text: str, surface: str, revision: int, press_enter: bool = False) -> str:
        args = {"text": text, "surface": surface, "revision": revision, "press_enter": press_enter}

        def operation() -> dict[str, Any]:
            checked_type_target(core, adapter, surface, revision)
            value = normalize_typed_text(text, press_enter)
            if sys.platform == "darwin":
                focus_surface(adapter, surface)
                mac_type_text(adapter, surface, value)
            elif sys.platform == "win32":
                focus_surface(adapter, surface)
                window = adapter._window_for(surface)
                window.type_keys(
                    windows_type_sequence(value), set_foreground=False, vk_packet=True,
                    with_spaces=True, with_tabs=True, with_newlines=True, turn_off_numlock=False,
                )
            else:
                raise ValueError("type_text is implemented only for the macOS AX and Windows UIA baselines")
            return {"surface": surface, "revision": revision, "typed_characters": len(value)}

        return simple("type_text", args, operation)

    def done(result: dict[str, Any]) -> str:
        return simple("done", {"result": result}, lambda: core.done(result))

    return {"focus": focus, "screenshot": screenshot, "click_at": click_at, "key": key, "type_text": type_text, "done": done}


def serve(targets: tuple[Target, ...], log: Path, task_id: str, max_calls: int, axdump: Path | None) -> None:
    from mcp.server.fastmcp import FastMCP, Image

    adapter = ScopedUIA(targets) if sys.platform == "win32" else ScopedAX(targets, axdump or AXDUMP)
    policy = enable_click_at(adapter, SafetyPolicy.default())
    original_capture = adapter.screenshot

    def capture_normalized(surface, node_id=None):
        png, frame = original_capture(surface, node_id)
        return normalize_png_to_logical_viewport(png, frame)

    adapter.screenshot = capture_normalized
    core = GrounderCore(adapter, safety_policy=policy)
    recorder = BenchRecorder(core, log_path=log, task_id=task_id, goal="", check={}, max_calls=max_calls)
    instructions = (
        "Tools and exact signatures: screenshot(surface=None); focus(surface); "
        "click_at(x, y, surface, revision); key(chord, surface, revision); type_text(text, surface, revision, press_enter=False); "
        "done(result={'completed': true}). Use coordinates in the logical viewport of the fresh screenshot. "
        "No accessibility tree, structured refs, OCR, scroll, or navigation tools are available."
    )
    mcp = FastMCP("screenshot-only", instructions=instructions)
    tools = make_screenshot_only_tools(adapter, core, recorder, Image)
    mcp.add_tool(tools["screenshot"], name="screenshot", description="screenshot(surface=None) -> focused window PNG plus prepared surface list.")
    mcp.add_tool(tools["focus"], name="focus", description="focus(surface) -> focus one prepared window.")
    mcp.add_tool(tools["click_at"], name="click_at", description="click_at(x, y, surface, revision) -> click logical viewport coordinates.")
    mcp.add_tool(tools["key"], name="key", description="key(chord, surface, revision) -> send one scoped allowed chord.")
    mcp.add_tool(tools["type_text"], name="type_text", description="type_text(text, surface, revision, press_enter=False) -> type into the focused editable control.")
    mcp.add_tool(tools["done"], name="done", description="done(result={'completed': true}) -> finish, or use blocked/not_found.")
    recorder.ready()

    def finish(_signum, _frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, finish)
    try:
        mcp.run("stdio")
    finally:
        recorder.finish("exit")
        core.close()


def main(argv: list[str] | None = None) -> int:
    encoded, log, task_id, max_calls, axdump = list(sys.argv[1:] if argv is None else argv)[:5]
    serve(tuple(Target(**target) for target in json.loads(encoded)), Path(log), task_id, int(max_calls),
          Path(axdump) if axdump else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
