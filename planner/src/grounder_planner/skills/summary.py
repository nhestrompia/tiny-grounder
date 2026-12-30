"""The compact state summary a skill-level model sees: names, never refs, and no raw receipts.

Built from the compact arm's element store (state.CompactState), which folds every receipt the skills produced:
the front window, the other open windows and apps, the elements most relevant to the goal (role, name, value,
flags), the lists on screen with a few rows, and text lines read so far.
"""
from __future__ import annotations

from typing import Any

from ..state import CompactState, short


def element_line(el: Any) -> str:
    bits = [el.role or "item", f'"{short(el.name, 70)}"']
    if el.value and el.value.strip().casefold() != el.name.strip().casefold():
        bits.append(f'= "{short(el.value, 80)}"')
    for flag in ("checked", "selected", "expanded", "focused"):
        if flag in el.flags:
            bits.append(f"{flag}={str(el.flags[flag]).lower()}")
    if el.flags.get("enabled") is False or el.flags.get("disabled") is True:
        bits.append("disabled")
    return "- " + " ".join(bits)


def render(state: CompactState, windows: dict[str, Any], max_elements: int = 30, max_facts: int = 14) -> str:
    lines: list[str] = []
    head = f'Front window: "{short(state.title, 80)}"' if state.title else "Front window: (none yet)"
    if state.url and state.platform == "web":
        head += f", url {short(state.url, 100)}"
    if state.current_folder:
        head += f", folder {short(state.current_folder, 100)}"
    lines.append(head)
    others = [t for t in windows if t != state.title][:10]
    if others:
        lines.append("Other open windows: " + ", ".join(f'"{short(t, 50)}"' for t in others))
    if state.apps and state.platform == "desktop":
        lines.append("Apps: " + ", ".join(state.apps[:14]))
    ranked = state.ranked()
    controls = [el for el in ranked if not el.is_fact and el.name][:max_elements]
    facts = [el for el in ranked if el.is_fact and el.name][:max_facts]
    if controls:
        lines.append("On screen (most relevant first):")
        lines += [element_line(el) for el in controls]
    if state.collections:
        cols = []
        for c in list(state.collections.values())[:5]:
            count = f" {c['total'] if c.get('total') is not None else c.get('seen')} rows" if (c.get("total") or c.get("seen")) else ""
            cols.append(f'"{short(c["name"], 40)}"{count}')
        lines.append("Lists: " + ", ".join(cols))
    if facts:
        lines.append("Text seen:")
        lines += [f"- {short(el.name, 160)}" for el in facts]
    return "\n".join(lines)
