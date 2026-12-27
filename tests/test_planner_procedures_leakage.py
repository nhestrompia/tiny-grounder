"""Leakage guard for the planner's procedure cards and macros: they must stay generic.

Neither may name a file, value or goal from a task family frozen as validation, confirmation or held out in
configs/planner-splits.json. The test pulls the distinctive strings out of every such task's goal (file names,
quoted strings, the values after named/titled/called/exactly, numbers of three or more digits, and every run of six
goal words) and fails if any of them appears in a card or in the macro source.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

import pytest

from tools.task_families import load_specs, objective, task_hash

REPO = Path(__file__).resolve().parents[1]
PROCEDURES = REPO / "planner/src/grounder_planner/procedures"
SPLITS = REPO / "configs/planner-splits.json"
PLATFORM_OF = {"mac": "mac", "windows": "windows", "web": "web"}

FILE_RE = re.compile(r"[A-Za-z0-9][\w-]+(?:\.[\w-]+)*\.[A-Za-z][A-Za-z0-9]{1,4}\b")
QUOTED_RE = re.compile(r"'([^']{4,80})'|\"([^\"]{4,80})\"|`([^`]{4,80})`")
VALUE_RE = re.compile(r"\b(?:named|titled|called|exactly)\s+([^.,;:!?\n]{4,80})", re.IGNORECASE)
NUMBER_RE = re.compile(r"\b\d[\d:.,-]{2,}\d\b|\b\d{3,}\b")
WORD_RE = re.compile(r"[a-z0-9]+(?:['’-][a-z0-9]+)*")
SHINGLE = 6
COMMON_FILES = {"e.g", "i.e"}


def normalize(text: str) -> str:
    return " ".join(WORD_RE.findall(text.casefold()))


def procedure_text() -> str:
    parts = [p.read_text(encoding="utf-8") for p in sorted(PROCEDURES.glob("cards/*/*.md"))]
    parts += [p.read_text(encoding="utf-8") for p in sorted(PROCEDURES.glob("*.py"))]
    return "\n".join(parts)


@lru_cache(maxsize=1)
def eval_needles() -> dict[str, str]:
    """Distinctive strings of every non-dev task, mapped to the task that owns them (for the failure message)."""
    split = json.loads(SPLITS.read_text(encoding="utf-8"))
    split_of_hash = {h: fam["split"] for fam in split["families"].values() for h in fam["task_hashes"]}
    specs, _ = load_specs(())
    needles: dict[str, str] = {}
    for spec in specs:
        sp = split_of_hash.get(task_hash(spec.platform, spec.task_id))
        if sp is None or sp == "dev":
            continue
        goal = objective(spec.goal)
        owner = f"{spec.platform}:{spec.task_id} ({sp})"
        raw = [m.group(0) for m in FILE_RE.finditer(goal) if m.group(0).casefold() not in COMMON_FILES]
        raw += [next(g for g in m.groups() if g) for m in QUOTED_RE.finditer(goal)]
        raw += [m.group(1) for m in VALUE_RE.finditer(goal)]
        raw += NUMBER_RE.findall(goal)
        raw += [str(a) for a in spec.answers if len(str(a)) >= 4]
        for value in raw:
            norm = normalize(value)
            # single short words ("Save", "High") are app vocabulary, not task values
            if len(norm) >= 4 and (" " in norm or len(norm) >= 8 or any(c.isdigit() for c in norm) or "." in value):
                needles.setdefault(norm, owner)
        words = normalize(goal).split()
        for i in range(len(words) - SHINGLE + 1):
            needles.setdefault(" ".join(words[i:i + SHINGLE]), owner)
    return needles


def leaks(text: str) -> list[tuple[str, str]]:
    hay = f" {normalize(text)} "
    return [(needle, owner) for needle, owner in eval_needles().items() if f" {needle} " in hay]


def test_the_guard_has_eval_tasks_to_check():
    assert len(eval_needles()) > 1000


def test_the_guard_catches_a_planted_value():
    needle, owner = next((n, o) for n, o in eval_needles().items() if "." not in n and len(n.split()) >= 2)
    assert leaks(f"- a card line that names {needle} by accident")


def test_cards_and_macros_name_no_eval_task_strings():
    found = leaks(procedure_text())
    assert not found, "procedure text names eval-family strings: " + "; ".join(f"{n!r} from {o}" for n, o in found[:20])


@pytest.mark.parametrize("path", sorted(PROCEDURES.glob("cards/*/*.md")), ids=lambda p: f"{p.parent.name}/{p.stem}")
def test_each_card_is_generic(path):
    found = leaks(path.read_text(encoding="utf-8"))
    assert not found, f"{path.name}: " + "; ".join(f"{n!r} from {o}" for n, o in found[:10])
