"""Compact UI grounding for agents: `find` and `snapshot` with a pluggable ranker."""

__all__ = ["Hit", "UIGrounder", "format_lines", "make_ranker"]


def __getattr__(name: str):
    if name in {"Hit", "UIGrounder", "format_lines"}:
        from grounder_tool import api

        return getattr(api, name)
    if name == "make_ranker":
        from grounder_tool.rankers import make_ranker

        return make_ranker
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
