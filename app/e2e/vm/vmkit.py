"""Drive a benchmark VM for the app's real-window checks, the same way the benches do.

GUI input goes only through tiny-grounder running inside the VM (tools/vm_mcp, which also takes and releases the
per-VM lock). Shell commands (copy, install, read-only window queries, cleanup) go over the VM's ssh through
tools/vm_shell. Nothing here touches the host's GUI. VM settings come from MACVM_* / WINVM_* as for the benches.

    uv run --extra demo python app/e2e/vm/check_mac.py
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

REPO = Path(__file__).resolve().parents[3]
OUT = Path(os.environ.get("VM_CHECK_OUT", REPO / "app" / "e2e" / "vm" / "out"))


def sh(kind: str, script: str, check: bool = False) -> str:
    """Run a script in the VM (bash on the Mac, desktop-session PowerShell on Windows)."""
    p = subprocess.run([sys.executable, "-m", "tools.vm_shell", kind, script], cwd=REPO, capture_output=True, text=True,
                       timeout=300)
    if check and p.returncode != 0:
        raise RuntimeError(f"vm shell failed ({p.returncode}): {p.stdout[-400:]} {p.stderr[-400:]}")
    return p.stdout


class Grounder:
    def __init__(self, session: ClientSession, log: list[dict[str, Any]]):
        self.s = session
        self.log = log

    async def call(self, name: str, args: dict[str, Any] | None = None) -> str:
        t0 = time.time()
        res = await self.s.call_tool(name, args or {})
        text_parts, images = [], []
        for c in res.content:
            if getattr(c, "type", "") == "text":
                text_parts.append(c.text)
            elif getattr(c, "type", "") == "image":
                images.append(c.data)
        text = "\n".join(text_parts)
        self.log.append({"tool": name, "args": args, "ms": round((time.time() - t0) * 1000), "text": text[:4000],
                         "images": len(images), "error": bool(res.isError)})
        self.last_images = images
        return text

    async def shot(self, name: str, **args: Any) -> Path | None:
        await self.call("screenshot", {"platform": "desktop", "max_side": 1600, **args})
        if not self.last_images:
            return None
        OUT.mkdir(parents=True, exist_ok=True)
        p = OUT / f"{name}.png"
        p.write_bytes(base64.b64decode(self.last_images[0]))
        return p


@asynccontextmanager
async def grounder(kind: str, label: str):
    log: list[dict[str, Any]] = []
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "tools.vm_mcp", kind, "--session", "--label", label, "--goal", "voice app UI check"],
        env={**os.environ, "PYTHONPATH": str(REPO)},
        cwd=str(REPO),
    )
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            g = Grounder(s, log)
            g.tools = [t.name for t in (await s.list_tools()).tools]
            try:
                yield g
            finally:
                OUT.mkdir(parents=True, exist_ok=True)
                (OUT / f"{kind}-calls.json").write_text(json.dumps(log, indent=1), encoding="utf-8")


class Report:
    def __init__(self, kind: str):
        self.kind = kind
        self.rows: list[tuple[str, bool, str]] = []

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.rows.append((name, bool(ok), detail))
        print(f"{'ok  ' if ok else 'FAIL'} {name}{(' - ' + detail) if detail else ''}", flush=True)
        return ok

    def write(self) -> None:
        """Append this step's rows; several steps (processes) build one report."""
        OUT.mkdir(parents=True, exist_ok=True)
        path = OUT / f"{self.kind}-report.md"
        lines = [] if path.exists() else [f"# {self.kind} real-window check", ""]
        lines += [f"- [{'x' if ok else ' '}] {n}{(': ' + d) if d else ''}" for n, ok, d in self.rows]
        with path.open("a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        self.rows = []
