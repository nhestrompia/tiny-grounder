"""The skill registry: every module under ``skills/library`` that exports ``SKILL``, plus the finish skill.

Built to grow to hundreds of skills: modules are discovered (no central list to edit), names must be unique, and
the per-platform list the model sees is filtered (and can be capped by a relevance ranking later).
"""
from __future__ import annotations

import importlib
import pkgutil
from functools import lru_cache
from typing import Any

from . import library
from .base import ALL, Skill

FINISH = "finish"
FINISH_STATUSES = ("completed", "answered")


class Registry:
    def __init__(self, skills: list[Skill]) -> None:
        self.by_name: dict[str, Skill] = {}
        for skill in skills:
            if skill.name in self.by_name or skill.name == FINISH:
                raise ValueError(f"duplicate skill name {skill.name!r}")
            self.by_name[skill.name] = skill

    def __contains__(self, name: str) -> bool:
        return name in self.by_name

    def get(self, name: str) -> Skill | None:
        return self.by_name.get(name)

    def for_platform(self, platform: str) -> list[Skill]:
        return [s for s in self.by_name.values() if platform in s.platforms]

    def names(self) -> list[str]:
        return list(self.by_name)


def finish_schema() -> dict[str, Any]:
    return {"type": "object", "properties": {
        "status": {"enum": list(FINISH_STATUSES)},
        "answer": {"anyOf": [{"type": "string", "maxLength": 300}, {"type": "null"}]}},
        "required": ["status", "answer"], "additionalProperties": False}


FINISH_LINE = ("finish(status, answer?) - End the task: status completed once a skill result is verified, or "
               "answered with the answer copied from a read result's evidence.")


def decision_schema(skills: list[Skill], flat: bool = False) -> dict[str, Any]:
    """One JSON object per turn: {"skill": <name>, "args": {...}}. ``flat=False``: one branch per skill with its own
    argument schema (a grammar for llama-server). ``flat=True``: the skill as an enum and args as any of the
    argument schemas, for providers that take no root anyOf (the planner validates the pairing afterwards)."""
    names = [s.name for s in skills] + [FINISH]
    arg_schemas = [s.args_schema() for s in skills] + [finish_schema()]
    if flat:
        unique: list[dict[str, Any]] = []
        for sch in arg_schemas:
            if sch not in unique:
                unique.append(sch)
        return {"type": "object", "properties": {"skill": {"enum": names}, "args": {"anyOf": unique}},
                "required": ["skill", "args"], "additionalProperties": False}
    branches = [{"type": "object", "properties": {"skill": {"const": n}, "args": sch}, "required": ["skill", "args"],
                 "additionalProperties": False} for n, sch in zip(names, arg_schemas)]
    return {"anyOf": branches}


def response_format(schema: dict[str, Any]) -> dict[str, Any]:
    return {"type": "json_schema", "json_schema": {"name": "skill_call", "strict": True, "schema": schema}}


@lru_cache(maxsize=1)
def load() -> Registry:
    skills: list[Skill] = []
    for info in sorted(pkgutil.iter_modules(library.__path__), key=lambda m: m.name):
        module = importlib.import_module(f"{library.__name__}.{info.name}")
        skill = getattr(module, "SKILL", None)
        if isinstance(skill, Skill):
            skills.append(skill)
    return Registry(skills)


__all__ = ["ALL", "FINISH", "FINISH_LINE", "FINISH_STATUSES", "Registry", "decision_schema", "finish_schema", "load",
           "response_format"]
