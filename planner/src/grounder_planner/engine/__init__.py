"""grounder-voice engine: the long-running local daemon the desktop app talks to (``grounder-voice serve``).

It owns the whole stack (llama-server, the TinyASR helper, the listening engine, the tiny-grounder MCP server) and
speaks protocol v1 over a loopback WebSocket (docs/voice-engine-protocol.md).
"""
from __future__ import annotations

ENGINE_VERSION = "0.1.0"
PROTOCOL = 1
