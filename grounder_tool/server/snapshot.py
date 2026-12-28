"""Snapshot-first observation data shared by web, macOS AX and Windows UIA."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from math import ceil
from typing import Any, Callable

from grounder.records import Collection, ColumnSpec, Page
from grounder_tool.relevance import (
    Relevance,
    RelevanceCandidate,
    RelevanceQuery,
    normalized_label,
    relevance_enabled,
    relevance_fusion_enabled,
    rerank_fusion,
    rerank_relevance,
)
from grounder_tool.server.control_ops import control_descriptor, is_web_search_input
from grounder_tool.server.desktop_file_panel import windows_file_dialog_field
from grounder_tool.server.uia_serialization import compact_uia_data
from grounder_tool.server.errors import ServerError
from grounder_tool.server.records_view import row_search_text
from grounder_tool.server.refs import SurfaceState, ref_for_element
from grounder_tool.server.semantic import (
    active_view_state,
    canonical_label,
    canonical_navigation_hint,
    collection_ready,
    edge_public,
    infer_breadcrumb,
    navigation_edges,
    observable_navigation_edges,
    semantic_collection_names,
    view_control_state,
)
from grounder_tool.server.serialization import jsonable
from grounder_tool.views import TOKEN_CHARS, est_tokens

DEFAULT_SNAPSHOT_BUDGET = 500
# Window chrome remains visible when budget allows, but never crowds task controls out of a desktop projection.
CHROME_ORDER_PENALTY = 100_000
_CELL_ADDRESS = re.compile(r"^[A-Z]{1,3}[0-9]+$")


def _uia_grid_context(page: Page) -> tuple[Any | None, Any | None]:
    """Return the spreadsheet name box and its exposed grid control, when present."""
    name_box = next((
        element for element in page.elements
        if element.role in {"edit", "textbox", "combobox"} and element.enabled and not element.readonly
        and (str(element.text or "").strip().casefold() == "name box"
             or _CELL_ADDRESS.fullmatch(str(element.text or "").strip()))
    ), None)
    if name_box is None:
        return None, None
    cells = [element for element in page.elements
             if element.role in {"cell", "gridcell", "dataitem"}
             and _CELL_ADDRESS.fullmatch(str(element.text or "").strip())]
    grid = None
    if cells:
        contexts = [str(cell.context or "") for cell in cells]
        grid = next((element for element in page.elements
                     if element.role in {"grid", "table", "document", "textbox"}
                     and element.text and any(element.text in context for context in contexts)), None)
    if grid is None:
        title = str(page.title or "").strip().casefold()
        grid = next((element for element in page.elements
                     if element.role in {"grid", "table", "document", "textbox"}
                     and (str(element.text or "").strip().casefold() in {"spreadsheet", "sheet"}
                          or (title and str(element.text or "").strip().casefold() == title))), None)
    return name_box, grid


def _desktop_projection(state: SurfaceState) -> bool:
    return state.adapter in {"ax", "uia"} or state.kind.startswith("desktop")


def _field_specs(collection: Collection) -> list[ColumnSpec]:
    specs: dict[str, ColumnSpec] = {}
    for spec in collection.columns:
        ident = str(spec.get("id") or "")
        if ident and ident not in specs:
            specs[ident] = {
                "id": ident,
                "label": str(spec.get("label") or ident),
                **({"unnamed": True} if spec.get("unnamed") is True else {}),
            }
    for row in collection.rows:
        for cell in row.cells:
            if cell.column not in specs:
                specs[cell.column] = {"id": cell.column, "label": cell.column}
    return list(specs.values())


def _compact_field_specs(fields: list[ColumnSpec]) -> list[Any]:
    out: list[Any] = []
    for spec in fields:
        ident = str(spec.get("id") or "")
        label = str(spec.get("label") or ident)
        if normalized_label(ident) == normalized_label(label) and not spec.get("unnamed"):
            out.append(label)
        else:
            out.append(spec)
    return out


def _snapshot_operations(ops: list[str]) -> list[str]:
    # click is the default interaction for every control with a ref; hover/focus are universal.
    return [op for op in ops if op not in {"click", "hover", "focus"}]


def _compact_control_payload(payload: dict[str, Any], element: Any) -> dict[str, Any]:
    out = dict(payload)
    ops = _snapshot_operations(list(out.get("operations") or []))
    if ops:
        out["operations"] = ops
    else:
        out.pop("operations", None)
    example = out.get("example") or {}
    if example.get("op") not in {"type", "fill", "select_option", "set_checked", "expand", "key"}:
        out.pop("example", None)
    if not out.get("parent"):
        out.pop("parent", None)
    if element.enabled is True:
        out.pop("enabled", None)
    return out


def _compact_navigation_payload(payload: dict[str, Any], *, uia: bool = False) -> dict[str, Any]:
    out = dict(payload)
    if not out.get("ref"):
        out.pop("ref", None)
    if out.get("kind") == out.get("role"):
        out.pop("kind", None)
    if out.get("openable") == out.get("label"):
        out.pop("openable", None)
    if uia and out.get("openable") and out.get("parent"):
        # parent restates the openable path minus its final segment — pure duplication per entry, and
        # navigation-heavy surfaces (Explorer trees) serialize dozens of entries per snapshot.
        out.pop("parent", None)
    if not out.get("parent"):
        out.pop("parent", None)
    ops = _snapshot_operations(list(out.get("operations") or []))
    if ops:
        out["operations"] = ops
    else:
        out.pop("operations", None)
    example = out.get("example") or {}
    if example.get("op") != "expand":
        out.pop("example", None)
    return out


def _dedupe_control_examples(candidates: list[Any]) -> None:
    """Keep only the first example per operation shape across one snapshot's candidates.

    Every actionable control used to serialize a full example invocation echoing its own ref again
    (~90-110 characters each, dozens per snapshot). The example exists to teach the call shape, not
    the target — one per operation carries the same information at a fraction of the mass.
    """
    seen: set[str] = set()
    for candidate in candidates:
        value = getattr(candidate, "value", None)
        if not isinstance(value, dict):
            continue
        example = value.get("example")
        if not isinstance(example, dict):
            continue
        op = str(example.get("op") or "")
        if op in seen:
            value.pop("example", None)
        else:
            seen.add(op)


def _drop_empty_snapshot_sections(data: dict[str, Any]) -> dict[str, Any]:
    for key in ("breadcrumb", "navigation", "active_filters", "active_sort", "collections", "other_controls"):
        if not data.get(key):
            data.pop(key, None)
    budget_data = data.get("budget")
    if isinstance(budget_data, dict) and budget_data.get("exceeded") is False:
        budget_data.pop("exceeded", None)
    order = ("surface", "canonical", "breadcrumb", "navigation", "active_filters", "active_sort", "collections", "other_controls", "find", "root", "budget", "omitted", "continuation")
    ordered = {key: data[key] for key in order if key in data}
    ordered.update((key, value) for key, value in data.items() if key not in ordered)
    data.clear()
    data.update(ordered)
    return data


def _sample_text(text: str, limit: int = 180) -> tuple[str, bool]:
    return (text, False) if len(text) <= limit else (text[:limit] + "…", True)


def _sample_row(
    state: SurfaceState,
    page: Page,
    collection: Collection,
    fields: list[ColumnSpec],
    row_index: int = 0,
    *,
    preserve_display_text: bool = False,
) -> dict[str, Any] | None:
    if len(collection.rows) <= row_index:
        return None
    row = collection.rows[row_index]
    labels = {spec["id"]: spec["label"] for spec in fields}
    by_id = {element.id: element for element in page.elements}
    actions = []
    desktop = state.adapter in {"ax", "uia"} or state.kind.startswith("desktop")
    for element_id in row.actions:
        element = by_id.get(element_id)
        ref = ref_for_element(state, element)
        if ref:
            action = {"ref": ref, "role": element.role, "label": element.text}
            if desktop and element.collection_row and element.role != "menuitem" and element.text:
                action["operations"] = ["type", "click", "context_menu"]
            actions.append(action)
    cells: dict[str, Any] = {}
    abbreviated = False
    ordered_cells = []
    seen_cells = set()
    for spec in fields:
        cell = next((candidate for candidate in row.cells if candidate.column == spec["id"]), None)
        if cell is not None and id(cell) not in seen_cells:
            ordered_cells.append(cell)
            seen_cells.add(id(cell))
    ordered_cells.extend(cell for cell in row.cells if id(cell) not in seen_cells)
    for cell in ordered_cells:
        label = labels.get(cell.column, cell.column)
        raw = cell.value if cell.value is not None else cell.text
        element = by_id.get(cell.ref) if cell.ref is not None else None
        ref = ref_for_element(state, element)
        if isinstance(raw, str):
            raw, clipped = _sample_text(raw)
            abbreviated = abbreviated or clipped
        cells[label] = raw
        if ref:
            text, clipped = _sample_text(cell.text)
            abbreviated = abbreviated or clipped
            cells[label] = {"text": text, "ref": ref}
        elif preserve_display_text and cell.text and (cell.unit or (cell.value is not None and cell.text != str(cell.value))):
            text, clipped = _sample_text(cell.text)
            abbreviated = abbreviated or clipped
            typed = {"text": text}
            if cell.value is not None:
                typed["value"] = cell.value
            if cell.unit:
                typed["unit"] = cell.unit
            cells[label] = typed
    out = {"key": row.key, "cells": cells, "actions": actions[:4]}
    if abbreviated:
        out["abbreviated"] = True
        out["note"] = "sample text is abbreviated; use read_rows for the lossless row"
    return out


def collection_row_previews(
    state: SurfaceState,
    page: Page,
    collection: Collection,
    count: int = 2,
    indexes: list[int] | None = None,
) -> list[dict[str, Any]]:
    """Rows in the collection's already-extracted order, with executable refs."""
    fields = _field_specs(collection)
    rows = []
    row_indexes = indexes if indexes is not None else list(range(min(count, len(collection.rows))))
    for index in row_indexes:
        if index < 0 or index >= len(collection.rows):
            continue
        row = _sample_row(state, page, collection, fields, index, preserve_display_text=True)
        if row is not None:
            rows.append((index, row))
    # Near-identical sibling rows (duplicate notes, repeated filenames, cloned events) are
    # indistinguishable by text alone; the extraction order is the visible top-to-bottom order,
    # so annotate exact duplicates with their ordinal position. Without this an agent told to act
    # on "the note" cannot tell which candidate the task means and picks one at random.
    text_counts: dict[str, int] = {}
    for _index, row in rows:
        key = json.dumps({k: v for k, v in row.items() if k not in {"ref", "row", "position"}}, sort_keys=True, default=str)
        text_counts[key] = text_counts.get(key, 0) + 1
    if any(total > 1 for total in text_counts.values()):
        seen: dict[str, int] = {}
        out_rows = []
        for index, row in rows:
            key = json.dumps({k: v for k, v in row.items() if k not in {"ref", "row", "position"}}, sort_keys=True, default=str)
            total = text_counts[key]
            if total > 1:
                seen[key] = seen.get(key, 0) + 1
                row = dict(row)
                row["position"] = f"{seen[key]} of {total} identical rows, in top-to-bottom order"
            out_rows.append(row)
        return out_rows
    return [row for _index, row in rows]


def collection_snapshot(state: SurfaceState, page: Page, collection: Collection, semantic_name: str) -> dict[str, Any]:
    coverage = dict(collection.coverage or {})
    fields = _field_specs(collection)
    sample = _sample_row(state, page, collection, fields)
    handle = next((handle for handle, cid in state.handles.items() if cid == collection.id), collection.id)
    state_value = coverage.get("state", "loading" if any(v in {"…", "loading"} for v in coverage.values()) else "loaded")
    out: dict[str, Any] = {
        "name": semantic_name,
        "handle": handle,
        "kind": collection.kind,
        "coverage": coverage,
        "fields": _compact_field_specs(fields),
        "sample_row": sample,
    }
    if collection.id != handle:
        out["id"] = collection.id
    if collection.label != semantic_name:
        out["label"] = collection.label
    if coverage.get("state") != state_value:
        out["state"] = state_value
    if not collection_ready(collection):
        out["ready"] = False
    if coverage.get("seen") != len(collection.rows):
        out["visible"] = len(collection.rows)
    total_value = coverage.get("total", len(collection.rows))
    if coverage.get("total") != total_value:
        out["total"] = total_value
    if collection.sort:
        out["sort"] = collection.sort
    if collection.filter:
        out["filter"] = collection.filter
    return out



CONTROL_ROLES = {"textbox", "searchbox", "combobox", "button", "checkbox", "radio", "switch", "slider", "spinbutton"}


def _slim_controls(state: SurfaceState, page: Page, limit: int = 4) -> list[dict[str, Any]]:
    priority = {
        "textbox": 0, "searchbox": 0, "combobox": 0, "spinbutton": 0,
        "checkbox": 1, "radio": 1, "switch": 1, "menuitem": 1,
    }
    control_roles = CONTROL_ROLES | ({"menuitem"} if state.adapter in {"ax", "uia"} or state.kind.startswith("desktop") else set())
    # A transient native menu is itself the active control surface. Keep enough of it for the agent to
    # choose commands such as Rename/Duplicate directly instead of spending another find/screenshot call.
    if any(element.role == "menuitem" for element in page.elements):
        limit = max(limit, 12)
    candidates = []
    seen_editable_frames = []
    desktop = state.adapter in {"ax", "uia"} or state.kind.startswith("desktop")
    repeated_control_labels = {
        (element.role, element.text.strip().casefold())
        for element in page.elements
        if element.role in control_roles and element.text.strip()
        and sum(1 for other in page.elements if other.role == element.role and other.text.strip().casefold() == element.text.strip().casefold()) > 1
    }
    row_editor_texts = {
        element.text for element in page.elements
        if element.collection_row and element.role in {"textbox", "searchbox", "combobox"} and element.text
    }
    for index, element in enumerate(page.elements):
        if element.role not in control_roles or element.enabled is False:
            continue
        if desktop and element.collection_row and element.role in {"textbox", "searchbox", "combobox"} and not element.focused and element.value not in (None, ""):
            continue
        if desktop and element.tag == "AXTextArea" and element.value is None and element.text and not element.focused:
            # Native sidebar/object title text areas often expose their label without an editable AX value.
            # Presenting them as primary inputs invites stale-ref edits of the existing object; they become
            # visible again when the row's real editing session focuses them.
            continue
        ref = ref_for_element(state, element)
        if not ref:
            continue
        if element.role in {"textbox", "searchbox", "combobox", "spinbutton"} and len(element.abs_box) == 4:
            # Native date/time editors often expose both the AXDateTimeArea and its child text field as
            # identical editable controls. They are one visible input; repeating both invites the agent
            # to type the same value twice or misread the duplicate as a second field.
            x, y, w, h = element.abs_box
            duplicate = False
            for prior_role, prior_text, prior_box in seen_editable_frames:
                if prior_role != element.role or prior_text != element.text:
                    continue
                px, py, pw, ph = prior_box
                ix, iy = max(0.0, min(x + w, px + pw) - max(x, px)), max(0.0, min(y + h, py + ph) - max(y, py))
                overlap = ix * iy
                if min(w * h, pw * ph) > 0 and overlap / min(w * h, pw * ph) >= 0.8:
                    duplicate = True
                    break
            if duplicate:
                continue
            seen_editable_frames.append((element.role, element.text, list(element.abs_box)))
        item = {"label": element.text, "ref": ref, "role": element.role}
        active = 0 if element.focused else (0.5 if element.active_region else 1)
        is_name_box = element.role in {"edit", "textbox", "combobox"} and (
            element.text.strip().casefold() == "name box"
            or bool(_CELL_ADDRESS.fullmatch(element.text.strip()))
        )
        if state.adapter == "uia" and is_name_box:
            active = -1
        if desktop and element.collection_row and element.role in {"textbox", "searchbox", "combobox"} and element.value in (None, ""):
            # Empty per-row detail fields (Notes/Add Date/Add Location) are part of the active creation
            # editor even when the native row itself does not expose AX focus geometry for them. They must
            # outrank nearby completion/detail buttons, or agents commit the title before filling them.
            active = min(active, 0.2)
        role_priority = -1 if state.adapter == "uia" and is_name_box else priority.get(element.role, 2)
        creation_label = element.text.strip().casefold()
        if desktop and element.role == "button" and (
            creation_label in {"add", "new", "create", "+"}
            or creation_label.startswith(("add ", "new ", "create "))
        ):
            # Native creation buttons (Calendar Add Event, Reminders Add Reminder) are the primary
            # route out of a browsing surface and must not be crowded out by view toggles or sources.
            role_priority = 0
        if desktop and (element.role, element.text.strip().casefold()) in repeated_control_labels:
            # Repeated native source/visibility checkboxes often expose the same meaningless label.
            # Keep them available later in the list, but never ahead of unique actionable controls.
            role_priority += 2
        if desktop and element.chrome:
            role_priority += 5
        if element.role in {"textbox", "searchbox", "combobox"} and not element.focused and element.text in row_editor_texts:
            role_priority += 3
        candidates.append((active, role_priority, index, item))
    return [item for _active, _priority, _index, item in sorted(candidates)[:limit]]


def desktop_post_state(state: SurfaceState, page: Page, *, max_rows: int = 15) -> dict[str, Any]:
    """Compact post-act facts for desktop surfaces, answering what a GUI user perceives after acting:
    which window is up, what is focused, which rows exist and which are selected. Deliberately omits
    the navigation/filter furniture compact_post_state carries for web pages — desktop agents re-read
    that from a snapshot when they need it, and paying it per act is what drives verification snapshots.
    """
    out: dict[str, Any] = {"title": page.title}
    focused = next((el for el in page.elements if el.focused), None)
    if focused is not None and focused.text:
        out["focused"] = focused.text[:80]
    names = semantic_collection_names(page)
    elements_by_id = {el.id: el for el in page.elements}

    def backing_ref(row: Any) -> str | None:
        for element_id in row.actions:
            el = elements_by_id.get(element_id)
            if el is not None:
                ref = ref_for_element(state, el)
                if ref:
                    return ref
        return None

    def backing_selected(row: Any) -> bool | None:
        # Shell-channel rows are fabricated from the filesystem listing and carry no selection state of
        # their own; the joined UIA row element does. Read it through the row's backing elements.
        if row.selected is not None:
            return row.selected
        for element_id in row.actions:
            el = elements_by_id.get(element_id)
            if el is not None and el.selected is not None:
                return el.selected
        return None

    collections_out = []
    seen_row_keys: set[tuple[str, ...]] = set()
    for collection in page.collections:
        if not collection.rows:
            continue
        labels = []
        selected = []
        refs = []
        for row in collection.rows[:max_rows]:
            label = ""
            if row.cells:
                label = str(row.cells[0].text or "")
            if not label:
                label = row.key
            label = label[:80]
            labels.append(label)
            if backing_selected(row):
                selected.append(label)
            refs.append(backing_ref(row))
        # Dedupe collections reporting the same rows (Explorer shell rows surface on both the items
        # list and the folder pane), and drop pure navigation chrome: neither is post-action evidence.
        key = tuple(sorted(labels))
        if key in seen_row_keys:
            continue
        seen_row_keys.add(key)
        name = names.get(collection.id, collection.label) or collection.id
        if "navigation" in name.casefold():
            continue
        remaining = len(collection.rows) - max_rows
        # Rows pair labels with actionable refs when backing elements resolve: with both in the
        # receipt, acting on what the action just changed never requires a re-snapshot.
        rows_out: list[Any] = []
        for label, ref in zip(labels, refs):
            rows_out.append({"label": label, "ref": ref} if ref else label)
        item: dict[str, Any] = {
            "name": name,
            "rows": rows_out,
        }
        if remaining > 0:
            item["more"] = remaining
        if selected:
            item["selected"] = selected[:8]
        collections_out.append(item)
        if len(collections_out) >= 3:
            break
    if collections_out:
        out["collections"] = collections_out

    # Stateful controls are what settings/preference/dialog acts mutate: an agent that cannot see
    # whether the checkbox it just toggled is now checked verifies by screenshot, which costs a full
    # model turn plus permanent image tokens. Report them compactly, highest-signal states first.
    controls: list[dict[str, Any]] = []
    for el in page.elements:
        if len(controls) >= 12:
            break
        label = (el.text or el.context or "").strip()[:60] or el.role
        entry: dict[str, Any] | None = None
        # Qt tree categories expose a phantom Toggle pattern per item — every VLC preferences page
        # read as a wall of checked=false noise that buried the real toggles. Genuine checkboxes are
        # never tree rows; suppress the state exactly where it is structural noise.
        if el.checked is not None and el.role not in {"treeitem", "listitem", "outlineitem"}:
            entry = {"label": label, "checked": el.checked}
        elif el.selected_option:
            entry = {"label": label, "option": el.selected_option[:60]}
        elif el.expanded is not None and el.role in {"treeitem", "tree", "outlineitem"}:
            entry = {"label": label, "expanded": el.expanded}
        elif el.value and el.role in {"edit", "document", "textarea", "combobox"}:
            entry = {"label": label, "value": str(el.value)[:80]}
        if entry is not None and entry not in controls:
            if state.adapter == "uia":
                # The state-only projection used to drop the known UIA role, making the same
                # checkbox/radio controls appear as "unknown" in act receipts.
                entry["role"] = el.role or "unknown"
            controls.append(entry)
    if controls:
        out["controls"] = controls
    return out


def compact_post_state(
    state: SurfaceState,
    page: Page,
    before: Page | None = None,
    *,
    max_collections: int = 3,
    include_row_previews: bool = False,
    max_controls: int = 4,
) -> dict[str, Any]:
    """Bounded post-action/open state designed to remove most follow-up snapshots."""
    edges = navigation_edges(page, state)
    names = semantic_collection_names(page)
    handles = {collection_id: handle for handle, collection_id in state.handles.items()}
    desktop = state.adapter in {"ax", "uia"} or state.kind.startswith("desktop")
    before_keys = set()
    if before is not None:
        before_names = semantic_collection_names(before)
        before_keys = {
            (collection.id, canonical_label(before_names.get(collection.id, collection.label)))
            for collection in before.collections
        }
    collections = []
    newly_visible = []
    for collection in page.collections[: max_collections * 2]:
        coverage = collection.coverage or {}
        item = {
            "handle": handles.get(collection.id, collection.id),
            "id": collection.id,
            "title": names.get(collection.id, collection.label),
            "kind": collection.kind,
            "state": coverage.get("state", "loaded"),
            "rows_visible": len(collection.rows),
            "total": coverage.get("total"),
            "complete": bool(coverage.get("complete", True)),
        }
        if include_row_previews and 0 < len(collection.rows) <= 3:
            first_rows = collection_row_previews(state, page, collection, 2)
            if first_rows:
                item["first_rows"] = first_rows
        key = (collection.id, canonical_label(names.get(collection.id, collection.label)))
        unchanged_desktop_collection = desktop and before is not None and key in before_keys
        if len(collections) < max_collections and not unchanged_desktop_collection:
            collections.append(item)
        if before is not None and key not in before_keys and len(newly_visible) < max_collections:
            newly_visible.append(item)
    active_filters, active_sort = active_view_state(page)
    view_state = view_control_state(page, state)
    canonical = canonical_navigation_hint(page, state)
    navigation = [{key: value for key, value in {"label": edge.label, "ref": edge.ref, "kind": edge.kind, "selected": edge.selected if edge.selected is True else None}.items() if value not in (None, "", [], {})} for edge in edges[:6] if edge.ref]
    controls = _slim_controls(state, page, max_controls)
    if before is not None and desktop:
        # Desktop refs remain rebindable across revisions when their visible identity is unchanged.
        # Repeating every unchanged toolbar/control in each action receipt is pure token cost; keep only
        # controls/new navigation whose identity or exposed state actually changed. Web receipts are unchanged.
        before_controls = [
            element for element in before.elements
            if element.role in CONTROL_ROLES or element.role == "menuitem"
        ]
        kept_controls = []
        for control in controls:
            element = state.refs.get(str(control.get("ref") or ""))
            if element is None:
                kept_controls.append(control)
                continue
            is_name_box = str(control.get("label") or "").strip().casefold() == "name box" or bool(
                _CELL_ADDRESS.fullmatch(str(control.get("label") or "").strip())
            )
            unchanged = any(
                (prior.role, prior.text, prior.tag, prior.href, prior.group) == (element.role, element.text, element.tag, element.href, element.group)
                and (prior.value, prior.checked, prior.selected, prior.expanded, prior.enabled) == (element.value, element.checked, element.selected, element.expanded, element.enabled)
                for prior in before_controls
            )
            if not unchanged or (state.adapter == "uia" and is_name_box):
                kept_controls.append(control)
        controls = kept_controls
        before_navigation = navigation_edges(before, state)
        navigation = [
            edge for edge in navigation
            if not any(
                (prior.label, prior.kind, prior.selected is True) == (edge.get("label"), edge.get("kind"), edge.get("selected") is True)
                for prior in before_navigation
            )
        ]
    return {
        "title": page.title,
        "url": page.url,
        **({"document": page.document} if getattr(page, "document", "") else {}),
        **({"document_edited": page.document_edited} if getattr(page, "document_edited", None) is not None else {}),
        **({"canonical": canonical} if canonical else {}),
        "breadcrumb": infer_breadcrumb(page, edges),
        "selected": [edge.label for edge in edges if edge.selected is True][:4],
        "navigation": navigation,
        "controls": controls,
        "active_filters": active_filters[:5],
        "active_sort": active_sort[:5],
        "view_state": view_state,
        "collections": collections,
        "newly_visible_collections": newly_visible,
    }


@dataclass
class _Candidate:
    priority: tuple[float, ...]
    section: str
    value: Any
    collection: int | None = None
    count: int = 1
    boosted: bool = False


def _estimate(state: SurfaceState, data: dict[str, Any], redact: Callable[[Any], Any] | None = None) -> int:
    """Exact compact-envelope estimate, including safety redaction and the estimate's digit width."""
    data['budget']['estimated_tokens'] = 0
    while True:
        serialized_data = jsonable(data)
        if redact is not None:
            serialized_data = redact(serialized_data)
        encoded = json.dumps(
            jsonable({'surface': state.id, 'revision': state.revision, 'kind': 'snapshot', 'data': serialized_data}),
            ensure_ascii=False,
            separators=(',', ':'),
        )
        tokens = est_tokens(encoded)
        if tokens == data['budget']['estimated_tokens']:
            return tokens
        data['budget']['estimated_tokens'] = tokens


def _compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def _json_len(value: Any) -> int:
    return len(_compact_json(jsonable(value)))


def _redacted_json_len(value: Any, redact: Callable[[Any], Any] | None) -> int:
    converted = jsonable(value)
    if redact is not None:
        converted = redact(converted)
    return len(_compact_json(jsonable(converted)))


def _key_len(key: str) -> int:
    return len(json.dumps(key, ensure_ascii=False))


def _dict_len(entries: list[tuple[str, int]]) -> int:
    return 2 + sum(_key_len(key) + 1 + size for key, size in entries) + max(0, len(entries) - 1)


def _list_len(items: list[int]) -> int:
    return 2 + sum(items) + max(0, len(items) - 1)


@dataclass
class _SizeAccount:
    sections: dict[str, list[int]]
    collections: dict[int, dict[str, int]]

    @classmethod
    def empty(cls, sections: tuple[str, ...]) -> '_SizeAccount':
        return cls({key: [] for key in sections}, {})

class _SnapshotEnvelopeSizer:
    """Exact compact-envelope size assembled from one measured fragment per candidate."""

    def __init__(
        self,
        state: SurfaceState,
        *,
        budget: int,
        text: str | None,
        root: str | None,
        continuation: str,
        redact: Callable[[Any], Any] | None,
    ) -> None:
        self.state = state
        self.redact = redact
        self.continuation_len = _redacted_json_len(continuation, redact)
        self.surface_len = 0
        self.surface_title_len = 0
        self.surface_url_len = 0
        self.requested_len = _json_len(budget)
        self.find_text_len = _redacted_json_len(text, redact) if text else 0
        self.root_len = _redacted_json_len(root, redact) if root else 0
        self.has_find = bool(text)
        self.has_root = bool(root)
        self.outer_surface_len = _json_len(state.id)
        self.outer_revision_len = _json_len(state.revision)
        self.outer_kind_len = _json_len('snapshot')

    def set_page_identity(self, title: str, url: str) -> None:
        self.surface_title_len = _redacted_json_len(title, self.redact)
        self.surface_url_len = _redacted_json_len(url, self.redact)
        self.surface_len = _dict_len([
            ('id', _redacted_json_len(self.state.id, self.redact)),
            ('adapter', _redacted_json_len(self.state.adapter, self.redact)),
            ('kind', _redacted_json_len(self.state.kind, self.redact)),
            ('title', self.surface_title_len),
            ('url', self.surface_url_len),
        ])

    def _omitted_len(self, omitted: dict[str, int]) -> int:
        return _dict_len([(key, _json_len(value)) for key, value in omitted.items()])

    def _budget_len(self, estimated_tokens: int, *, exceeded: bool = False, note: bool = False) -> int:
        entries = [
            ('requested', self.requested_len),
            ('estimated_tokens', _json_len(estimated_tokens)),
        ]
        if exceeded:
            entries.append(('exceeded', _json_len(True)))
        if note:
            entries.append(('note', _redacted_json_len('snapshot projection exceeds the requested budget; use root= or a larger budget', self.redact)))
        return _dict_len(entries)

    def data_chars(
        self,
        account: _SizeAccount,
        omitted: dict[str, int],
        estimated_tokens: int,
        *,
        exceeded: bool = False,
        note: bool = False,
    ) -> int:
        collection_items = []
        for item in account.collections.values():
            collection_items.append(item['base'] + item['fields_delta'] + item['sample_delta'])
        entries = [('surface', self.surface_len)]
        for key in ('breadcrumb', 'navigation', 'active_filters', 'active_sort', 'other_controls'):
            if account.sections[key]:
                entries.append((key, _list_len(account.sections[key])))
        if collection_items:
            entries.insert(5 if len(entries) > 5 else len(entries), ('collections', _list_len(collection_items)))
        if self.has_find:
            entries.append(('find', _dict_len([
                ('text', self.find_text_len),
                ('matches', _list_len(account.sections['find_matches'])),
            ])))
        if self.has_root:
            entries.append(('root', self.root_len))
        entries.append(('budget', self._budget_len(estimated_tokens, exceeded=exceeded, note=note)))
        if omitted:
            entries.append(('omitted', self._omitted_len(omitted)))
            entries.append(('continuation', self.continuation_len))
        return _dict_len(entries)

    def envelope_chars(
        self,
        account: _SizeAccount,
        omitted: dict[str, int],
        estimated_tokens: int,
        *,
        exceeded: bool = False,
        note: bool = False,
    ) -> int:
        return _dict_len([
            ('surface', self.outer_surface_len),
            ('revision', self.outer_revision_len),
            ('kind', self.outer_kind_len),
            ('data', self.data_chars(account, omitted, estimated_tokens, exceeded=exceeded, note=note)),
        ])

    def tokens(
        self,
        account: _SizeAccount,
        omitted: dict[str, int],
        *,
        exceeded: bool = False,
        note: bool = False,
    ) -> int:
        estimated = 0
        while True:
            chars = self.envelope_chars(account, omitted, estimated, exceeded=exceeded, note=note)
            tokens = ceil(chars / TOKEN_CHARS)
            if tokens == estimated:
                return tokens
            estimated = tokens


def _find_score(tier: int, overlap: int, wanted_count: int) -> float:
    if tier >= 3:
        return 1.0
    if tier == 2:
        return 0.8
    return round(0.6 * overlap / max(1, wanted_count), 3)


def _attention(element: Any) -> int:
    if element is None:
        return 0
    return 2 if element.focused else int(bool(element.active_region))


def _current_signal(element: Any, kind: str = '') -> int:
    if element is None:
        return 0
    tag = element.tag.casefold()
    selected_current = element.selected is True and (
        kind in {'tab', 'link', 'menu', 'tree'}
        or element.role in {'tab', 'link', 'menuitem'}
        or tag in {'tabitem', 'treeitem', 'axrow', 'axmenuitem', 'axmenubaritem'}
    )
    explicit_current = bool(element.current or selected_current)
    return int(bool(element.in_viewport)) + 2 * int(explicit_current)


def _priority(tier: int, bm25: float, attention: int, interactive: int, current: int, order: int, kind_tiebreak: int) -> tuple[float, ...]:
    return (-tier, -bm25, -attention, -interactive, -current, order, kind_tiebreak)


def _frame_overlap_ratio(lhs: list[float], rhs: list[float]) -> float:
    """Intersection over the smaller frame; native parent/child projections often nest exactly."""
    if len(lhs) != 4 or len(rhs) != 4:
        return 0.0
    try:
        lx, ly, lw, lh = (float(value) for value in lhs)
        rx, ry, rw, rh = (float(value) for value in rhs)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if lw <= 0 or lh <= 0 or rw <= 0 or rh <= 0:
        return 0.0
    width = max(0.0, min(lx + lw, rx + rw) - max(lx, rx))
    height = max(0.0, min(ly + lh, ry + rh) - max(ly, ry))
    smaller = min(lw * lh, rw * rh)
    return (width * height) / smaller if smaller else 0.0


def _desktop_navigation_duplicate(element: Any, navigation_backings: list[tuple[str, list[float]]], operations: set[str]) -> bool:
    """Whether a native control is only the child-cell duplicate of an already projected navigation row."""
    label = canonical_label(element.text)
    if not label or operations - {"select", "expand"}:
        return False
    return any(
        label == backing_label and _frame_overlap_ratio(element.abs_box, backing_box) >= 0.45
        for backing_label, backing_box in navigation_backings
    )


def _row_snippet(row_text: str, best_cell: str) -> str:
    if len(row_text) <= 240:
        return row_text
    if best_cell:
        cell = best_cell if len(best_cell) <= 150 else '…' + best_cell[-149:]
        head_length = max(0, 240 - len(cell) - 3)
        return (row_text[:head_length].rstrip() + ' … ' + cell)[:240]
    return row_text[:240]


def validate_snapshot_budget(budget: int) -> None:
    if isinstance(budget, bool) or not isinstance(budget, int) or budget <= 0:
        raise ServerError("invalid_argument", "budget must be a positive integer")
    if budget < 80:
        raise ServerError("invalid_argument", "budget must be at least 80 tokens for surface metadata and navigation")


def snapshot_data(state: SurfaceState, page: Page, *, text: str | None = None, root: str | None = None, budget: int = DEFAULT_SNAPSHOT_BUDGET, view_service: Any = None, capabilities: dict[str, bool] | None = None, redact: Callable[[Any], Any] | None = None, ranking_text: str = "", _legacy_budgeting: bool = False) -> dict[str, Any]:
    """Build relevance-ordered observation data and fit the complete compact envelope into budget."""
    validate_snapshot_budget(budget)
    # Handles are allocated before scoping so root handles and sample refs remain stable within this revision.
    if view_service is not None:
        view_service.remember_handles(state, page, "")
    scoped = view_service.scoped_page(state, page, root) if root and view_service is not None else page
    oracle = state.relevance_oracle.for_page(page) if state.relevance_oracle else None
    edges = observable_navigation_edges(scoped, state)
    names = semantic_collection_names(scoped)
    active_filters, active_sort = active_view_state(scoped)
    full_collections = [collection_snapshot(state, scoped, collection, names[collection.id]) for collection in scoped.collections]
    elements = list(scoped.elements)
    grid_name_box, grid_control = _uia_grid_context(scoped) if state.adapter == "uia" else (None, None)
    # A common file dialog's unique editable filename field is its primary input. Navigation
    # chrome can otherwise consume a small snapshot before ordinary controls are considered.
    # Explicit searches and rooted observations retain their existing ranking contract.
    file_dialog = windows_file_dialog_field(scoped) if state.adapter == "uia" and not (root or text) else None
    file_field = file_dialog[0] if file_dialog else None
    # Long navigation bars can consume the whole default budget. Give a unique
    # visible search input the same weight as a collection on an unscoped page.
    search_input = None
    if state.adapter == "web" and not (root or text or ranking_text):
        visible = [e for e in elements if e.in_viewport and e.node_id and is_web_search_input(e)]
        if len(visible) == 1 and not any(e.active_region or e.focused for e in elements):
            search_input = visible[0]
    by_id = {element.id: element for element in elements}
    query = RelevanceQuery(text or ranking_text or '')
    row_inputs = [
        (ci, ri, collection, row, ' '.join(cell.text for cell in row.cells if cell.text))
        for ci, collection in enumerate(scoped.collections) for ri, row in enumerate(collection.rows)
    ] if query.words else []
    edge_inputs = [(edge.label, ' '.join(edge.parent_path)) for edge in edges]
    edge_docs = [(i, doc) for i, (edge, doc) in enumerate(zip(edges, edge_inputs))
                 if edge.element_id not in by_id or by_id[edge.element_id].text != edge.label]
    scores = query.score([*((e.text, e.context) for e in elements),
                          *(doc for _, doc in edge_docs),
                          *((label, row_search_text(c, row)) for _, _, c, row, label in row_inputs)])
    element_scores = dict(zip((e.id for e in elements), scores))
    edge_score_by_index = dict(zip((i for i, _ in edge_docs), scores[len(elements):]))
    row_scores = scores[len(elements) + len(edge_docs):]
    order_by_id = {element.id: order for order, element in enumerate(elements)}
    after_elements = len(elements)
    edge_nodes = {edge.node_id for edge in edges}
    edge_kind_by_node = {edge.node_id: edge.kind for edge in edges}
    desktop_projection = _desktop_projection(state)
    navigation_backings = []
    if desktop_projection:
        for edge in edges:
            backing = by_id.get(edge.element_id)
            label = canonical_label(edge.label)
            if backing is not None and label:
                navigation_backings.append((label, list(backing.abs_box)))
    static_roles = {'text', 'static', 'image', 'row', 'cell'}
    candidates: list[_Candidate] = []
    projections: dict[int, tuple[str, str]] = {}
    summaries: dict[int, dict[str, Any]] = {}

    def node_key(element: Any) -> tuple[str, str]:
        return ('node', element.node_id or f'id:{element.id}')


    # Navigation is never capped; ranking only decides what survives a small budget.
    for edge_index, edge in enumerate(edges):
        backing = by_id.get(edge.element_id)
        order = order_by_id.get(edge.element_id, after_elements + edge_index)
        score = element_scores.get(edge.element_id, Relevance()) if backing is not None and backing.text == edge.label else edge_score_by_index.get(edge_index, Relevance())
        attention = _attention(backing) + (2 if state.adapter == "uia" and edge.kind == "tab" else 0)
        current = _current_signal(backing, edge.kind)
        if backing is not None and getattr(backing, "chrome", False):
            order += CHROME_ORDER_PENALTY
        payload = _compact_navigation_payload(edge_public(edge), uia=state.adapter == "uia")
        if desktop_projection and payload.get("parent") == page.title:
            payload.pop("parent", None)
        if getattr(state, "adapter", "") == "uia" and edge.kind != "tree":
            payload.pop("openable", None)
        candidate = _Candidate(
            _priority(score.tier, score.bm25, attention, 1, current, order, 1),
            'navigation',
            payload,
            boosted=bool(oracle and (oracle.edge(edge) or (backing is not None and oracle.element(backing)))),
        )
        if backing is not None:
            projections[id(candidate)] = node_key(backing)
        candidates.append(candidate)

    # Row-cell backing elements duplicate what the rows channel already carries verbatim (Explorer
    # Details rows emit four cell textboxes per file row). They are never independent act targets —
    # agents act on the row — so they are pure per-row noise in every snapshot. Focused cells survive:
    # a cell in rename/edit mode is the edit field itself and must stay reachable.
    cell_backing_ids: set[int] = set()
    row_labels: set[str] = set()
    for collection in scoped.collections:
        for row in collection.rows:
            for cell in row.cells:
                if cell.ref is not None:
                    cell_backing_ids.add(cell.ref)
            if row.cells and row.cells[0].text:
                row_labels.add(str(row.cells[0].text).strip().casefold())

    def is_row_cell_chrome(element: Any) -> bool:
        # Explorer Details rows render each cell as a separate textbox element whose context tail is
        # the row label. The rows channel already carries the same values verbatim, so these are pure
        # per-row noise — four elements per file row — unless one is the focused rename/edit field.
        if element.focused or element.role not in {"textbox", "text", "static"}:
            return False
        if element.id in cell_backing_ids:
            return True
        context = str(getattr(element, "context", "") or "")
        if " · " not in context or not row_labels:
            return False
        tail = context.rsplit(" · ", 1)[-1].strip().casefold()
        return bool(tail) and tail in row_labels

    scrollbar_labels = {"line up", "line down", "page up", "page down"}
    # Explorer ListView steppers serialize under their own localized names; window frame buttons are
    # never a task-relevant act target (window management has key/menu routes), yet every desktop
    # snapshot paid them per turn. uia-only: ax projections keep their exact legacy control set.
    uia_stepper_labels = {"column left", "column right", "page left", "page right", "line left", "line right"}
    uia_frame_labels = {"minimize", "maximize", "restore down"}
    uia_chrome = getattr(state, "adapter", "") == "uia"

    def is_scrollbar_chrome(element: Any) -> bool:
        # Scrollbar repeat-buttons serialize as ordinary controls (parent "<pane> · Vertical/Horizontal")
        # and are never a ref-click target — scroll handles scrolling — yet every Explorer snapshot paid
        # several hundred noise tokens for them.
        label = str(getattr(element, "text", "") or "").strip().casefold()
        if uia_chrome and label in uia_stepper_labels:
            return True
        if label not in scrollbar_labels:
            if not (uia_chrome and label in uia_frame_labels and getattr(element, "role", "") == "button"):
                return False
            return True
        context = str(getattr(element, "context", "") or "").casefold()
        return context.endswith(" · vertical") or context.endswith(" · horizontal") or "scrollbar" in context

    # Long enumerated dropdown option lists (VLC's 100+ language list is the measured extreme) serialize
    # at dozens of chars per entry in every snapshot of the dialog, yet the agent needs at most the one
    # option it will select — and find(text=...) already searches the full set, capped entries included.
    # Keep the first few per parent group plus every selected one; drop the overflow entirely. Uniform
    # representation is untouched: entries keep their exact shape, there are simply fewer of them.
    option_counts: dict[str, int] = {}
    OPTION_ENTRIES_PER_PARENT = 8

    def is_overflow_option(element: Any) -> bool:
        if getattr(element, "role", "") != "option":
            return False
        if getattr(element, "selected", None):
            return False
        key = str(getattr(element, "context", "") or "")
        count = option_counts.get(key, 0)
        option_counts[key] = count + 1
        return count >= OPTION_ENTRIES_PER_PARENT

    # Ordinary controls are every non-navigation, non-static element. Disabled controls remain visible but
    # receive no interactive weight.
    for order, element in enumerate(elements):
        if not element.node_id or element.node_id in edge_nodes or element.role in static_roles:
            continue
        if state.adapter == "uia" and (is_row_cell_chrome(element) or is_scrollbar_chrome(element) or is_overflow_option(element)):
            continue
        score = element_scores.get(element.id, Relevance())
        payload = _compact_control_payload(
            {
                **control_descriptor(element, ref_for_element(state, element), capabilities=capabilities),
                'enabled': element.enabled,
            },
            element,
        )
        if root and element.role in {"textbox", "searchbox"} and element.value not in (None, "") and str(element.value) != element.text:
            # A rooted snapshot of an editor is a request for its content; the label is only its first
            # 80 characters, so a document viewed in Quick Look or TextEdit read back cut mid-word.
            payload["value"] = str(element.value)
        if element is grid_name_box:
            # The Name Box is needed to address cells even when a small snapshot budget is
            # otherwise spent on the application's much larger control tree.
            payload = {**payload, "example": {
                "op": "type", "ref": ref_for_element(state, element), "text": "A1", "submit": True,
            }}
        elif element is grid_control:
            payload.pop("example", None)
            payload["example"] = [
                {"op": "type", "ref": ref_for_element(state, grid_name_box), "text": "A1", "submit": True},
                {"op": "type", "text": "first value\nsecond value\n"},
            ]
        if desktop_projection and payload.get("parent") == page.title:
            payload.pop("parent", None)
        if desktop_projection and _desktop_navigation_duplicate(element, navigation_backings, set(payload.get("operations") or [])):
            continue
        if ranking_text and not text and score.tier:
            payload["goal_match"] = True
        if getattr(element, "chrome", False):
            order += CHROME_ORDER_PENALTY
        candidate = _Candidate(
            ((-5, -1, -_attention(element), -int(bool(element.enabled)), _current_signal(element), order, 2)
             if element is grid_name_box else
             _priority(score.tier, score.bm25, _attention(element),
                       2 if element is search_input else int(bool(element.enabled)), _current_signal(element), order, 2)),
            'other_controls',
            payload,
            boosted=element is grid_name_box or bool(oracle and oracle.element(element)),
        )
        projections[id(candidate)] = node_key(element)
        candidates.append(candidate)

    # Concise find projections share the element/control ordering inputs so an exact compact match is
    # always tried before the detailed descriptor for the same node.
    emitted_node_text: set[tuple[str, str]] = set()
    if query.words and text:
        for order, element in enumerate(elements):
            score = element_scores.get(element.id, Relevance())
            if not (score.tier or score.hits):
                continue
            node_ident = element.node_id or f'id:{element.id}'
            emitted_node_text.add((node_ident, normalized_label(element.text)))
            if element.node_id in edge_nodes:
                interactive = 1
            elif element.role in static_roles:
                interactive = 0
            else:
                interactive = int(bool(element.enabled))
            payload = {
                'ref': ref_for_element(state, element),
                'role': element.role,
                'label': element.text,
                **({'parent': element.context} if element.context else {}),
                'score': _find_score(score.tier, score.hits, len(query.terms)),
            }
            candidate = _Candidate(
                _priority(score.tier, score.bm25, _attention(element), interactive, _current_signal(element, edge_kind_by_node.get(element.node_id, '')), order, 0),
                'find_matches',
                payload,
                boosted=bool(oracle and oracle.element(element)),
            )
            projections[id(candidate)] = node_key(element)
            candidates.append(candidate)

        def backing_for_row(row: Any) -> Any:
            for element_id in row.actions:
                if element_id in by_id:
                    return by_id[element_id]
            for cell in row.cells:
                if cell.ref in by_id:
                    return by_id[cell.ref]
            return None

        for (collection_index, row_index, collection, row, row_text), score in zip(row_inputs, row_scores):
            semantic_name = names[collection.id]
            best_cell = max((cell.text for cell in row.cells), key=lambda cell: (query.exact_tier(cell), query.overlap(cell)), default='')
            tier = max(score.tier, query.exact_tier(best_cell))
            if not (tier or score.hits):
                continue
            backing = backing_for_row(row)
            if backing is not None:
                order = order_by_id.get(backing.id, after_elements + collection_index)
                attention = _attention(backing)
                current = _current_signal(backing)
            else:
                order = after_elements + collection_index
                attention = 0
                current = 0
            payload = {
                'row_key': row.key,
                'collection': semantic_name,
                'text': _row_snippet(row_text, best_cell),
                'score': _find_score(tier, score.hits, len(query.terms)),
            }
            candidate = _Candidate(
                _priority(tier, score.bm25, attention, 0, current, order, 0),
                'find_matches',
                payload,
                boosted=bool(oracle and oracle.row(collection, row)),
            )
            projections[id(candidate)] = ('row', f'{collection.id}:{row.key}:{row_index}')
            candidates.append(candidate)

        # Synthesized native navigation rows can carry a visible label that their backing element does not.
        for edge_index, edge in enumerate(edges):
            backing = by_id.get(edge.element_id)
            if backing is None:
                continue
            node_ident = backing.node_id or f'id:{backing.id}'
            key = (node_ident, normalized_label(edge.label))
            backing_score = element_scores.get(backing.id, Relevance())
            if key in emitted_node_text:
                continue
            score = edge_score_by_index.get(edge_index, backing_score)
            if not (score.tier or score.hits):
                continue
            emitted_node_text.add(key)
            order = order_by_id.get(edge.element_id, after_elements + edge_index)
            payload = {
                'ref': edge.ref,
                'role': edge.role,
                'label': edge.label,
                **({'parent': ' / '.join(edge.parent_path)} if edge.parent_path else {}),
                'score': _find_score(score.tier, score.hits, len(query.terms)),
            }
            candidate = _Candidate(
                _priority(score.tier, score.bm25, _attention(backing), 1, _current_signal(backing, edge.kind), order, 0),
                'find_matches',
                payload,
                boosted=bool(oracle and oracle.edge(edge)),
            )
            projections[id(candidate)] = node_key(backing)
            candidates.append(candidate)

    # Collections are actionable indexes. Their field lists and sample rows are separate detail candidates
    # so exact controls/rows are never displaced by collection internals.
    for collection_index, (collection, full) in enumerate(zip(scoped.collections, full_collections)):
        backing = None
        backing_order = None
        for row in collection.rows:
            for element_id in row.actions:
                if element_id in order_by_id:
                    backing = by_id[element_id]
                    backing_order = order_by_id[element_id]
                    break
            if backing is None:
                for cell in row.cells:
                    if cell.ref in order_by_id:
                        backing = by_id[cell.ref]
                        backing_order = order_by_id[cell.ref]
                        break
            if backing is not None:
                break
        order = backing_order if backing_order is not None else after_elements + collection_index
        tier = max(query.exact_tier(full['name']), query.exact_tier(full.get('label') or ''))
        # A compact collection schema is the entry point to read_rows. Keep it ahead of generic
        # UIA navigation/control inventories so a small UIA budget does not hide the listing itself;
        # full row traversal remains available through read_rows and is not copied into snapshots.
        uia_collection_priority = getattr(state, "adapter", "") == "uia"
        if uia_collection_priority:
            tier = max(tier, 1)
        if uia_collection_priority and full.get("sample_row") is None:
            summary = {key: full[key] for key in ("name", "handle", "coverage") if key in full}
        else:
            summary = {**full, 'fields': [], 'sample_row': None}
        summaries[collection_index] = summary
        collection_boost = bool(oracle and oracle.collection(collection))
        sample_boost = bool(oracle and collection.rows and oracle.row(collection, collection.rows[0]))
        candidates.append(_Candidate(
            _priority(tier, 0, _attention(backing), 2, _current_signal(backing), order, 1),
            'collections',
            summary,
            collection_index,
            boosted=collection_boost or sample_boost,
        ))
        detail_order = after_elements + 1000 + collection_index * 2
        fields = full.get('fields') or []
        if fields:
            # Column names are the schema every read_rows call needs; without them agents guess column
            # names and pay unknown-column round-trips. UIA keeps this compact high-priority schema;
            # AX preserves main's snapshot ordering and field list.
            if state.adapter == "uia":
                field_priority = _priority(tier, 0, 0, 2, 0, order, 1)
                visible_fields = fields[:8]
                field_boosted = True
            else:
                field_priority = _priority(0, 0, 0, 0, 0, detail_order, 4)
                visible_fields = fields
                field_boosted = collection_boost
            candidates.append(_Candidate(
                field_priority,
                'fields',
                visible_fields,
                collection_index,
                len(fields),
                boosted=field_boosted,
            ))
        if full.get('sample_row') is not None:
            # Desktop only: the sample row is the row shape every read_rows call pattern-matches against;
            # it prices at one short row of strings, so it ranks with the collection schema rather than
            # behind the long tail of navigation entries — otherwise marginal trailing entries crowd it
            # out of a saturated budget. Web packing order is unchanged (published-results contract).
            sample_priority = _priority(tier, 0, 0, 2, 0, order, 1) if state.adapter == "uia" else _priority(0, 0, 0, 0, 0, detail_order + 1, 5)
            candidates.append(_Candidate(
                sample_priority,
                'sample_rows',
                full['sample_row'],
                collection_index,
                1,
                boosted=sample_boost,
            ))

    # View metadata is useful when relevant, but irrelevant metadata must not displace exact content.
    metadata = (
        ('breadcrumb', infer_breadcrumb(scoped, edges)),
        ('active_filters', active_filters),
        ('active_sort', active_sort),
    )
    metadata_order = after_elements + 2000
    for section, values in metadata:
        for index, value in enumerate(values):
            tier = query.exact_tier(value)
            candidates.append(_Candidate(
                _priority(tier, 0, 0, 0, 0, metadata_order + index, 3),
                section,
                value,
            ))
        metadata_order += 100

    def is_empty_sample_collection(candidate: _Candidate) -> bool:
        return (
            candidate.section == "collections"
            and candidate.collection is not None
            and 0 <= candidate.collection < len(full_collections)
            and full_collections[candidate.collection].get("sample_row") is None
        )

    if getattr(state, "adapter", "") == "uia":
        def uia_budget_order(candidate: _Candidate) -> tuple[Any, ...]:
            if (
                file_field is not None
                and candidate.section == "other_controls"
                and projections.get(id(candidate)) == node_key(file_field)
            ):
                return (-1, 0, candidate.priority)
            if candidate.section == "other_controls":
                role = str(candidate.value.get("role") or "").casefold() if isinstance(candidate.value, dict) else ""
                if role in {"combobox", "textbox", "searchbox", "spinbutton", "spinner", "edit"}:
                    rank = 6
                elif role in {"checkbox", "radio"}:
                    rank = 5
                elif role == "button":
                    rank = 4
                else:
                    rank = 0
                return (1, -rank, candidate.priority)
            if is_empty_sample_collection(candidate):
                return (3, 0, candidate.priority)
            return (0, 0, candidate.priority)

        ranked = sorted(candidates, key=uia_budget_order)
    else:
        ranked = sorted(candidates, key=lambda candidate: candidate.priority)
    if getattr(state, "adapter", "") == "uia":
        # Preserve focused/selected/current controls at any budget, then put the promoted collection
        # metadata before generic inventories. Relevance still orders candidates inside each group.
        ranked.sort(key=lambda candidate: (
            0 if candidate.priority[2] < 0 or candidate.priority[4] <= -2 else 1,
            uia_budget_order(candidate),
        ))

    def base_data() -> dict[str, Any]:
        data: dict[str, Any] = {
            'surface': {
                'id': state.id,
                'adapter': state.adapter,
                'kind': state.kind,
                'title': page.title,
                'url': page.url,
                **({"document": page.document} if getattr(page, "document", "") else {}),
            },
        }
        canonical = canonical_navigation_hint(scoped, state)
        if canonical:
            data['canonical'] = canonical
        if text:
            data['find'] = {'text': text, 'matches': []}
        if root:
            data['root'] = root
        data['budget'] = {'requested': budget, 'estimated_tokens': 0}
        return data

    if state.adapter == "uia":
        # Measured on Windows only; macOS keeps main's per-control examples.
        _dedupe_control_examples(candidates)
    # Fast path: when the complete response fits, keep it intact and omit all omission/continuation metadata.
    full_data = base_data()
    full_data['breadcrumb'] = list(infer_breadcrumb(scoped, edges))
    full_data['navigation'] = [candidate.value for candidate in sorted(
        (c for c in candidates if c.section == 'navigation'), key=lambda c: c.priority[5]
    )]
    full_data['active_filters'] = list(active_filters)
    full_data['active_sort'] = list(active_sort)
    full_data['collections'] = full_collections
    if getattr(state, "adapter", "") == "uia":
        # Goal-relevance ordering: the relevance tuple (tier, bm25, attention, interactive, current)
        # precedes positional order so goal-matching, focused and selected controls surface first.
        # Entries keep their exact shape — representation stays uniform, only the order changes.
        full_data['other_controls'] = [candidate.value for candidate in sorted(
            (c for c in candidates if c.section == 'other_controls'), key=lambda c: c.priority
        )]
    else:
        full_data['other_controls'] = [candidate.value for candidate in sorted(
            (c for c in candidates if c.section == 'other_controls'), key=lambda c: c.priority[5]
        )]
    if text:
        full_data['find']['matches'] = [candidate.value for candidate in ranked if candidate.section == 'find_matches']
    _drop_empty_snapshot_sections(full_data)
    if getattr(state, "adapter", "") == "uia":
        full_data = compact_uia_data(full_data)
    full_tokens = _estimate(state, full_data, redact)
    if full_tokens <= budget:
        return full_data
    if oracle:
        ranked.sort(key=lambda candidate: not candidate.boosted)

    if query.words and relevance_enabled() and (relevance_fusion_enabled() or not any(c.priority[0] <= -2 for c in ranked)):
        projection_keys: list[tuple[str, str]] = []
        model_candidates: list[RelevanceCandidate] = []
        seen_projections: set[tuple[str, str]] = set()
        for candidate in ranked:
            projection = projections.get(id(candidate))
            if projection is None or projection in seen_projections or candidate.section not in ('find_matches', 'navigation', 'other_controls'):
                continue
            value = candidate.value
            if not isinstance(value, dict):
                continue
            seen_projections.add(projection)
            projection_keys.append(projection)
            model_candidates.append(RelevanceCandidate(
                value.get('label') or value.get('text') or '',
                value.get('role') or value.get('kind') or ('row' if 'row_key' in value else 'link'),
                value.get('parent') or value.get('collection') or ' '.join(value.get('path', [])[:-1]),
            ))
        order = list(range(len(model_candidates)))
        if relevance_fusion_enabled():
            accepted = rerank_fusion(text or '', model_candidates, revision=(state.id, state.revision))
        else:
            accepted = rerank_relevance(
                text or '',
                model_candidates,
                order,
                confident=False,
                revision=(state.id, state.revision),
            )
        promoted = {
            projection_keys[index]: position
            for position, (index, _score) in enumerate(accepted)
            if index < len(projection_keys)
        }
        if promoted:
            ranked.sort(key=lambda c: (
                projections.get(id(c)) not in promoted,
                promoted.get(projections.get(id(c)), 0),
                c.priority,
            ))

    totals = {
        'find_matches': sum(1 for c in candidates if c.section == 'find_matches'),
        'navigation': sum(1 for c in candidates if c.section == 'navigation'),
        'other_controls': sum(1 for c in candidates if c.section == 'other_controls'),
        'collections': sum(1 for c in candidates if c.section == 'collections'),
        'fields': sum(c.count for c in candidates if c.section == 'fields'),
        'sample_rows': sum(c.count for c in candidates if c.section == 'sample_rows'),
        'breadcrumb': sum(1 for c in candidates if c.section == 'breadcrumb'),
        'active_filters': sum(1 for c in candidates if c.section == 'active_filters'),
        'active_sort': sum(1 for c in candidates if c.section == 'active_sort'),
    }
    included = {key: 0 for key in totals}
    accepted: list[_Candidate] = []
    accepted_collections: set[int] = set()
    accepted_projections: set[tuple[str, str]] = set()
    omission_order = (
        'find_matches', 'navigation', 'other_controls', 'collections', 'fields', 'sample_rows',
        'breadcrumb', 'active_filters', 'active_sort',
    )
    continuation = 'Use snapshot(budget=...) or snapshot(root=...) to see more; use find(text=...) to search.'

    def omitted_counts() -> dict[str, int]:
        return {
            key: totals[key] - included[key]
            for key in omission_order
            if totals[key] - included[key] > 0
        }

    def refresh_omitted() -> None:
        omitted = omitted_counts()
        if omitted:
            data['omitted'] = omitted
            data['continuation'] = continuation
        else:
            data.pop('omitted', None)
            data.pop('continuation', None)

    sizer = _SnapshotEnvelopeSizer(state, budget=budget, text=text, root=root, continuation=continuation, redact=redact)
    sizer.set_page_identity(page.title, page.url)
    account = _SizeAccount.empty(omission_order)
    fragment_sizes: dict[int, int] = {}

    def fragment_size(candidate: _Candidate) -> int:
        ident = id(candidate)
        if ident not in fragment_sizes:
            size = _redacted_json_len(candidate.value, redact)
            if candidate.section == 'fields':
                size -= len('[]')
            elif candidate.section == 'sample_rows':
                size -= len('null')
            fragment_sizes[ident] = size
        return fragment_sizes[ident]

    def account_add(candidate: _Candidate) -> None:
        size = fragment_size(candidate)
        if candidate.section == 'collections' and candidate.collection is not None:
            account.collections[candidate.collection] = {'base': size, 'fields_delta': 0, 'sample_delta': 0}
        elif candidate.section == 'fields' and candidate.collection is not None:
            account.collections[candidate.collection]['fields_delta'] += size
        elif candidate.section == 'sample_rows' and candidate.collection is not None:
            account.collections[candidate.collection]['sample_delta'] += size
        else:
            account.sections[candidate.section].append(size)

    def account_remove(candidate: _Candidate) -> None:
        if candidate.section == 'collections' and candidate.collection is not None:
            del account.collections[candidate.collection]
        elif candidate.section == 'fields' and candidate.collection is not None:
            account.collections[candidate.collection]['fields_delta'] -= fragment_size(candidate)
        elif candidate.section == 'sample_rows' and candidate.collection is not None:
            account.collections[candidate.collection]['sample_delta'] -= fragment_size(candidate)
        else:
            account.sections[candidate.section].pop()

    data = base_data()
    minimum_exceeded = (_estimate(state, data, redact) if _legacy_budgeting else sizer.tokens(account, {})) > budget

    def attach(candidate: _Candidate):
        section = candidate.section
        if section == 'fields':
            summary = summaries[candidate.collection]
            previous = summary.get('fields', [])
            summary['fields'] = candidate.value
            return lambda: summary.__setitem__('fields', previous)
        if section == 'sample_rows':
            summary = summaries[candidate.collection]
            previous = summary.get('sample_row')
            summary['sample_row'] = candidate.value
            return lambda: summary.__setitem__('sample_row', previous)
        if section == 'find_matches':
            target = data['find']['matches']
        else:
            target = data.setdefault(section, [])
        target.append(candidate.value)

        def undo() -> None:
            target.pop()
            if section != 'find_matches' and not target:
                data.pop(section, None)

        return undo

    def rebuild_output() -> None:
        # Collection summaries are shared mutable objects. Incremental packing does not attach details
        # during candidate selection, so rebuild must reconstruct that nested state exactly from the
        # accepted detail candidates rather than merely copying the top-level summary references.
        for summary in summaries.values():
            summary['fields'] = []
            summary['sample_row'] = None
        for candidate in accepted:
            if candidate.section == 'fields' and candidate.collection is not None:
                summaries[candidate.collection]['fields'] = candidate.value
            elif candidate.section == 'sample_rows' and candidate.collection is not None:
                summaries[candidate.collection]['sample_row'] = candidate.value

        def ordered(section: str) -> list[Any]:
            if section == 'other_controls' and getattr(state, "adapter", "") == "uia":
                return [c.value for c in sorted(
                    (c for c in accepted if c.section == section), key=lambda c: (not c.boosted, c.priority)
                )]
            return [c.value for c in sorted(
                (c for c in accepted if c.section == section), key=lambda c: (not c.boosted, c.priority[5])
            )]

        data['breadcrumb'] = ordered('breadcrumb')
        data['navigation'] = ordered('navigation')
        data['active_filters'] = ordered('active_filters')
        data['active_sort'] = ordered('active_sort')
        data['collections'] = ordered('collections')
        data['other_controls'] = ordered('other_controls')
        if text:
            data['find']['matches'] = [c.value for c in accepted if c.section == 'find_matches']

    blocking_tier = 0
    selection = () if minimum_exceeded else ranked
    accepted_empty_collections = 0
    for candidate in selection:
        if (
            getattr(state, "adapter", "") == "uia"
            and is_empty_sample_collection(candidate)
            and accepted_empty_collections >= 3
        ):
            continue
        tier = -candidate.priority[0]
        if blocking_tier and tier < blocking_tier:
            break
        if candidate.section in {'fields', 'sample_rows'} and candidate.collection not in accepted_collections:
            continue
        undo = attach(candidate) if _legacy_budgeting else None
        included[candidate.section] += candidate.count
        account_add(candidate)
        if _legacy_budgeting:
            refresh_omitted()
        tokens = _estimate(state, data, redact) if _legacy_budgeting else sizer.tokens(account, omitted_counts())
        if tokens <= budget:
            accepted.append(candidate)
            if candidate.section == 'collections' and candidate.collection is not None:
                accepted_collections.add(candidate.collection)
                if is_empty_sample_collection(candidate):
                    accepted_empty_collections += 1
            if candidate.section == 'find_matches' and id(candidate) in projections:
                accepted_projections.add(projections[id(candidate)])
            continue
        if undo is not None:
            undo()
        included[candidate.section] -= candidate.count
        account_remove(candidate)
        duplicate_with_projection = (
            candidate.section in {'navigation', 'other_controls'}
            and id(candidate) in projections
            and projections[id(candidate)] in accepted_projections
        )
        if not candidate.boosted and tier >= 2 and not duplicate_with_projection:
            blocking_tier = max(blocking_tier, tier)

    rebuild_output()
    refresh_omitted()
    _drop_empty_snapshot_sections(data)
    if getattr(state, "adapter", "") == "uia":
        data = compact_uia_data(data)
    tokens = sizer.tokens(account, omitted_counts())
    exceeded = tokens > budget
    data['budget']['estimated_tokens'] = tokens
    if exceeded:
        data['budget']['exceeded'] = True
        data['budget']['note'] = 'snapshot projection exceeds the requested budget; use root= or a larger budget'
    if _legacy_budgeting or exceeded:
        data['budget']['estimated_tokens'] = _estimate(state, data, redact)
    elif data['budget'].get('exceeded') is False:
        data['budget'].pop('exceeded', None)
    return data
