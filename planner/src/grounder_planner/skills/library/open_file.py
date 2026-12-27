"""open_file: open a file through the front app's Open panel by its complete path."""
from __future__ import annotations

from typing import Any

from ...procedures.macros import m_open_file
from ..common import named_file_check
from ..base import DESKTOP, Attempt, Skill, SkillContext, arg


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    await m_open_file(ctx, {"path": a["path"]})


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    return await named_file_check(ctx, a["path"])


SKILL = Skill("open_file", "Open a file in the front app through its Open panel, by its complete path (~ allowed).",
              {"path": arg("the file's complete path")}, ("path",), (Attempt("open_panel", run),), check, platforms=DESKTOP)
