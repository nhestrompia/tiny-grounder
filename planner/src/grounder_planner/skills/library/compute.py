"""compute: deterministic arithmetic over the numbers the latest read returned. The model picks the operation; the
planner does the arithmetic (small models add badly)."""
from __future__ import annotations

import re
from typing import Any

from ..base import ALL, Attempt, Skill, SkillContext, arg

OPS = ("sum", "count", "difference", "min", "max", "average", "product")
NUMBER = re.compile(r"(?<![\w.])-?\d+(?:,\d{3})*(?:\.\d+)?(?![\w.])")


def values(text: str, lines_with: str = "", lines_without: str = "") -> tuple[list[str], list[float]]:
    """The kept lines and the last number on each (a ledger or list line ends in its value: "toner: 232")."""
    kept, nums = [], []
    for line in text.replace("\r", "\n").split("\n"):
        line = line.strip()
        if not line:
            continue
        if lines_with and lines_with.casefold() not in line.casefold():
            continue
        if lines_without and lines_without.casefold() in line.casefold():
            continue
        kept.append(line)
        found = NUMBER.findall(line)
        if found:
            nums.append(float(found[-1].replace(",", "")))
    return kept, nums


def shown(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:.6g}"


async def run(ctx: SkillContext, a: dict[str, Any]) -> None:
    if not ctx.evidence:
        ctx.fail("no_read", "nothing has been read yet: read the lines first (read_value or read_rows)", final=True)
    op = a["op"]
    filters = {}
    for key in ("lines_with", "lines_without"):
        value = (a.get(key) or "").strip()
        if "\n" in value:
            # several lines pasted as a filter are the data itself, not a filter: compute over the read
            ctx.notes.append(f"{key} held several lines; ignored (it filters lines by a short text)")
            value = ""
        filters[key] = value
    kept, nums = values(ctx.evidence[-1], filters["lines_with"], filters["lines_without"])
    if not kept and (filters["lines_with"] or filters["lines_without"]):
        ctx.fail("no_lines", f"no line of the latest read passes the filter (lines_with={filters['lines_with']!r}, "
                 f"lines_without={filters['lines_without']!r}): use a short text from the lines, or no filter", final=True)
    if op == "count":
        result: float = len(kept)
    elif not nums:
        ctx.fail("no_numbers", "the latest read has no numbers on the kept lines", final=True)
    elif op == "sum":
        result = sum(nums)
    elif op == "difference":
        if len(nums) != 2:
            ctx.fail("needs_two", f"difference needs exactly two numbers, the kept lines hold {len(nums)}: narrow them "
                     "with lines_with", final=True)
        result = nums[0] - nums[1]
    elif op == "min":
        result = min(nums)
    elif op == "max":
        result = max(nums)
    elif op == "average":
        result = sum(nums) / len(nums)
    else:
        result = 1.0
        for n in nums:
            result *= n
    terms = " + ".join(shown(n) for n in nums) if op == "sum" else ", ".join(shown(n) for n in nums)
    text = f"{op} = {shown(result)}" + (f" ({terms})" if op != "count" else f" ({len(kept)} line(s))")
    ctx.read(text)
    ctx.data.update(result=shown(result), op=op, count=len(nums) if op != "count" else len(kept), text=text)


async def check(ctx: SkillContext, a: dict[str, Any]) -> tuple[bool | None, str]:
    return None, ctx.data.get("text", "")


SKILL = Skill(
    "compute", "Do arithmetic over the numbers in the latest read (the last number on each line): sum, count of "
    "lines, difference of two, min, max, average, product. Write its result; never add numbers yourself.",
    {"op": arg("the operation", enum=list(OPS)), "lines_with": arg("only lines containing this text"),
     "lines_without": arg("skip lines containing this text")},
    ("op",), (Attempt("compute", run),), check, platforms=ALL, kind="read")
