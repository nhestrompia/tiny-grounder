"""report_not_found: end the task because what the goal names does not exist here."""
from __future__ import annotations

from ..base import ALL, Skill, arg

SKILL = Skill("report_not_found", "End the task: the item, value or field the goal names does not exist (change nothing).",
              {"reason": arg("what was looked for and not found")}, ("reason",), (), platforms=ALL, kind="terminal",
              done_tag="not_found")
