"""Windows benchmark entry point for the shared uniform MCP proxy.

The implementation deliberately stays in demo.macapps.proxy: it has no macOS-specific transport or schema logic.
Windows supplies a different child command (demo/winapps/tcp_stdio.py) connected to the interactive-session
bridge in demo/winapps/vm.py.
"""
from __future__ import annotations

from demo.macapps.proxy import main


if __name__ == "__main__":
    raise SystemExit(main())
