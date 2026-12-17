"""MCP stdio runner with a compressed linked-scan budget for continuation tests."""

from __future__ import annotations

import sys

from grounder_tool.server import mcp_app, query_api

_original_attach_linked_results = query_api.attach_linked_results


def _compressed_budget_attach(*args, **kwargs):
    budget = float(kwargs.get("time_budget_seconds", 0.45))
    kwargs["time_budget_seconds"] = min(budget, 0.45)
    return _original_attach_linked_results(*args, **kwargs)


query_api.attach_linked_results = _compressed_budget_attach


if __name__ == "__main__":
    raise SystemExit(mcp_app.main())
