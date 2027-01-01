"""The processes the engine owns: llama-server and the tiny-grounder MCP command for each target.

llama-server: reused when ``reuse_url`` answers /health and serves the same GGUF (never stopped then: it isn't ours);
otherwise started on a free loopback port and restarted by ``check()`` when it stops answering (at most
``max_restarts`` in ``restart_window_s``), stopped on shutdown. With ``remote_url`` (engine config ``llm_url``) the
model runs elsewhere: nothing is started, restarted or stopped here, only its /health is watched.
"""
from __future__ import annotations

import asyncio
import os
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from . import paths

TINY_GROUNDER_VERSION = "0.2.0"  # the release the local target runs through uvx when nothing else is installed
LOCAL_ARGS = ["--desktop-only", "--allow-actions", "--allow-desktop-click-at"]  # as the benches launch it


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def http_get_json(url: str, timeout: float = 3.0) -> tuple[int, Any]:
    import httpx

    try:
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.get(url)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, r.text
    except Exception:
        return 0, None


class LlamaService:
    def __init__(self, cfg: Any, model_path: Path | None, emit: Callable[..., None], *, binary: str = "",
                 reuse_url: str = "", remote_url: str = "", remote_timeout: float = 60.0, log_path: Path | None = None, max_restarts: int = 3,
                 restart_window_s: float = 600.0, ready_timeout: float = 240.0) -> None:
        self.cfg = cfg
        self.model_path = Path(model_path) if model_path else None
        self.remote_url = remote_url.rstrip("/")
        self.remote_timeout = remote_timeout
        self.emit = emit
        self.binary = binary or paths.find_binary("llama-server")
        self.reuse_url = reuse_url.rstrip("/")
        self.log_path = log_path or (paths.data_dir() / "logs" / "llama-server.log")
        self.proc: subprocess.Popen | None = None
        self.base_url = ""
        self.owned = False
        self.restarts: list[float] = []
        self.max_restarts = max_restarts
        self.restart_window_s = restart_window_s
        self.ready_timeout = ready_timeout

    async def serves_model(self, url: str) -> bool:
        code, body = await http_get_json(f"{url}/health")
        if code != 200:
            return False
        code, models = await http_get_json(f"{url}/v1/models")
        ids = []
        if isinstance(models, dict):
            ids = [str(m.get("id", "")) for m in models.get("data") or [] if isinstance(m, dict)]
            ids += [str(m.get("model", "")) for m in models.get("models") or [] if isinstance(m, dict)]
        return self.model_path is not None and any(self.model_path.name in i for i in ids)

    async def served_models(self, url: str) -> list[str]:
        _, models = await http_get_json(f"{url}/v1/models")
        if not isinstance(models, dict):
            return []
        return [str(m.get("id", "")) for m in models.get("data") or [] if isinstance(m, dict)]

    async def start(self) -> str:
        if self.remote_url:
            self.emit("llm", "starting", None, remote=self.remote_url)
            deadline = time.monotonic() + self.remote_timeout
            while True:
                code, _ = await http_get_json(f"{self.remote_url}/health", 3.0)
                if code == 200:
                    break
                if time.monotonic() > deadline:
                    self.emit("llm", "failed", None, detail=f"the remote llama-server {self.remote_url} is not answering")
                    raise RuntimeError(f"remote llama-server {self.remote_url} is not answering")
                await asyncio.sleep(1.0)
            self.base_url, self.owned = self.remote_url, False
            served = await self.served_models(self.remote_url)
            self.emit("llm", "ok", 1.0, detail=f"remote {self.remote_url}", shared=True, remote=True,
                      served=[Path(i).name for i in served][:4])
            return self.base_url
        if self.reuse_url and await self.serves_model(self.reuse_url):
            self.base_url, self.owned = self.reuse_url, False
            self.emit("llm", "ok", 1.0, detail=f"reusing {self.reuse_url}", shared=True)
            return self.base_url
        await self._spawn()
        return self.base_url

    def argv(self, port: int) -> list[str]:
        from ..providers.llamacpp import llama_server_argv

        rt = self.cfg.runtime
        return llama_server_argv(self.model_path, port=port, ctx=rt.ctx, gpu_layers=rt.gpu_layers, binary=self.binary,
                                 extra=list(rt.extra_args), slots=rt.slots)

    async def _spawn(self) -> None:
        if self.model_path is None:
            raise RuntimeError("no local model to serve")
        if not self.binary:
            self.emit("llm", "failed", None, detail="llama-server not found (bundle or PATH)")
            raise RuntimeError("llama-server not found")
        port = free_port()
        self.base_url = f"http://127.0.0.1:{port}"
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.emit("llm", "starting", None, port=port)
        log = self.log_path.open("ab")
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0  # type: ignore[attr-defined]
        self.proc = subprocess.Popen(self.argv(port), stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                     creationflags=flags)
        log.close()
        self.owned = True
        deadline = time.monotonic() + self.ready_timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                self.emit("llm", "failed", None, detail=f"llama-server exited with {self.proc.returncode}")
                raise RuntimeError(f"llama-server exited with {self.proc.returncode} (log: {self.log_path})")
            code, _ = await http_get_json(f"{self.base_url}/health", 2.0)
            if code == 200:
                self.emit("llm", "ok", 1.0, port=port, shared=False)
                return
            await asyncio.sleep(0.5)
        await self.stop()
        raise RuntimeError("llama-server did not become healthy")

    async def healthy(self) -> bool:
        if not self.base_url:
            return False
        if self.owned and self.proc is not None and self.proc.poll() is not None:
            return False
        code, _ = await http_get_json(f"{self.base_url}/health", 3.0)
        return code == 200

    async def check(self) -> bool:
        """True when healthy (after a restart if one was needed and allowed)."""
        if await self.healthy():
            return True
        if self.remote_url:  # not ours to restart
            self.emit("llm", "failed", None, detail=f"the remote llama-server {self.remote_url} stopped answering")
            return False
        now = time.monotonic()
        self.restarts = [t for t in self.restarts if now - t < self.restart_window_s]
        if len(self.restarts) >= self.max_restarts:
            self.emit("llm", "failed", None, detail="llama-server keeps failing; not restarting")
            return False
        self.restarts.append(now)
        await self.stop()
        try:
            await self._spawn()  # a shared server that went away is replaced by our own
        except RuntimeError:
            return False
        return True

    async def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None or not self.owned:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                await asyncio.to_thread(proc.wait, 10)
            except subprocess.TimeoutExpired:
                proc.kill()
                await asyncio.to_thread(proc.wait, 5)


def local_server_command(platform: str | None = None) -> list[str]:
    """How a normal MCP client launches tiny-grounder on this computer: $TINY_GROUNDER, else a tiny-grounder
    executable (bundle folder or PATH), else ``uvx`` with the pinned release (README, "Install")."""
    platform = platform or sys.platform
    env = os.environ.get("TINY_GROUNDER", "").strip()
    if env:
        return shlex.split(env, posix=platform != "win32") + LOCAL_ARGS
    exe = paths.find_binary("tiny-grounder")
    if exe:
        return [exe, *LOCAL_ARGS]
    uvx = paths.find_binary("uvx") or "uvx"
    if platform == "win32":
        return [uvx, "--from", f"tiny-grounder[windows]=={TINY_GROUNDER_VERSION}", "tiny-grounder", *LOCAL_ARGS]
    return [uvx, f"tiny-grounder@{TINY_GROUNDER_VERSION}", *LOCAL_ARGS]


def local_platform(platform: str | None = None) -> str:
    return "windows" if (platform or sys.platform) == "win32" else "desktop"
