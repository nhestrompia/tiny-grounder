"""Visible-identity metadata used to rebind references across page revisions."""

from __future__ import annotations

from typing import Any
import re

from grounder.records import Element, Page


def canonical_label(value: Any) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).split())


def row_context_for_element(page: Page | None, element: Element) -> dict[str, Any] | None:
    if page is None:
        return None
    for collection in page.collections:
        for index, row in enumerate(collection.rows, 1):
            cell_hit = any(cell.ref == element.id for cell in row.cells)
            if element.id not in row.actions and not cell_hit:
                continue
            first_text = next((cell.text for cell in row.cells if cell.text), "")
            return {
                "collection": collection.id,
                "collection_label": collection.label,
                "row": index,
                "row_key": row.key,
                "row_text": first_text[:120],
            }
    return None


def identity_metadata(page: Page | None, element: Element) -> dict[str, Any]:
    row = row_context_for_element(page, element)
    return {
        "role": element.role,
        "label": element.text,
        "context": element.context,
        "href": element.href,
        "tag": element.tag,
        "group": element.group,
        **({"row": row} if row else {}),
    }


def _volatile_tail_match(old: str, new: str) -> bool:
    """True when two labels differ only in a trailing word or two — the signature of value-displaying
    controls (Qt comboboxes serialize as '<label> <current value>', so the very mutation the control
    exists to perform rewrites its own name and kills every identity proof keyed on the full label).
    The comparison is word-based: value substitutions rarely share a clean character prefix
    ('ask' vs 'always'). Requires enough shared leading words to constitute a label stem and short
    divergent tails on both sides, so genuinely different controls ('New folder' vs 'New folder
    options') do not collapse into one identity.
    """
    if not old or not new or old == new:
        return False
    old_words, new_words = old.split(), new.split()
    shared = 0
    for a, b in zip(old_words, new_words):
        if a != b:
            break
        shared += 1
    if shared == 0:
        return False
    shared_chars = sum(len(w) for w in old_words[:shared])
    old_tail = old_words[shared:]
    new_tail = new_words[shared:]
    if not old_tail or not new_tail:
        # one side is a strict prefix of the other — containment scoring already covers that case
        return False
    return shared_chars >= 12 and len(old_tail) <= 2 and len(new_tail) <= 2


def _label_score(stale: Element, current: Element) -> float:
    old = canonical_label(stale.text)
    new = canonical_label(current.text)
    if old == new:
        return 35.0
    if old and new and (old in new or new in old):
        return 22.0
    return 0.0


def _row_identity_changed(old: dict[str, Any], new: dict[str, Any] | None) -> bool:
    keys = [key for key in ("row_key", "row_text") if old.get(key)]
    return bool(keys) and all(old.get(key) != (new or {}).get(key) for key in keys)


def _row_score(old: dict[str, Any] | None, new: dict[str, Any] | None) -> float:
    if not old:
        return 0.0
    if _row_identity_changed(old, new):
        return -100.0  # a row-scoped control must never rebind to a different item's row
    if not new:
        return 0.0
    score = 0.0
    if old.get("collection") == new.get("collection"):
        score += 5.0
    if old.get("row_key") == new.get("row_key"):
        score += 8.0
    if old.get("row_text") and old.get("row_text") == new.get("row_text"):
        score += 8.0
    if old.get("row") == new.get("row"):
        score += 3.0
    return min(score, 20.0)


# Roles whose accessible name carries the control's own current value: the mutation they exist
# to perform rewrites their name, so a value change must not cost them their identity proof.
VALUE_DISPLAY_ROLES = {"combobox", "spinbox", "slider", "edit", "textbox", "searchbox"}


def identity_score(page: Page | None, stale: Element, metadata: dict[str, Any], current: Element) -> float:
    if stale.role != current.role:
        return 0.0
    label = _label_score(stale, current)
    if not label and _volatile_tail_match(canonical_label(stale.text), canonical_label(current.text)):
        # Scored near-exact for value-displaying roles: the shared-stem requirement is the selective
        # evidence, and the divergent tail is the control's own value — volatile by design, not noise.
        label = 32.0 if str(stale.role or "").casefold() in VALUE_DISPLAY_ROLES else 18.0
    if not label:
        return 0.0
    score = 25.0 + label
    if stale.href and stale.href == current.href:
        score += 25.0
    elif not stale.href and not current.href:
        score += 8.0
    if canonical_label(stale.context) and canonical_label(stale.context) == canonical_label(current.context):
        score += 8.0
    if stale.group or current.group:
        if stale.group == current.group:
            score += 5.0
        else:
            score -= 15.0
    score += _row_score(metadata.get("row"), row_context_for_element(page, current))
    return score


def ranked_identity_candidates(page: Page | None, stale: Element, metadata: dict[str, Any]) -> list[tuple[float, Element]]:
    if page is None:
        return []
    ranked = [
        (identity_score(page, stale, metadata, element), element)
        for element in page.elements
        if element.node_id
    ]
    return sorted((item for item in ranked if item[0] >= 78.0), key=lambda item: item[0], reverse=True)


def best_identity_candidate(page: Page | None, stale: Element, metadata: dict[str, Any]) -> tuple[Element | None, list[tuple[float, Element]]]:
    ranked = ranked_identity_candidates(page, stale, metadata)
    if not ranked:
        return None, ranked
    best = ranked[0][0]
    winners = [element for score, element in ranked if score == best]
    if len(winners) != 1:
        return None, ranked
    if len(ranked) > 1 and best - ranked[1][0] < 8.0:
        return None, ranked
    return winners[0], ranked
