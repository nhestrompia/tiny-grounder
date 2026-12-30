"""Leakage guard for the planner's skill library: skills are generic UI patterns, never task scripts.

1. No skill module, skill description or the skills-mode prompt may name a file, value or goal phrase from a task
   family frozen as validation, confirmation or held out in configs/planner-splits.json (the same needles as the
   procedure-card guard: file names, quoted strings, values after named/titled/called/exactly, numbers of three or
   more digits, known answers, and every run of six goal words).
2. Stricter than the cards: the skills were built from the dev tasks, so they must not name the dev tasks' own
   values either (file names, quoted strings, named values, answers). A skill that only works for one task fails here.
"""
from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path

from tests.test_planner_procedures_leakage import (
    COMMON_FILES, FILE_RE, QUOTED_RE, VALUE_RE, eval_needles, leaks, normalize,
)
from tools.task_families import load_specs, objective

REPO = Path(__file__).resolve().parents[1]
PLANNER_SRC = REPO / "planner/src"
SKILLS = PLANNER_SRC / "grounder_planner/skills"
SESSION = PLANNER_SRC / "grounder_planner/skills_session.py"


def skill_sources() -> dict[str, str]:
    files = sorted(SKILLS.glob("*.py")) + sorted(SKILLS.glob("library/*.py")) + [SESSION]
    return {str(p.relative_to(REPO)): p.read_text(encoding="utf-8") for p in files}


def skill_descriptions() -> str:
    if str(PLANNER_SRC) not in sys.path:
        sys.path.insert(0, str(PLANNER_SRC))
    from grounder_planner.skills import load
    from grounder_planner.skills_session import skills_prompt

    reg = load()
    lines = [s.line() for s in reg.by_name.values()]
    lines += [str(spec.get("description", "")) for s in reg.by_name.values() for spec in s.properties.values()]
    prompts = [skills_prompt(p, lines) for p in ("macos", "windows", "web")]
    return "\n".join(lines + prompts)


@lru_cache(maxsize=1)
def dev_needles() -> dict[str, str]:
    """Distinctive values of every task goal (dev included): file names, quoted strings, named values, answers."""
    specs, _ = load_specs(())
    out: dict[str, str] = {}
    for spec in specs:
        goal = objective(spec.goal)
        raw = [m.group(0) for m in FILE_RE.finditer(goal) if m.group(0).casefold() not in COMMON_FILES]
        raw += [next(g for g in m.groups() if g) for m in QUOTED_RE.finditer(goal)]
        raw += [m.group(1) for m in VALUE_RE.finditer(goal)]
        raw += [str(a) for a in spec.answers if len(str(a)) >= 4]
        for value in raw:
            norm = normalize(value)
            if len(norm) >= 6 and (" " in norm or "-" in norm or any(c.isdigit() for c in norm)):
                out.setdefault(norm, f"{spec.platform}:{spec.task_id}")
    return out


def distinctive(needle: str) -> bool:
    """A single plain word ("documents", "default") is UI vocabulary every skill may use; values have a space, a
    hyphen or a digit (file names normalise to "name ext")."""
    return " " in needle or "-" in needle or any(c.isdigit() for c in needle)


def skill_leaks(text: str) -> list[tuple[str, str]]:
    return [(n, o) for n, o in leaks(text) if distinctive(n)]


def dev_leaks(text: str) -> list[tuple[str, str]]:
    hay = f" {normalize(text)} "
    return [(n, o) for n, o in dev_needles().items() if f" {n} " in hay]


def test_the_guards_have_tasks_to_check():
    assert len(eval_needles()) > 1000 and len(dev_needles()) > 200


def test_the_eval_guard_catches_a_planted_value():
    needle = next(n for n in eval_needles() if " " in n)
    assert skill_leaks(f"# a skill that special-cases {needle}")


def test_the_dev_guard_catches_a_planted_value():
    needle = next(n for n in dev_needles() if "." in n or " " in n)
    assert dev_leaks(f"# a skill that special-cases {needle}")


def test_skill_code_names_no_eval_task_strings():
    for path, text in skill_sources().items():
        found = skill_leaks(text)
        assert not found, f"{path} names eval-family strings: " + "; ".join(f"{n!r} from {o}" for n, o in found[:10])


def test_skill_descriptions_and_prompt_name_no_eval_task_strings():
    found = skill_leaks(skill_descriptions())
    assert not found, "skill descriptions name eval-family strings: " + "; ".join(f"{n!r} from {o}" for n, o in found[:10])


def test_skills_name_no_task_values_at_all():
    texts = {**skill_sources(), "descriptions": skill_descriptions()}
    for path, text in texts.items():
        found = dev_leaks(text)
        assert not found, f"{path} names task values: " + "; ".join(f"{n!r} from {o}" for n, o in found[:10])


# ---------------------------------------------------------------- comments and docstrings across planner/src

SPLITS = REPO / "configs/planner-splits.json"
PLAIN_PHRASES = {"one word"}  # ordinary English that one goal happens to contain


def comment_texts() -> dict[str, list[tuple[int, str]]]:
    """Every comment and docstring in planner/src, by file: where a past run is described, it must stay generic."""
    import io
    import tokenize

    out: dict[str, list[tuple[int, str]]] = {}
    for path in sorted(PLANNER_SRC.rglob("*.py")):
        found = []
        for tok in tokenize.generate_tokens(io.StringIO(path.read_text(encoding="utf-8")).readline):
            if tok.type == tokenize.COMMENT or (tok.type == tokenize.STRING
                                                and tok.string.lstrip("rbuRBU").startswith(('"""', "'''"))):
                found.append((tok.start[0], tok.string))
        out[str(path.relative_to(REPO))] = found
    return out


@lru_cache(maxsize=1)
def task_id_pattern():
    import json
    import re

    splits = json.loads(SPLITS.read_text(encoding="utf-8"))
    families = set(splits["families"])
    for block in splits.get("appended", []):
        families |= set(block.get("families", []))
    ids = {f.split(":")[-1] for f in families}
    # comments drop the short family prefix ("wpf-", "fx-", "v7-")
    ids |= {i.split("-", 1)[1] for i in ids if "-" in i and len(i.split("-", 1)[0]) <= 4}
    ids = {i for i in ids if "-" in i and len(i) >= 8}
    alternatives = "|".join(sorted(map(re.escape, ids), key=len, reverse=True))
    return re.compile(rf"(?<![\w-])(?:{alternatives})(?:-\d+)?(?![\w-])", re.I), len(ids)


def test_the_comment_guard_has_task_ids_and_catches_a_planted_one():
    pattern, count = task_id_pattern()
    assert count > 500
    assert pattern.search("# finder-copy-three-windows looped here") and pattern.search("(npp-replace-2 stalled)")
    assert not pattern.search("# a dev run looped here")


def test_planner_comments_name_no_task_ids():
    pattern, _ = task_id_pattern()
    found = [f"{path}:{line}: {m.group(0)}" for path, toks in comment_texts().items() for line, text in toks
             for m in pattern.finditer(text)]
    assert not found, "comments name task ids (describe the run generically): " + "; ".join(found[:10])


def test_planner_comments_name_no_task_values():
    found = [f"{path}:{line}: {n!r} from {o}" for path, toks in comment_texts().items() for line, text in toks
             for n, o in dev_leaks(text) if n not in PLAIN_PHRASES]
    assert not found, "comments name task values (use generic examples): " + "; ".join(found[:10])
