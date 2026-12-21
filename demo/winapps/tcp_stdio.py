"""Expose one TCP byte stream as stdin/stdout for the benchmark MCP proxy."""
from __future__ import annotations

import argparse
import os
import select
import socket

BUF = 65536


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    sock = socket.create_connection((args.host, args.port), timeout=10)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    sock.setblocking(False)
    stdin_fd = os.dup(0)
    stdout_fd = os.dup(1)
    os.set_blocking(stdin_fd, False)
    stdin_open = True
    while True:
        readers = [sock] + ([stdin_fd] if stdin_open else [])
        try:
            ready, _write, _err = select.select(readers, [], [], 1.0)
        except (OSError, ValueError):
            break
        if not ready:
            continue
        if stdin_open and stdin_fd in ready:
            try:
                data = os.read(stdin_fd, BUF)
            except BlockingIOError:
                data = None
            except OSError:
                data = b""
            if data:
                try:
                    sock.sendall(data)
                except OSError:
                    break
            elif data == b"":
                stdin_open = False
                try:
                    sock.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
        if sock in ready:
            try:
                data = sock.recv(BUF)
            except OSError:
                break
            if not data:
                break
            view = memoryview(data)
            while view:
                try:
                    written = os.write(stdout_fd, view)
                    view = view[written:]
                except BrokenPipeError:
                    return 0
    try:
        sock.close()
    except OSError:
        pass
    for fd in (stdin_fd, stdout_fd):
        try:
            os.close(fd)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
