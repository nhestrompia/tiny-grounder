"""ask_user: stop and ask the user a question (several items match, or the goal says to wait for them)."""
from __future__ import annotations

from ..base import ALL, Skill, arg

SKILL = Skill("ask_user", "Stop and ask the user a question: several items could be meant, or the goal says to wait "
              "for their go-ahead.", {"question": arg("the question, naming the candidates")}, ("question",), (),
              platforms=ALL, kind="terminal", done_tag="blocked")
