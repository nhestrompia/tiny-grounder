"""One tiny-grounder MCP server in the Windows VM, reached through the bench's own proxy, for host-side clients.

The bench starts the server inside the interactive desktop session (``start_mcp_server``), forwards its TCP port
over SSH and puts the uniform logging proxy in front of it. ``tiny_server`` does exactly that and yields the proxy
command line, so a host-side client (the planner, a scripted replay, the receipt probe) talks to the same server
and filters as every benchmark arm. It never touches the host desktop.
"""
from __future__ import annotations

import asyncio
import json
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from demo.winapps.bench import mcp_config, proxy_command
from demo.winapps.tools import tool_spec
from demo.winapps.vm import VMConfig, start_mcp_server, stop_interactive, tcp_tunnel


@contextmanager
def tiny_server(vm: VMConfig, job: str, task: Any, server_log: Path, multi_turn: bool = False,
                max_calls: int | None = None) -> Iterator[tuple[list[str], dict[str, str]]]:
    """(proxy argv, env) for one tiny-grounder server in the VM; stopped on exit."""
    spec = tool_spec("tiny-grounder")
    bridge = start_mcp_server(vm, job, spec.launch, env=spec.env, timeout=35)
    if not bridge.get("ready") or not bridge.get("port"):
        raise RuntimeError("MCP server did not start: " + str(bridge.get("error") or bridge.get("stderr") or bridge))
    try:
        with tcp_tunnel(vm, int(bridge["port"])) as port:
            argv = [sys.executable, *proxy_command("tiny-grounder", task, server_log, port, multi_turn, max_calls)]
            env = mcp_config(argv[1:], vm)["mcpServers"]["ui"]["env"]
            yield argv, env
    finally:
        stop_interactive(vm, bridge)


async def call_all(argv: list[str], env: dict[str, str], calls: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """Run calls in order over one MCP stdio session; returns [{tool, args, is_error, text}]."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    import os

    params = StdioServerParameters(command=argv[0], args=argv[1:], env={**os.environ, **env})
    out = []
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            out.append({"tool": "_initialize", "args": {}, "is_error": False, "text": getattr(init, "instructions", "") or ""})
            for name, args in calls:
                res = await session.call_tool(name, args)
                text = "\n".join(getattr(c, "text", "") for c in res.content if getattr(c, "type", "") == "text")
                out.append({"tool": name, "args": args, "is_error": bool(res.isError), "text": text})
    return out


def main(argv: list[str] | None = None) -> int:
    """Probe: prepare a bench task, then send a JSON list of [tool, args] calls and print every receipt."""
    import argparse

    from demo.winapps.model import load_tasks
    from demo.winapps.vm import run_helper

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("--task", required=True)
    parser.add_argument("--tasks-file", default="")
    parser.add_argument("--calls", required=True, help='JSON list like [["snapshot", {}], ["find", {"text": "Save"}]]')
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    tasks = {t.id: t for t in (load_tasks(args.tasks_file) if args.tasks_file else load_tasks())}
    task = tasks[args.task]
    vm = VMConfig.from_env_or_args()
    prepared = run_helper(vm, "prepare", task.id, timeout=90)
    if not prepared.get("ok"):
        print(json.dumps(prepared)[:500])
        return 2
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        with tiny_server(vm, f"probe-{task.id}", task, (out / "probe.server.jsonl").resolve()) as (proxy, env):
            rows = asyncio.run(call_all(proxy, env, [tuple(c) for c in json.loads(args.calls)]))
    finally:
        run_helper(vm, "cleanup", task.id, timeout=45)
    (out / "probe.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    for row in rows:
        print(f"## {row['tool']} {json.dumps(row['args'])} error={row['is_error']}\n{row['text'][:4000]}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
