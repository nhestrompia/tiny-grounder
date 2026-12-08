"""Screenshot-only native MCP baseline for canary desktop tasks.

The server deliberately exposes no accessibility tree, refs, find, rows, or OCR: one window-bound screenshot,
coordinate clicks, keyboard text entry, and done. Its JSONL contract matches BenchRecorder so canary accounting
(image bytes and estimated image tokens) is identical across arms.
"""
from __future__ import annotations

import base64
import copy
import json
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

from grounder.extract.ax import AXDUMP
from grounder_tool.server.bench import BenchRecorder
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.serialization import jsonable
from tools.canary import Target
from grounder_tool.server.ax import AXAdapter
from tools.canary_desktop import ScopedAX, ScopedUIA, enable_click_at, shrink_png_for_inline

def mac_type_script(pid: int, text: str) -> str:
    actions = []
    literal = []
    for character in text:
        if character in {"\n", "\r", "\t"}:
            if literal:
                actions.append("keystroke " + json.dumps("".join(literal), ensure_ascii=False))
                literal.clear()
            actions.append("key code " + ("36" if character in {"\n", "\r"} else "48"))
        else:
            literal.append(character)
    if literal:
        actions.append("keystroke " + json.dumps("".join(literal), ensure_ascii=False))
    body = "\n    ".join(actions)
    return (
        'tell application "System Events"\n'
        f'    tell first process whose unix id is {int(pid)}\n'
        f'    {body}\n'
        '    end tell\n'
        'end tell\n'
    )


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


def dumps(payload: Any) -> str:
    return json.dumps(jsonable(payload), ensure_ascii=False, separators=(",", ":"))


def serve(targets: tuple[Target, ...], log: Path, task_id: str, max_calls: int, axdump: Path | None) -> None:
    from mcp.server.fastmcp import FastMCP, Image

    adapter = ScopedUIA(targets) if sys.platform == "win32" else ScopedAX(targets, axdump or AXDUMP)
    policy = enable_click_at(adapter, SafetyPolicy.default())
    original_capture = adapter.screenshot

    def capture_for_fallback(surface, node_id=None):
        png, frame = original_capture(surface, node_id)
        return shrink_png_for_inline(png, frame)

    adapter.screenshot = capture_for_fallback
    core = GrounderCore(adapter, safety_policy=policy)
    recorder = BenchRecorder(core, log_path=log, task_id=task_id, goal="", check={}, max_calls=max_calls)
    mcp = FastMCP(
        "screenshot-only",
        instructions=(
            "Use screenshot() to see one prepared window, click_at(x, y) using coordinates in that screenshot's "
            "coordinate frame, type_text(text) after focusing a field, then done(result={'completed': true})."
        ),
    )

    def simple(name: str, args: dict[str, Any], operation) -> str:
        return recorder.invoke(name, lambda: dumps(operation()), args)

    def screenshot(surface: str | None = None):
        args = {"surface": surface}
        holder: dict[str, Any] = {}

        def operation() -> str:
            payload = core.screenshot(surface, None, False)
            data = payload.get("data") or {}
            path = data.get("path")
            if not path:
                return dumps(payload)
            png = Path(path).read_bytes()
            holder["png"] = png
            logged = copy.deepcopy(payload)
            logged["data"]["image_base64"] = base64.b64encode(png).decode("ascii")
            agent_payload = copy.deepcopy(payload)
            (agent_payload.get("data") or {}).pop("path", None)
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
        return simple("act", args, lambda: core.act(action))

    def type_text(text: str, surface: str, revision: int, press_enter: bool = False) -> str:
        args = {"text": text, "surface": surface, "revision": revision, "press_enter": press_enter}

        def operation() -> dict[str, Any]:
            value = text + ("\n" if press_enter else "")
            if sys.platform == "darwin":
                AXAdapter.act(adapter, surface, {"op": "focus"})
                info = adapter._surfaces.get(surface) or {}
                pid = info.get("pid")
                if not isinstance(pid, int) or pid <= 0:
                    raise ValueError("the target window does not have a scoped process id")
                result = subprocess.run(
                    ["/usr/bin/osascript", "-e", mac_type_script(pid, value)],
                    capture_output=True, text=True, timeout=15,
                )
                if result.returncode:
                    raise ValueError(result.stderr.strip() or "System Events text entry failed")
            elif sys.platform == "win32":
                from grounder_tool.server.uia import _window_handle, foreground_window_handle

                window = adapter._window_for(surface)
                window.set_focus()
                handle = _window_handle(window)
                if foreground_window_handle() != handle:
                    raise ValueError("the target window did not receive foreground focus")
                window.type_keys(
                    windows_type_sequence(value), set_foreground=False, vk_packet=True,
                    with_spaces=True, with_tabs=True, with_newlines=True, turn_off_numlock=False,
                )
            else:
                raise ValueError("type_text is implemented only for the macOS AX and Windows UIA baselines")
            return {"typed_characters": len(value), "surface": surface, "revision": revision}

        return simple("type_text", args, operation)

    def done(result: dict[str, Any]) -> str:
        return simple("done", {"result": result}, lambda: core.done(result))

    mcp.add_tool(screenshot, name="screenshot", description="Capture one prepared window as a PNG image.")
    mcp.add_tool(click_at, name="click_at", description="Click window-relative coordinates from the latest screenshot revision.")
    mcp.add_tool(type_text, name="type_text", description="Type text into the currently focused control using keyboard input.")
    mcp.add_tool(done, name="done", description="Finish with result={'completed': true} (or blocked/not_found).")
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
