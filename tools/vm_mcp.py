"""A stdio MCP command for tiny-grounder running inside a benchmark VM, for the voice agent and dev runs.

    uv run --extra demo python -m tools.vm_mcp win --label "t3/voice-v0 dev"   # Windows VM (192.168.64.2)
    uv run --extra demo python -m tools.vm_mcp mac --label "t3/voice-v0 dev"   # Mac VM (192.168.65.2)

The planner spawns this as its ``--server-command``. It takes the per-VM lock (/tmp/tg-winvm.lock or
/tmp/tg-macvm.lock, owner file "<label> <date>") for the life of the process, starts tiny-grounder in the VM the same
way the benches do (same launch command, same GUI-only proxy and policy checks), relays MCP over stdin/stdout, and on
exit stops the VM-side server and releases the lock. One process = one request, so one lock hold = one task.

VM settings come from the environment (WINVM_*, MACVM_*), exactly as the benches read them; nothing is printed.
The host GUI is never touched: every call goes to the VM.
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LOCKS = {"mac": Path("/tmp/tg-macvm.lock"), "win": Path("/tmp/tg-winvm.lock")}


def debug(msg: str) -> None:
    path = os.environ.get("VM_MCP_DEBUG")  # a file: the MCP client usually discards this process's stderr
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"vm_mcp {time.strftime('%H:%M:%S')} {msg}\n")


def take_lock(kind: str, label: str, wait_seconds: float = 900.0) -> Path:
    lock = LOCKS[kind]
    end = time.time() + wait_seconds
    while True:
        try:
            lock.mkdir()
            break
        except FileExistsError:
            if time.time() > end:
                raise SystemExit(f"vm_mcp: {lock} still held after {wait_seconds:.0f}s")
            time.sleep(5)
    (lock / "owner").write_text(f"{label} {datetime.now():%Y-%m-%d %H:%M:%S}\n", encoding="utf-8")
    return lock


def release(lock: Path) -> None:
    try:
        (lock / "owner").unlink(missing_ok=True)
        lock.rmdir()
    except OSError:
        pass


def proxy_argv(kind: str, log: Path, goal: str, max_calls: int, local_port: int = 0) -> list[str]:
    if kind == "win":
        from demo.winapps.bench import proxy_command
    else:
        from demo.macapps.bench import proxy_command
    from types import SimpleNamespace

    task = SimpleNamespace(id="voice", goal=goal, max_calls=max_calls)
    if kind == "win":
        return proxy_command("tiny-grounder", task, log, local_port)
    from demo.macapps.vm import VMConfig

    return proxy_command("tiny-grounder", task, log, VMConfig.from_env_or_args())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("kind", choices=("win", "mac"))
    parser.add_argument("--label", default="t3/voice-v0 voice")
    parser.add_argument("--goal", default="voice request")
    parser.add_argument("--max-calls", type=int, default=60)
    parser.add_argument("--log", default="", help="proxy log (JSONL); default: a temp file")
    parser.add_argument("--no-lock", action="store_true", help="the caller already holds the VM lock")
    args = parser.parse_args(argv)
    log = Path(args.log) if args.log else Path(f"/tmp/vm_mcp-{os.getpid()}.jsonl")
    lock = None if args.no_lock else take_lock(args.kind, args.label)
    bridge = None
    tunnel = None
    child = None
    vm = None
    stopping = False

    def stop(*_a) -> None:
        nonlocal stopping
        stopping = True
        if child is not None and child.poll() is None:
            child.terminate()

    signal.signal(signal.SIGTERM, stop)
    # stdout is the MCP stream: keep the original for the proxy, and send anything the setup prints to stderr
    mcp_out = os.dup(1)
    os.dup2(2, 1)
    # stdin is the MCP stream too: ssh (the tunnel, the remote helpers) reads stdin, so it gets /dev/null
    mcp_in = os.dup(0)
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    try:
        env = {**os.environ, "PYTHONPATH": str(REPO)}
        if args.kind == "win":
            from demo.winapps.tools import tool_spec
            from demo.winapps.vm import VMConfig, start_mcp_server, tcp_tunnel

            vm = VMConfig.from_env_or_args()
            spec = tool_spec("tiny-grounder")
            debug("starting the VM server")
            bridge = start_mcp_server(vm, f"voice-{os.getpid()}", spec.launch, env=spec.env, timeout=35)
            if not bridge.get("ready") or not bridge.get("port"):
                print(f"vm_mcp: MCP server did not start in the VM: {bridge.get('error') or 'not ready'}", file=sys.stderr)
                return 2
            debug(f"bridge {bridge.get('port')}; opening the tunnel")
            tunnel = tcp_tunnel(vm, int(bridge["port"]))
            local_port = tunnel.__enter__()
            cmd = [sys.executable, *proxy_argv("win", log, args.goal, args.max_calls, local_port)]
        else:
            cmd = [sys.executable, *proxy_argv("mac", log, args.goal, args.max_calls)]
        if os.environ.get("VM_MCP_TRACE"):  # dump the proxy's stacks after N seconds (debugging a stuck relay)
            mod_args = cmd[3:] if cmd[1] == "-m" else cmd[1:]
            cmd = [sys.executable, "-c", "import faulthandler,runpy,sys; faulthandler.dump_traceback_later("
                   f"{int(os.environ['VM_MCP_TRACE'])}, repeat=True, file=open('/tmp/vm_mcp_trace.txt','w')); "
                   f"sys.argv={[cmd[2]] + mod_args!r}; runpy.run_module({cmd[2]!r}, run_name='__main__')"]
        debug("starting the proxy")
        child = subprocess.Popen(cmd, env=env, stdin=mcp_in, stdout=mcp_out, cwd=str(REPO))
        return child.wait()
    finally:
        if tunnel is not None:
            try:
                tunnel.__exit__(None, None, None)
            except Exception:
                pass
        if bridge is not None and vm is not None:
            from demo.winapps.vm import stop_interactive

            try:
                stop_interactive(vm, bridge)
            except Exception:
                pass
        if lock is not None:
            release(lock)


if __name__ == "__main__":
    raise SystemExit(main())
