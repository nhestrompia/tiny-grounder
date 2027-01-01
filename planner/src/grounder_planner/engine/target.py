"""The engine's MCP session to its target: grounder-voice's Runner (one session, reconnect once on a drop), with the
local target's command passed as an argv list (Windows paths don't survive a POSIX shlex round trip).

* ``local``: tiny-grounder launched on this computer as any MCP client launches it (services.local_server_command).
* ``mac-vm`` / ``win-vm``: development; tools/vm_mcp.py --session relays to tiny-grounder in the VM under its lock.
"""
from __future__ import annotations

import time
from typing import Any

from ..assistant.cli import Runner, TrackedClient


class EngineRunner(Runner):
    async def connect(self) -> float:
        argv = getattr(self.args, "server_argv", None)
        if not argv:
            return await super().connect()
        started = time.monotonic()
        self.client = TrackedClient(list(argv))
        await self.client.start()
        return round((time.monotonic() - started) * 1000, 1)

    async def request(self, text: str) -> dict[str, Any]:
        return await super().request(text)
