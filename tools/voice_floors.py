"""Physical floors under the voice agent's time on a benchmark VM: what one tiny-grounder round trip, a snapshot, a
warm app activation, a cold app launch, a page load and a shell call cost when nothing else is done.

    planner/.venv/bin/python tools/voice_floors.py mac|win [--reps 5]

It goes through the same session relay as grounder-voice (tools/vm_mcp.py --session: the VM lock is taken for the
run and released on exit) and the same in-VM shell (tools/vm_shell.py). It opens only the browser, the file manager
and one stock app (TextEdit / Notepad), types only addresses, and quits the stock app again. Prints medians in ms.
"""
from __future__ import annotations

import asyncio
import json
import shlex
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "planner" / "src"))

from grounder_planner.assistant.cli import target_command, vm_shell_command  # noqa: E402
from grounder_planner.client import GrounderClient  # noqa: E402

PAGES = ["example.com", "en.wikipedia.org/wiki/Moon", "bing.com/search?q=weather+lisbon", "youtube.com"]


def ms(xs: list[float]) -> str:
    return f"{statistics.median(xs) * 1000:7.0f} ms (n={len(xs)}, min {min(xs) * 1000:.0f}, max {max(xs) * 1000:.0f})" if xs else "n/a"


def elements(receipt: Any) -> list[dict[str, Any]]:
    from grounder_planner.procedures.macros import elements_of  # the session's own walk of a receipt's elements

    return elements_of(receipt) if receipt is not None else []


def title_of(receipt: Any) -> str:
    from grounder_planner.assistant.session import active_title

    return active_title(receipt)


class Probe:
    def __init__(self, kind: str) -> None:
        self.kind = kind
        cmd, _ = target_command("mac-vm" if kind == "mac" else "win-vm", session=True)
        self.client = GrounderClient(shlex.split(cmd), call_timeout=60)

    async def call(self, name: str, args: dict[str, Any]) -> tuple[Any, float]:
        t0 = time.perf_counter()
        r = await self.client.call(name, args)
        return r, time.perf_counter() - t0

    def shell(self, script: str) -> tuple[str, float]:
        t0 = time.perf_counter()
        p = subprocess.run(shlex.split(vm_shell_command(self.kind)) + [script], capture_output=True, text=True, timeout=90)
        return p.stdout, time.perf_counter() - t0

    async def address_ref(self) -> str | None:
        from grounder_planner.assistant.session import VoiceSession
        from grounder_planner.procedures.macros import elem_label

        label = "Address and search bar" if self.kind == "win" else "Smart Search Field"
        snap, _ = await self.call("snapshot", {})
        found, _ = await self.call("find", {"text": label})
        for r in (snap, found):  # the session's own match: the snapshot's field, else find's
            for e in elements(r):
                if e.get("ref") and VoiceSession.ADDRESS.match(elem_label(e).strip()):
                    return str(e["ref"])
        return None


async def main(kind: str, reps: int) -> None:
    p = Probe(kind)
    await p.client.start()
    out: dict[str, list[float]] = {}
    add = lambda k, v: out.setdefault(k, []).append(v)
    browser = "Microsoft Edge" if kind == "win" else "Safari"
    files = "File Explorer" if kind == "win" else "Finder"
    stock = "Notepad" if kind == "win" else "TextEdit"
    try:
        for _ in range(reps):
            _, dt = p.shell("true" if kind == "mac" else "$null")
            add("shell round trip (spawn + ssh + run)", dt)
        await p.call("open", {"destination": {"app": files}})
        for _ in range(reps):
            _, dt = await p.call("find", {"text": "zzqx no such control"})
            add("tiny-grounder round trip (find, no match)", dt)
            _, dt = await p.call("snapshot", {})
            add(f"snapshot ({files})", dt)
        for _ in range(reps):
            _, dt = await p.call("open", {"destination": {"app": browser}})
            add(f"warm activation ({browser})", dt)
            _, dt = await p.call("open", {"destination": {"app": files}})
            add(f"warm activation ({files})", dt)
        await p.call("open", {"destination": {"app": browser}})
        _, dt = await p.call("snapshot", {})
        add(f"snapshot ({browser})", dt)
        for page in PAGES:
            for _ in range(max(2, reps // 2)):
                ref = await p.address_ref()
                if ref is None:
                    break
                r, t_type = await p.call("act", {"actions": [{"op": "focus", "ref": ref},
                                                             {"op": "type", "ref": ref, "text": page, "replace": True}]})
                add("type an address (focus + type)", t_type)
                before = title_of(r)
                t0 = time.perf_counter()
                needle = before.split(" - ")[0][:40] if before else ""
                wait = [{"op": "wait", "text": needle, "gone": True, "timeout_ms": 8000}] if needle else []
                r, _ = await p.call("act", {"actions": [{"op": "key", "chord": "RETURN"}, *wait]})
                title = title_of(r)
                looks = 0
                while looks < 30 and (not title or title == before or page.split("/")[0] in title.casefold()):
                    await asyncio.sleep(0.1)
                    r, _ = await p.call("snapshot", {})
                    title = title_of(r)
                    looks += 1
                add(f"page load to a new title ({page.split('/')[0]})", time.perf_counter() - t0)
        for _ in range(max(2, reps // 2)):
            # a cold launch only of a stock app that is not running (never one the user has open), quit again after
            if kind == "mac":
                running, _ = p.shell("pgrep -x TextEdit || true")
            else:
                running, _ = p.shell("(Get-Process notepad -ErrorAction SilentlyContinue).Id")
            if running.strip():
                print(f"{stock} is already running: no cold-launch measurement", file=sys.stderr)
                break
            r, dt = await p.call("open", {"destination": {"app": stock}})
            add(f"cold launch ({stock}, to a window)", dt)
            if kind == "mac":
                p.shell("osascript -e 'tell application \"TextEdit\" to quit saving no'")
            else:
                p.shell("Get-Process notepad -ErrorAction SilentlyContinue | Stop-Process")
            await asyncio.sleep(1.5)
    finally:
        await p.client.close()
    print(f"floors on the {kind} VM (median):")
    for k, v in out.items():
        print(f"  {k:46s} {ms(v)}")
    print(json.dumps({k: round(statistics.median(v) * 1000) for k, v in out.items()}))


if __name__ == "__main__":
    args = sys.argv[1:]
    reps = int(args[args.index("--reps") + 1]) if "--reps" in args else 5
    asyncio.run(main(args[0], reps))
