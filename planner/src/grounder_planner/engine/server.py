"""``grounder-voice serve``: the engine daemon's loopback WebSocket (protocol v1, docs/voice-engine-protocol.md).

    grounder-voice serve                              # the product: --target local (this computer)
    grounder-voice serve --target mac-vm --reuse-llama http://127.0.0.1:8091 --audio clip.wav   # development

It listens on 127.0.0.1 on a free port and writes {port, token, pid, protocol, engine_version} to the per-user
engine file (mode 0600; paths.engine_file()). A connection must come from loopback and carry the token (an
``Authorization: Bearer <token>`` header, or ``?token=<token>``); anything else is refused before the upgrade.
"""
from __future__ import annotations

import argparse
import asyncio
import hmac
import ipaddress
import json
import os
import secrets
import signal
import sys
import time
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import ENGINE_VERSION, PROTOCOL, paths

ALLOWED_ORIGINS = ("tauri://localhost", "http://tauri.localhost", "https://tauri.localhost")
MAX_QUEUE = 2000
MAX_MESSAGE = 1 << 20


def is_loopback(host: str | None) -> bool:
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def request_token(headers: Any, path: str) -> str:
    auth = headers.get("Authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    q = parse_qs(urlsplit(path).query)
    return (q.get("token") or [""])[0]


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import psutil

        return psutil.pid_exists(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def running_engine(file: Path | None = None) -> dict[str, Any] | None:
    """The engine file of a live engine, else None (a stale file is ignored)."""
    file = file or paths.engine_file()
    try:
        info = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return info if pid_alive(int(info.get("pid") or 0)) and info.get("pid") != os.getpid() else None


class EngineServer:
    def __init__(self, engine: Any, host: str = "127.0.0.1", port: int = 0, token: str = "",
                 engine_file: Path | None = None, allowed_origins: tuple[str, ...] = ALLOWED_ORIGINS) -> None:
        self.engine = engine
        self.host = host
        self.port = port
        self.token = token or secrets.token_urlsafe(32)
        self.engine_file = engine_file or paths.engine_file()
        self.allowed_origins = allowed_origins
        self.server: Any = None
        self.stopped = asyncio.Event()
        self.connections = 0

    def process_request(self, connection: Any, request: Any) -> Any:
        peer = connection.remote_address[0] if connection.remote_address else None
        if not is_loopback(peer):
            return connection.respond(HTTPStatus.FORBIDDEN, "loopback only\n")
        origin = request.headers.get("Origin")
        if origin and origin not in self.allowed_origins:
            return connection.respond(HTTPStatus.FORBIDDEN, "origin not allowed\n")
        got = request_token(request.headers, request.path)
        if not got or not hmac.compare_digest(got.encode(), self.token.encode()):
            return connection.respond(HTTPStatus.UNAUTHORIZED, "bad token\n")
        return None

    async def handler(self, ws: Any) -> None:
        self.connections += 1
        queue: asyncio.Queue = asyncio.Queue()

        def sink(msg: dict[str, Any]) -> None:
            if queue.qsize() >= MAX_QUEUE and msg.get("type") == "level":
                return  # a slow client loses waveform frames first
            queue.put_nowait(msg)

        for msg in self.engine.hello():
            queue.put_nowait(msg)
        self.engine.add_sink(sink)

        async def sender() -> None:
            while True:
                msg = await queue.get()
                await ws.send(json.dumps(msg, ensure_ascii=False, default=str))

        send_task = asyncio.ensure_future(sender())
        try:
            async for raw in ws:
                try:
                    cmd = json.loads(raw)
                except (TypeError, ValueError):
                    cmd = None
                if not isinstance(cmd, dict) or not isinstance(cmd.get("type"), str):
                    sink({"type": "error", "code": "bad_command", "message": "each message is one JSON object with a type"})
                    continue
                await self.engine.handle(cmd)
                if cmd["type"] == "shutdown":
                    await asyncio.sleep(0.05)  # let the last events go out
                    self.stopped.set()
                    break
        except Exception:
            pass
        finally:
            self.engine.remove_sink(sink)
            await asyncio.sleep(0)
            # flush what is queued (best effort), then stop the sender
            try:
                while not queue.empty():
                    await asyncio.wait_for(ws.send(json.dumps(queue.get_nowait(), default=str)), 1.0)
            except Exception:
                pass
            send_task.cancel()
            self.connections -= 1

    async def start(self) -> int:
        from websockets.asyncio.server import serve

        self.server = await serve(self.handler, self.host, self.port, process_request=self.process_request,
                                  max_size=MAX_MESSAGE, ping_interval=20, ping_timeout=20)
        self.port = self.server.sockets[0].getsockname()[1]
        paths.write_private_json(self.engine_file, {
            "port": self.port, "host": self.host, "token": self.token, "pid": os.getpid(), "protocol": PROTOCOL,
            "engine_version": ENGINE_VERSION, "url": f"ws://{self.host}:{self.port}/", "started": time.time()})
        return self.port

    async def close(self) -> None:
        if self.server is not None:
            self.server.close()
            try:
                await asyncio.wait_for(self.server.wait_closed(), 3.0)
            except asyncio.TimeoutError:
                pass
        try:
            info = json.loads(self.engine_file.read_text(encoding="utf-8"))
            if info.get("pid") == os.getpid():
                self.engine_file.unlink()
        except (OSError, ValueError):
            pass


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="grounder-voice serve", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--target", choices=("local", "mac-vm", "win-vm"), default="",
                   help="the computer to drive (default: the saved setting, local the first time)")
    p.add_argument("--audio", nargs="*", default=[], help="16 kHz WAV clips instead of the microphone (tests, VM checks)")
    p.add_argument("--reuse-llama", default="", help="reuse this llama-server when it serves the same GGUF (never stopped)")
    p.add_argument("--llama-server", default="", help="the llama-server binary (default: the bundle, then PATH)")
    p.add_argument("--tinyasr-helper", default="", help="the tinyasr-helper binary (default: the bundle, then the checkout)")
    p.add_argument("--model", default="", help="a model key from the engine config (e4b, e2b, ...): skip the RAM choice")
    p.add_argument("--engine-config", default="", help="an engine.toml in place of the per-user one (models, llm_url, [llama])")
    p.add_argument("--llm-url", default="", help="use the llama-server at this URL (another computer): start none here")
    p.add_argument("--config", default="", help="a planner config in place of the chosen voice config")
    p.add_argument("--no-download", action="store_true", help="never download models (fail when one is missing)")
    p.add_argument("--no-permissions", action="store_true", help="skip the permission checks")
    p.add_argument("--no-local", action="store_true", help="refuse the local target (development machines)")
    p.add_argument("--no-model-turns", action="store_true", help="rules only for turn kinds (no E4B turn calls)")
    p.add_argument("--port", type=int, default=0, help="the WebSocket port (default: a free one)")
    p.add_argument("--state-dir", default="", help="where engine.json and preferences.json go (default: per-user)")
    p.add_argument("--data-dir", default="", help="where models go (default: per-user)")
    p.add_argument("--parent-pid", type=int, default=0, help="exit when this process (the app) is gone")
    p.add_argument("--max-seconds", type=float, default=180.0, help="wall limit per request")
    p.add_argument("--check-bins", action="store_true", help="print the resolved binaries and config dir, then exit")
    return p


def engine_config_summary(args: argparse.Namespace) -> dict:
    from .engine_config import EngineConfigError, load_engine_config

    try:
        ec = load_engine_config(args.engine_config or None)
    except EngineConfigError as exc:
        return {"error": str(exc)}
    return {"sources": ec.sources, "models": sorted(ec.models), "model": args.model or ec.model or "auto",
            "llm_url": args.llm_url or ec.llm_url, "llama": ec.llama.overrides()}


def check_bins(args: argparse.Namespace) -> int:
    from .services import local_server_command

    out = {
        "engine": sys.executable, "frozen": paths.frozen(), "configs": str(paths.configs_dir()),
        "configs_ok": all((paths.configs_dir() / n).is_file() for n in ("voice-v6-tinyasr.toml", "engine/models.toml")),
        "llama-server": paths.find_binary("llama-server", args.llama_server),
        "tinyasr-helper": paths.find_binary("tinyasr-helper", args.tinyasr_helper,
                                            dev=[paths.PLANNER_DIR / "speech" / "tinyasr_helper" / "target" / "release"]),
        "tiny-grounder": local_server_command(), "engine_config": engine_config_summary(args), "state_dir": str(paths.state_dir()), "models": str(paths.models_dir()),
    }
    print(json.dumps(out, indent=2))
    return 0 if out["configs_ok"] and out["llama-server"] and out["tinyasr-helper"] else 1


async def serve(args: argparse.Namespace) -> int:
    from .core import Engine, EngineOptions

    other = running_engine()
    if other is not None:
        print(f"an engine is already running (pid {other.get('pid')}, port {other.get('port')})", file=sys.stderr)
        return 3
    opts = EngineOptions(target=args.target, audio=list(args.audio), reuse_llama=args.reuse_llama,
                         llama_server=args.llama_server, tinyasr_helper=args.tinyasr_helper, model=args.model,
                         config=args.config, engine_config=args.engine_config, llm_url=args.llm_url, download=not args.no_download, check_permissions=not args.no_permissions,
                         max_seconds=args.max_seconds, no_model_turns=args.no_model_turns, allow_local=not args.no_local)
    engine = Engine(opts)
    server = EngineServer(engine, port=args.port)
    port = await server.start()
    print(json.dumps({"listening": f"ws://127.0.0.1:{port}/", "engine_file": str(server.engine_file)}), flush=True)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, server.stopped.set)
        except (NotImplementedError, RuntimeError):
            pass

    async def watch_parent() -> None:
        while args.parent_pid and not server.stopped.is_set():
            if not pid_alive(args.parent_pid):
                server.stopped.set()
                return
            await asyncio.sleep(2.0)

    starting = asyncio.ensure_future(engine.start())
    watcher = asyncio.ensure_future(watch_parent())
    closed = asyncio.ensure_future(engine.closed.wait())
    try:
        await asyncio.wait([asyncio.ensure_future(server.stopped.wait()), closed], return_when=asyncio.FIRST_COMPLETED)
    finally:
        watcher.cancel()
        if not starting.done():
            starting.cancel()
            try:
                await starting
            except (asyncio.CancelledError, Exception):
                pass
        await engine.shutdown()
        await server.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.state_dir:
        os.environ["GROUNDER_VOICE_STATE_DIR"] = args.state_dir
    if args.data_dir:
        os.environ["GROUNDER_VOICE_DATA_DIR"] = args.data_dir
    if args.check_bins:
        return check_bins(args)
    try:
        return asyncio.run(serve(args))
    except KeyboardInterrupt:
        return 0
