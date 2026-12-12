"""Bridge one interactive-session MCP stdio server to one loopback TCP client.

Windows SSH sessions cannot drive UI Automation in the signed-in desktop. The benchmark starts this script
through `schtasks /it`; it then owns the real MCP child process inside the interactive session. The host-side
`tcp_stdio.py` supplies the stdio transport expected by the uniform MCP proxy.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from typing import Any

BUF = 65536


def write_status(path: Path, **fields: Any) -> None:
    payload = {"pid": os.getpid(), "time": time.time(), **fields}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def pump_client_to_child(conn: socket.socket, proc: subprocess.Popen[bytes], closing: threading.Event) -> None:
    try:
        while not closing.is_set():
            data = conn.recv(BUF)
            if not data:
                break
            if proc.stdin is None or proc.poll() is not None:
                break
            proc.stdin.write(data)
            proc.stdin.flush()
    except (OSError, BrokenPipeError):
        pass
    finally:
        closing.set()
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            conn.shutdown(socket.SHUT_RD)
        except OSError:
            pass


def pump_child_to_client(conn: socket.socket, proc: subprocess.Popen[bytes], closing: threading.Event) -> None:
    try:
        while not closing.is_set():
            if proc.stdout is None:
                break
            # `read(BUF)` waits for a full buffer or EOF; MCP responses are usually much smaller.
            # read1() performs at most one raw read and returns as soon as the child emits any bytes.
            data = proc.stdout.read1(BUF)
            if not data:
                break
            conn.sendall(data)
    except (OSError, BrokenPipeError):
        pass
    finally:
        closing.set()
        try:
            conn.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def terminate_child(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=2.0)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    spec = json.loads(Path(args.config).read_text(encoding="utf-8"))
    status_path = Path(spec["status_file"])
    stderr_path = Path(spec["stderr_file"])
    command = [str(part) for part in spec["command"]]
    env = os.environ.copy()
    env.update({str(key): str(value) for key, value in spec.get("env", {}).items()})
    stderr = stderr_path.open("wb")
    try:
        proc = subprocess.Popen(
            command,
            cwd=spec.get("cwd") or None,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
        )
    except Exception as exc:
        write_status(status_path, error=f"{type(exc).__name__}: {exc}", child_pid=None, port=None)
        stderr.close()
        return 2

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = int(listener.getsockname()[1])
    write_status(status_path, port=port, child_pid=proc.pid, ready=True)
    try:
        conn, _addr = listener.accept()
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        closing = threading.Event()
        upstream = threading.Thread(target=pump_client_to_child, args=(conn, proc, closing), daemon=True)
        downstream = threading.Thread(target=pump_child_to_client, args=(conn, proc, closing), daemon=True)
        upstream.start()
        downstream.start()
        while upstream.is_alive() or downstream.is_alive():
            if proc.poll() is not None:
                closing.set()
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            upstream.join(0.1)
            downstream.join(0.1)
        try:
            conn.close()
        except OSError:
            pass
        return int(proc.wait(timeout=3) if proc.poll() is not None else 0)
    finally:
        terminate_child(proc)
        listener.close()
        stderr.close()
        try:
            status_path.unlink()
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
