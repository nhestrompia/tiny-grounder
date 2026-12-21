"""Pure deterministic page-record diffs for action replies."""

from __future__ import annotations

import json
from typing import Any

from grounder.records import Collection, Element, Page, Row

DEFAULT_DIFF_CAP = 40
SELECTION_DIFF_CAP = 10
PAGE_REPLACEMENT_MIN_ELEMENTS = 8
PAGE_REPLACEMENT_OVERLAP_RATIO = 0.5

WATCHED_ELEMENT_FIELDS = ("role", "text", "context", "enabled", "checked", "selected", "expanded", "value", "href", "group")
STATE_FIELDS = ("selected", "checked", "expanded", "value")

RowIdentity = tuple[str, str]


def element_diff_item(element: Element) -> dict[str, Any]:
    return {
        "node_id": element.node_id or str(element.id),
        "role": element.role,
        "label": element.text,
        "context": element.context,
    }


def element_key(element: Element) -> str:
    return element.node_id or f"id-{element.id}"


def row_identity(row: Row) -> RowIdentity:
    """Collection rows are keyed by key quality and key; position keys alone are not meaningful."""
    return (row.key_quality, row.key)


def public_row_key(identity: RowIdentity) -> dict[str, str]:
    quality, key = identity
    return {"key_quality": quality, "key": key}


def _changed_element_fields(before: Element, after: Element) -> dict[str, Any]:
    changes = {}
    for field_name in WATCHED_ELEMENT_FIELDS:
        old_value, new_value = getattr(before, field_name), getattr(after, field_name)
        if old_value != new_value:
            changes[field_name] = {"before": old_value, "after": new_value}
    return changes


def _slim_cell_value(value: tuple[Any, ...] | None) -> Any:
    if value is None:
        return None
    text, number, unit, state = value
    out: dict[str, Any] = {"text": text}
    if number is not None:
        out["value"] = number
    if unit:
        out["unit"] = unit
    if state:
        out["state"] = state
    if len(out) == 1:
        return text


def _semantic_element_keys(elements: list[Element]) -> dict[str, Element]:
    """Identity keys for positional native dumps whose numeric node ids shift after insertion.

    The key uses the visible entity, not dynamic state or traversal position. Exact duplicate siblings keep
    their relative occurrence order; such duplicates are inherently ambiguous, but unrelated insertions do
    not renumber every other control the way positional AX ids do.
    """
    occurrences: dict[tuple[str, str, str, str, str], int] = {}
    out: dict[str, Element] = {}
    for element in elements:
        # Editable AX controls often mirror their mutable value into `text`; using that mirrored value
        # as identity would turn every successful edit into a remove+add pair. When text differs from
        # value it is usually the stable accessible label and remains useful identity.
        mutable_mirror = element.role in {"textbox", "searchbox", "combobox", "spinbutton"} and element.text == str(element.value or "")
        identity_text = "" if mutable_mirror else element.text
        base = (element.role, identity_text, element.tag, element.href, element.group)
        occurrences[base] = occurrences.get(base, 0) + 1
        key = json.dumps([*base, occurrences[base]], separators=(",", ":"))
        out[key] = element
    return out


def _collection_diff(before_collections: dict[str, Collection], after_collections: dict[str, Collection]) -> list[dict[str, Any]]:
    collection_changes = []
    for cid in sorted(set(before_collections) | set(after_collections)):
        old_c, new_c = before_collections.get(cid), after_collections.get(cid)
        if old_c is None:
            collection_changes.append({
                "collection": cid,
                "type": "added",
                "row_count": len(new_c.rows) if new_c else 0,
            })
            continue
        if new_c is None:
            collection_changes.append({"collection": cid, "type": "removed", "row_count": len(old_c.rows)})
            continue
        entry: dict[str, Any] = {"collection": cid, "type": "changed"}
        if old_c.filter != new_c.filter:
            entry["filter"] = {"before": old_c.filter, "after": new_c.filter}
        if old_c.sort != new_c.sort:
            entry["sort"] = {"before": old_c.sort, "after": new_c.sort}
        if len(old_c.rows) != len(new_c.rows):
            entry["row_count"] = {"before": len(old_c.rows), "after": len(new_c.rows)}
        old_rows = {row_identity(row): row for row in old_c.rows}
        new_rows = {row_identity(row): row for row in new_c.rows}
        added_rows = sorted(set(new_rows) - set(old_rows))
        removed_rows = sorted(set(old_rows) - set(new_rows))
        row_changes = []
        for identity in sorted(set(old_rows) & set(new_rows)):
            old_row, new_row = old_rows[identity], new_rows[identity]
            fields = {}
            for attr in ("selected", "expanded", "unvisited"):
                if getattr(old_row, attr) != getattr(new_row, attr):
                    fields[attr] = {"before": getattr(old_row, attr), "after": getattr(new_row, attr)}
            old_cells = {cell.column: cell for cell in old_row.cells}
            new_cells = {cell.column: cell for cell in new_row.cells}
            cell_changes = {}
            for column in sorted(set(old_cells) | set(new_cells)):
                old_cell, new_cell = old_cells.get(column), new_cells.get(column)
                old_value = None if old_cell is None else (old_cell.text, old_cell.value, old_cell.unit, old_cell.state)
                new_value = None if new_cell is None else (new_cell.text, new_cell.value, new_cell.unit, new_cell.state)
                if old_value != new_value:
                    # Receipts repeat every diff in every later model turn, so cell evidence is
                    # serialized as just the values that carry information instead of the raw
                    # (text, value, unit, state) tuple padded with nulls and empty objects.
                    cell_changes[column] = {"before": _slim_cell_value(old_value), "after": _slim_cell_value(new_value)}
            if cell_changes:
                fields["cells"] = cell_changes
            if fields:
                quality, key = identity
                row_changes.append({"row_key": key, "key_quality": quality, "changes": fields})
        if added_rows or removed_rows or row_changes:
            entry.update({
                "added_rows": [public_row_key(identity) for identity in added_rows],
                "removed_rows": [public_row_key(identity) for identity in removed_rows],
                "changed_rows": row_changes,
            })
        if len(entry) > 2:
            collection_changes.append(entry)
    return collection_changes


def _metadata_entries(before: Page, after: Page, before_meta: dict[str, Any], after_meta: dict[str, Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    old_url = before_meta.get("url", before.url)
    new_url = after_meta.get("url", after.url)
    old_title = before_meta.get("title", before.title)
    new_title = after_meta.get("title", after.title)
    if old_url != new_url:
        entries.append({"type": "page_url_changed", "before": old_url, "after": new_url})
    if old_title != new_title:
        entries.append({"type": "page_title_changed", "before": old_title, "after": new_title})
    old_dialog = (before_meta.get("dialog_count", 0), before_meta.get("dialog_text", ""))
    new_dialog = (after_meta.get("dialog_count", 0), after_meta.get("dialog_text", ""))
    if old_dialog != new_dialog:
        entries.append({
            "type": "dialog_changed",
            "before": {"count": old_dialog[0], "text": old_dialog[1]},
            "after": {"count": new_dialog[0], "text": new_dialog[1]},
        })
    old_alerts = set(before_meta.get("alerts") or [])
    for text in after_meta.get("alerts") or []:
        if text not in old_alerts:
            entries.append({"type": "alert_added", "text": text})
    return entries


def _sort_key(item: tuple[int, str, dict[str, Any]]) -> tuple[int, str, str]:
    priority, key, entry = item
    return (priority, key, json.dumps(entry, sort_keys=True, default=str))


def _entry_priority(entry: dict[str, Any]) -> int:
    kind = entry.get("type", "")
    if kind == "page_replaced":
        return 0
    if kind == "page_url_changed":
        return 10
    if kind == "page_title_changed":
        return 11
    if kind in {"dialog_changed", "alert_added"}:
        return 20
    if kind == "element_changed" and any(field in entry.get("changes", {}) for field in STATE_FIELDS):
        return 30
    if kind == "changed" and "collection" in entry and any(field in entry for field in ("filter", "sort", "row_count")):
        return 40
    if kind in {"added", "removed"} and "collection" in entry:
        return 45
    if kind == "element_changed":
        return 50
    if kind == "element_added":
        return 60
    return 70


def _entry_key(entry: dict[str, Any]) -> str:
    return str(entry.get("node_id") or entry.get("collection") or entry.get("type") or "")


def _is_page_replacement(before_elements: dict[str, Element], after_elements: dict[str, Element]) -> bool:
    total = max(len(before_elements), len(after_elements))
    if total < PAGE_REPLACEMENT_MIN_ELEMENTS:
        return False
    overlap = len(set(before_elements) & set(after_elements)) / total
    return overlap < PAGE_REPLACEMENT_OVERLAP_RATIO


def diff_pages(
    before: Page,
    after: Page,
    cap: int = DEFAULT_DIFF_CAP,
    *,
    before_meta: dict[str, Any] | None = None,
    after_meta: dict[str, Any] | None = None,
    semantic_elements: bool = False,
) -> dict[str, Any]:
    """Return exact field-level changes with high-signal entries ordered before payload churn.

    Counts always describe the complete diff. Entries are ordered by priority class, then stable key: page
    replacement/URL/title, dialogs and alerts, selection/checked/value state, collection filter/sort/row-count,
    then remaining element churn. When most node identities changed, element churn collapses into one
    `page_replaced` entry carrying the new title/URL and full counts.
    """
    before_meta = before_meta or {}
    after_meta = after_meta or {}
    if semantic_elements:
        before_elements = _semantic_element_keys(before.elements)
        after_elements = _semantic_element_keys(after.elements)
    else:
        before_elements = {element_key(e): e for e in before.elements}
        after_elements = {element_key(e): e for e in after.elements}
    added_keys = sorted(set(after_elements) - set(before_elements))
    removed_keys = sorted(set(before_elements) - set(after_elements))
    changed = []
    for key in sorted(set(before_elements) & set(after_elements)):
        changes = _changed_element_fields(before_elements[key], after_elements[key])
        if changes:
            changed.append({**element_diff_item(after_elements[key]), "changes": changes})

    collection_changes = _collection_diff(
        {collection.id: collection for collection in before.collections},
        {collection.id: collection for collection in after.collections},
    )
    changed_count = len(added_keys) + len(removed_keys) + len(changed) + len(collection_changes)
    metadata_entries = _metadata_entries(before, after, before_meta, after_meta)

    entries: list[dict[str, Any]] = []
    entries.extend(metadata_entries)
    entries.extend({"type": "element_added", **element_diff_item(after_elements[key])} for key in added_keys)
    entries.extend({"type": "element_removed", **element_diff_item(before_elements[key])} for key in removed_keys)
    entries.extend({"type": "element_changed", **item} for item in changed)
    entries.extend(collection_changes)

    page_replaced = _is_page_replacement(before_elements, after_elements)
    if page_replaced:
        entries = [
            *metadata_entries,
            {
                "type": "page_replaced",
                "url": after.url,
                "title": after.title,
                "counts": {
                    "elements_before": len(before_elements),
                    "elements_after": len(after_elements),
                    "elements_added": len(added_keys),
                    "elements_removed": len(removed_keys),
                    "elements_changed": len(changed),
                    "collections_changed": len(collection_changes),
                },
            },
        ]

    prioritised = sorted(
        [(_entry_priority(entry), _entry_key(entry), entry) for entry in entries],
        key=_sort_key,
    )
    ordered_entries = [entry for _priority, _key, entry in prioritised]
    selection_changes = [
        item for item in changed
        if any(field in item["changes"] for field in STATE_FIELDS)
    ]
    emitted_entries = ordered_entries[:cap]
    # State changes the capped entry list already shows are not repeated in selection_changes; the
    # selection view only carries what truncation would otherwise hide, so no information is lost.
    emitted_nodes = {
        entry["node_id"] for entry in emitted_entries
        if entry.get("type") == "element_changed" and entry.get("node_id")
    }
    selection_changes = [
        item for item in selection_changes
        if not item.get("node_id") or item["node_id"] not in emitted_nodes
    ]
    return {
        "changed": changed_count > 0 or bool(metadata_entries),
        "counts": {
            "elements_added": len(added_keys),
            "elements_removed": len(removed_keys),
            "elements_changed": len(changed),
            "collections_changed": len(collection_changes),
            "total": changed_count,
        },
        "entries": emitted_entries,
        "truncated": len(ordered_entries) > cap,
        "selection_changes": selection_changes[:min(cap, SELECTION_DIFF_CAP)],
        "page_replaced": page_replaced,
    }
