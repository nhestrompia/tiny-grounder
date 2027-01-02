"""report_blocked: end the task because it cannot or must not be finished (sign-in, permission, the user's wait)."""
from __future__ import annotations

from ..base import ALL, Skill, arg

SKILL = Skill("report_blocked", "End the task without finishing it: it needs a sign-in, a permission or a step the goal "
              "says not to take.", {"reason": arg("why it cannot be finished")}, ("reason",), (), platforms=ALL,
              kind="terminal", done_tag="blocked")
