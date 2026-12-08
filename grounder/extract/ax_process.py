"""Persistent axdump helper transport.

One long-lived `axdump --stdio` process serves newline-framed JSON requests, so a burst of native reads
pays the Swift process startup once instead of once per snapshot. The transport is deliberately
synchronous and unbuffered: no background threads, no `readline` on a pipe that can hide partial frames.

Failure policy: a structured application error (the helper replied `{"ok": false, ...}`) keeps the helper
alive and becomes an AxdumpError carrying the Swift exit code. A transport failure (EOF, timeout, invalid
framing) kills the helper; the next call starts a fresh one. Read-only dumps may fall back to a one-shot
`run_axdump` invocation once. An action is never replayed: the moment even one byte of its request has
been written to the helper, the action may already have been dispatched, so a transport failure after
that point raises `timeout:`/`transport_error:` with "action outcome unknown" instead of resending.
"""

from __future__ import annotations

import json
import os
import select
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from grounder.extract.ax import AXDUMP, AxdumpError, run_axdump

MAX_RESPONSE_BYTES = 32 * 1024 * 1024
_READ_CHUNK = 65536


class _TransportFailure(Exception):
    """The helper pipe, framing or process state broke; not an application-level error."""


class AXHelper:
    """One persistent `axdump --stdio` process guarded by a lock (one owner per AXAdapter)."""

    def __init__(self, binary: Path = AXDUMP, *, startup_timeout: float = 2.0) -> None:
        self.binary = binary
        self.startup_timeout = startup_timeout
        self._proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()

    # -- process lifecycle -------------------------------------------------

    def _kill_locked(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        for pipe in (proc.stdin, proc.stdout):
            try:
                if pipe:
                    pipe.close()
            except OSError:
                pass
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass

    def close(self) -> None:
        with self._lock:
            self._kill_locked()

    def _spawn_locked(self) -> subprocess.Popen[bytes]:
        self._kill_locked()
        timing_enabled = os.environ.get("AXDUMP_ACT_TIMING") == "1"
        proc = subprocess.Popen(
            [str(self.binary), "--stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            # act phase timing arrives as JSON lines on stderr when AXDUMP_ACT_TIMING=1; otherwise
            # the pipe stays silent and the drain thread costs nothing beyond its spawn.
            stderr=subprocess.PIPE if timing_enabled else subprocess.DEVNULL,
            bufsize=0,
        )
        self._proc = proc
        if timing_enabled and proc.stderr is not None:
            self._start_timing_drain(proc.stderr)
        assert proc.stdin is not None and proc.stdout is not None
        os.set_blocking(proc.stdin.fileno(), False)
        os.set_blocking(proc.stdout.fileno(), False)
        return proc

    def _start_timing_drain(self, stream) -> None:
        """Collect act_timing JSON lines off stderr on a daemon thread so the pipe never fills."""
        def drain() -> None:
            for raw in iter(stream.readline, b""):
                try:
                    payload = json.loads(raw)
                except ValueError:
                    continue
                timing = payload.get("act_timing") if isinstance(payload, dict) else None
                if isinstance(timing, dict):
                    with self._lock:
                        self.act_timings.append(timing)

        self.act_timings = getattr(self, "act_timings", [])
        threading.Thread(target=drain, daemon=True).start()

    # -- framed I/O ----------------------------------------------------------

    @staticmethod
    def _read_line(fd: int, deadline: float) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _TransportFailure("timeout")
            ready, _, _ = select.select([fd], [], [], remaining)
            if not ready:
                raise _TransportFailure("timeout")
            try:
                chunk = os.read(fd, _READ_CHUNK)
            except BlockingIOError:
                continue
            except OSError as exc:
                raise _TransportFailure(f"read error: {exc}") from exc
            if not chunk:
                raise _TransportFailure("eof")
            total += len(chunk)
            if total > MAX_RESPONSE_BYTES:
                raise _TransportFailure("response exceeds 32 MiB cap")
            newline = chunk.find(b"\n")
            if newline >= 0:
                chunks.append(chunk[:newline])
                return b"".join(chunks)
            chunks.append(chunk)

    @staticmethod
    def _write_all(fd: int, payload: bytes, deadline: float, progress: list[int]) -> None:
        view = memoryview(payload)
        while progress[0] < len(view):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _TransportFailure("timeout")
            _, ready, _ = select.select([], [fd], [], remaining)
            if not ready:
                raise _TransportFailure("timeout")
            try:
                progress[0] += os.write(fd, view[progress[0]:])
            except BlockingIOError:
                continue
            except OSError as exc:
                raise _TransportFailure(f"write error: {exc}") from exc

    # -- request lifecycle ---------------------------------------------------

    def _start_helper_locked(self, timeout: float) -> subprocess.Popen[bytes] | None:
        """Spawn a helper and require the protocol handshake; None means fall back to one-shot."""
        try:
            proc = self._spawn_locked()
        except OSError:
            self._kill_locked()
            return None
        deadline = time.monotonic() + min(self.startup_timeout, timeout)
        try:
            line = self._read_line(proc.stdout.fileno(), deadline)
            handshake = json.loads(line)
            if not isinstance(handshake, dict) or handshake.get("protocol") != 1:
                raise _TransportFailure("bad handshake")
        except (_TransportFailure, ValueError, OSError):
            # An old binary without --stdio support never handshakes; use the one-shot path instead.
            self._kill_locked()
            return None
        return proc

    def run(self, target: list[str], binary: Path = AXDUMP, timeout: float = 30.0) -> dict[str, Any]:
        """Run one request through the persistent helper, falling back to a one-shot where safe."""
        result, _metadata = self.run_detailed(target, binary=binary, timeout=timeout)
        return result

    def run_detailed(self, target: list[str], binary: Path = AXDUMP, timeout: float = 30.0) -> tuple[dict[str, Any], dict[str, Any]]:
        """Run one request and return `(result, helper metadata)`.

        The metadata side channel carries cache generation/hit information without changing the JSON schema
        of the underlying dump or action result. One-shot fallbacks have no persistent cache metadata.
        """
        binary = binary or self.binary
        if binary != self.binary:
            # A caller overriding the binary gets the one-shot path; the helper is bound to its own binary.
            return run_axdump(target, binary, timeout), {}
        is_action = "--act" in target
        with self._lock:
            proc = self._proc if self._proc is not None and self._proc.poll() is None else None
            if proc is None:
                proc = self._start_helper_locked(timeout)
            if proc is None:
                return run_axdump(target, binary, timeout), {}

            payload = json.dumps(target).encode("utf-8") + b"\n"
            deadline = time.monotonic() + timeout
            progress = [0]
            try:
                assert proc.stdin is not None and proc.stdout is not None
                self._write_all(proc.stdin.fileno(), payload, deadline, progress)
                line = self._read_line(proc.stdout.fileno(), deadline)
                reply = json.loads(line)
                valid = isinstance(reply, dict) and (
                    (reply.get("ok") is True and isinstance(reply.get("result"), dict))
                    or (reply.get("ok") is False and type(reply.get("code")) is int and isinstance(reply.get("error"), str))
                )
                if not valid:
                    raise _TransportFailure("protocol violation: malformed reply frame")
            except (_TransportFailure, ValueError, OSError) as exc:
                self._kill_locked()
                if is_action and progress[0] > 0:
                    kind = "timeout" if "timeout" in str(exc) else "transport_error"
                    raise AxdumpError(
                        f"{kind}: action outcome unknown; the request may have been dispatched before the helper broke"
                    ) from exc
                # Nothing of this request reached the helper (or the operation is read-only), so a single
                # one-shot retry cannot repeat a mutation.
                return run_axdump(target, binary, timeout), {}

            if reply["ok"] is True:
                metadata = reply.get("cache")
                return reply["result"], dict(metadata) if isinstance(metadata, dict) else {}
            # Ordinary structured application error: the helper is healthy and stays alive.
            raise AxdumpError(reply["error"], reply["code"], pre_dispatch=reply.get("pre_dispatch") is True)
