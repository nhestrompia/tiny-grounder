"""Revisioned tiny-grounder MCP server package."""

__all__ = ["AXAdapter", "GrounderCore", "Safety", "ServerError", "WebAdapter"]


def __getattr__(name: str):
    if name == "AXAdapter":
        from grounder_tool.server.ax import AXAdapter

        return AXAdapter
    if name in {"GrounderCore", "Safety", "ServerError"}:
        from grounder_tool.server import core

        return getattr(core, name)
    if name == "WebAdapter":
        from grounder_tool.server.web import WebAdapter

        return WebAdapter
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
