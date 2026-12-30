"""Windows UI Automation extraction and serialized-tree conversion.

`page_from_tree` is platform-neutral and fully testable on any OS: it converts a serialized UIA tree (the
shape emitted by `serialize_uia_window`) into the shared records.Page model. Live extraction is a thin
Windows-only pywinauto layer and is never imported or required on macOS/Linux.
"""

from __future__ import annotations

import hashlib
import re
import sys
from typing import Any, Iterable
from urllib.parse import quote

from grounder.records import Cell, Collection, Element, Page, Row, validate_element
from grounder.extract.explorer_identity import NameInventory, RowIndex, normalize

CONTROL_ROLES = {
    "button": "button",
    "splitbutton": "button",
    "hyperlink": "link",
    "edit": "textbox",
    "search": "searchbox",
    "searchbox": "searchbox",
    "checkbox": "checkbox",
    "radiobutton": "radio",
    "combobox": "combobox",
    "listitem": "option",
    "treeitem": "treeitem",
    "dataitem": "text",
    "slider": "slider",
    "spinner": "textbox",
    "tabitem": "tab",
    "menuitem": "menuitem",
    "text": "text",
    "image": "image",
    "document": "textbox",
    "headeritem": "button",
    "list": "other",
    "table": "other",
    "grid": "other",
    "tree": "other",
}
ACTIONABLE_TYPES = {
    "button", "splitbutton", "hyperlink", "edit", "search", "searchbox", "checkbox", "radiobutton",
    "combobox", "listitem", "treeitem", "dataitem", "slider", "spinner", "tabitem", "menuitem", "document",
    "headeritem",
}
COLLECTION_TYPES = {"table": "table", "grid": "grid", "list": "list", "tree": "list"}
ROW_TYPES = {"dataitem", "listitem", "treeitem"}


def _ctype(node: dict[str, Any]) -> str:
    return str(node.get("control_type") or node.get("controlType") or "").replace("ControlType.", "").strip().lower()


def _name(node: dict[str, Any]) -> str:
    return " ".join(str(node.get("semantic_name") or node.get("visible_text") or node.get("name") or node.get("label") or "").split())


def _children(node: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in node.get("children", []) if isinstance(c, dict)]


def _rect(node: dict[str, Any], fallback: Iterable[float]) -> list[float]:
    raw = node.get("rect") or node.get("bounds") or node.get("bounding_rectangle") or list(fallback)
    try:
        out = [float(v) for v in raw[:4]]
    except (TypeError, ValueError, IndexError):
        out = [0.0, 0.0, 0.0, 0.0]
    return out if len(out) == 4 else [0.0, 0.0, 0.0, 0.0]


def _patterns(node: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = node.get("patterns") or {}
    out: dict[str, dict[str, Any]] = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            normal = re.sub(r"[^a-z0-9]", "", str(key).casefold())
            out[normal] = dict(value or {}) if isinstance(value, dict) else {"present": bool(value)}
    return out


def _present_pattern(node: dict[str, Any], name: str) -> bool:
    return name in _patterns(node)


def _toggle_state(node: dict[str, Any]) -> bool | str | None:
    pattern = _patterns(node).get("toggle")
    if not pattern:
        return None
    raw = pattern.get("state", pattern.get("toggle_state", pattern.get("value")))
    if isinstance(raw, str):
        folded = raw.casefold()
        if folded in {"on", "checked", "true", "1"}:
            return True
        if folded in {"indeterminate", "mixed", "2"}:
            return "mixed"
        if folded in {"off", "unchecked", "false", "0"}:
            return False
    if raw in (1, True):
        return True
    if raw == 2:
        return "mixed"
    if raw in (0, False):
        return False
    return None


def _selected(node: dict[str, Any]) -> bool | None:
    pattern = _patterns(node).get("selectionitem")
    if not pattern:
        raw = node.get("selected")
        return bool(raw) if raw is not None else None
    raw = pattern.get("is_selected", pattern.get("selected"))
    return bool(raw) if raw is not None else None


def _expanded(node: dict[str, Any]) -> bool | None:
    pattern = _patterns(node).get("expandcollapse")
    if not pattern:
        raw = node.get("expanded")
        return bool(raw) if raw is not None else None
    raw = str(pattern.get("state", "")).casefold()
    if raw in {"expanded", "1"}:
        return True
    if raw in {"collapsed", "0"}:
        return False
    return None


def _value(node: dict[str, Any]) -> str | None:
    patterns = _patterns(node)
    if "value" in patterns:
        raw = patterns["value"].get("value")
        return None if raw is None else str(raw)
    if "rangevalue" in patterns:
        raw = patterns["rangevalue"].get("value")
        return None if raw is None else str(raw)
    raw = node.get("value")
    return None if raw is None else str(raw)


def _node_id(node: dict[str, Any], path: str) -> str:
    for key in ("runtime_id", "runtimeId"):
        value = node.get(key)
        if value not in (None, ""):
            # Runtime ids are long numeric chains whose discriminating entropy sits in one or two
            # segments; they serialize verbatim into every ref the model reads and writes. A stable
            # 10-hex digest keeps re-resolution deterministic while costing a third of the tokens.
            digest = hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:8]
            return f"uia-h{digest}"
    for key in ("automation_id", "automationId"):
        value = node.get(key)
        if value not in (None, ""):
            text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value))[:64]
            return f"uia-{text}"
    return f"uia-{path}"


def _content_node_digest(node: dict[str, Any], ancestors: tuple[Any, ...]) -> str:
    """Path-independent identity digest: control type, own name, and the nearest two ancestor
    type:name pairs — the same context extraction displays. Qt and other providers that expose no
    runtime or automation ids otherwise fall back to tree-position ids, which reorder under every
    virtualization or layout shift and silently break confirmations and rebinding on exactly those
    apps. Collisions between same-named siblings still dedupe positionally within one extraction.
    """
    chain = "".join(
        f"{str(ancestor.get('control_type') or '')}{str(ancestor.get('name') or '')}"
        for ancestor in ancestors[-2:]
    )
    content = f"{str(node.get('control_type') or '')}{str(node.get('name') or '')}{chain}"
    return hashlib.sha256(content.encode("utf-8")).hexdigest()[:8]


def uia_element_node_id(node: dict[str, Any], path: str, used_ids: set[str], ancestors: tuple[Any, ...] = ()) -> str:
    """Return the deterministic live node id for one serialized UIA node, deduplicated in pre-order."""
    base = _node_id(node, path)
    if base == f"uia-{path}":
        # The bare path fallback means the provider gave no stable identity of its own; substitute
        # content identity so the id survives tree reordering. It carries the same uia-h trust class:
        # type+name+parent-chain proves the element at least as strongly as the OS runtime id does.
        base = f"uia-h{_content_node_digest(node, ancestors)}"
    node_id = base
    suffix = 2
    while node_id in used_ids:
        node_id = f"{base}-{suffix}"
        suffix += 1
    used_ids.add(node_id)
    return node_id


def _parse_number_unit(text: str) -> tuple[int | float | None, str]:
    s = " ".join(text.split())
    match = re.fullmatch(r"(-?\d[\d,]*(?:\.\d+)?)\s*([A-Za-z%$€£]+)?", s)
    if not match:
        return None, ""
    try:
        number = float(match.group(1).replace(",", ""))
    except ValueError:
        return None, ""
    value: int | float = int(number) if number.is_integer() else number
    return value, match.group(2) or ""


def _relative_box(rect: list[float], window: list[float]) -> list[float]:
    ww, wh = max(window[2], 1.0), max(window[3], 1.0)
    return [
        (rect[0] - window[0]) / ww,
        (rect[1] - window[1]) / wh,
        rect[2] / ww,
        rect[3] / wh,
    ]


def _cell_text(node: dict[str, Any]) -> str:
    if node.get("semantic_name"):
        return _name(node)
    value = _value(node)
    if _ctype(node) in {"edit", "textbox", "search", "searchbox"} and value not in (None, ""):
        return str(value)
    return _name(node)


def _text_descendants(node: dict[str, Any]) -> list[dict[str, Any]]:
    direct = []
    for child in _children(node):
        ctype = _ctype(child)
        if ctype in {"text", "edit", "textbox", "search", "searchbox"} and _cell_text(child):
            direct.append(child)
        elif ctype not in ROW_TYPES and ctype not in COLLECTION_TYPES:
            direct.extend(_text_descendants(child))
    return direct


def _group_name(ancestors: tuple[dict[str, Any], ...]) -> str:
    for parent in reversed(ancestors):
        if _ctype(parent) in {"group", "pane", "groupbox"} and _name(parent):
            return _name(parent)
    return ""


def is_included_uia_node(node: dict[str, Any]) -> bool:
    """Whether a serialized UIA node becomes a flat element; shared by extraction and live resolution."""
    ctype = _ctype(node)
    role = CONTROL_ROLES.get(ctype, "unknown")
    name = _name(node) or str(_value(node) or "")
    empty_named_collection = ctype in COLLECTION_TYPES and bool(name) and not any(_ctype(child) in ROW_TYPES for child in _children(node))
    return role != "unknown" and (ctype in ACTIONABLE_TYPES or empty_named_collection or (ctype == "text" and bool(name)))


def _is_dialog(node: dict[str, Any]) -> bool:
    if bool(node.get("is_dialog")) or bool(node.get("CurrentIsDialog")):
        return True
    window = _patterns(node).get("window")
    return bool(window and any(window.get(key) for key in ("modal", "is_modal", "CurrentIsModal", "IsModal")))


def _flatten_tree(root: dict[str, Any], window: list[float]) -> tuple[list[Element], dict[int, int]]:
    elements: list[Element] = []
    object_to_element: dict[int, int] = {}
    used_ids: set[str] = set()

    def focused_ancestors(node: dict[str, Any], ancestors: tuple[dict[str, Any], ...] = ()) -> tuple[dict[str, Any], ...] | None:
        if node.get("focused"):
            return ancestors
        for child in _children(node):
            found = focused_ancestors(child, (*ancestors, node))
            if found is not None:
                return found
        return None

    focus_region = None
    ancestors_to_focus = focused_ancestors(root)
    if ancestors_to_focus:
        focus_region = next(
            (node for node in reversed(ancestors_to_focus) if node is not root and _ctype(node) in {"group", "pane", "groupbox", "toolbar", "tab"}),
            None,
        )

    def visit(node: dict[str, Any], path: str, ancestors: tuple[dict[str, Any], ...], active: bool = False) -> None:
        ctype = _ctype(node)
        offscreen = bool(node.get("offscreen", node.get("is_offscreen", False)))
        active = active or node is focus_region or (not offscreen and (ctype == "menu" or _is_dialog(node)))
        role = CONTROL_ROLES.get(ctype, "unknown")
        name = _name(node) or str(_value(node) or "")
        in_titlebar = any(_ctype(ancestor) == "titlebar" for ancestor in ancestors)
        if is_included_uia_node(node):
            node_id = uia_element_node_id(node, path, used_ids, ancestors)
            rect = _rect(node, [0, 0, 0, 0])
            context_parts = [_name(parent) for parent in ancestors[-2:] if _name(parent)]
            checked = _toggle_state(node)
            selected = _selected(node)
            expanded = _expanded(node)
            if ctype == "radiobutton" and checked is None:
                checked = bool(node.get("checked")) if node.get("checked") is not None else None
                if checked is None:
                    checked = selected
                if checked is True:
                    selected = True
            element = validate_element({
                "id": len(elements),
                "role": role,
                "text": name,
                "context": " · ".join(context_parts),
                "tag": ctype,
                "box": _relative_box(rect, window),
                "abs_box": rect,
                "in_viewport": not offscreen,
                "enabled": bool(node.get("enabled", node.get("is_enabled", True))),
                "readonly": role in {"textbox", "searchbox", "combobox"} and bool(_patterns(node).get("value", {}).get("readonly")),
                "source": "ax",
                "checked": checked,
                "selected": selected,
                "value": _value(node),
                "expanded": expanded,
                "group": _group_name(ancestors) if ctype in {"radiobutton", "checkbox"} else "",
                "node_id": node_id,
                "focused": bool(node.get("focused")),
                "active_region": active,
                "chrome": in_titlebar,
            })
            object_to_element[id(node)] = element.id
            elements.append(element)
        for index, child in enumerate(_children(node)):
            visit(child, f"{path}.{index}", (*ancestors, node), active)

    visit(root, "0", ())
    return elements, object_to_element


def _cell_from_node(column: str, node: dict[str, Any] | None, text: str, object_to_element: dict[int, int], row_node: dict[str, Any]) -> Cell:
    value, unit = _parse_number_unit(text)
    state: dict[str, Any] = {}
    checked = _toggle_state(row_node)
    if checked is not None:
        state["checked"] = checked
    patterns = _patterns(row_node)
    if "rangevalue" in patterns:
        rv = patterns["rangevalue"]
        if rv.get("value") is not None:
            try:
                value = float(rv["value"])
                if float(value).is_integer():
                    value = int(value)
                maximum = rv.get("maximum", rv.get("max"))
                if maximum is not None:
                    state["of"] = float(maximum)
            except (TypeError, ValueError):
                pass
    ref = object_to_element.get(id(node)) if node is not None else None
    if ref is None:
        ref = object_to_element.get(id(row_node))
    return Cell(column=column, text=text, value=value, unit=unit, state=state, ref=ref)


def _row_actions(row_node: dict[str, Any], object_to_element: dict[int, int]) -> list[int]:
    out: list[int] = []

    def visit(node: dict[str, Any]) -> None:
        ctype = _ctype(node)
        if ctype in ACTIONABLE_TYPES and id(node) in object_to_element:
            ref = object_to_element[id(node)]
            if ref not in out:
                out.append(ref)
        for child in _children(node):
            visit(child)

    visit(row_node)
    return out


def _row_key(node: dict[str, Any], index: int) -> tuple[str, str]:
    for key in ("automation_id", "automationId", "runtime_id", "runtimeId"):
        value = node.get(key)
        if value not in (None, ""):
            return str(value), "source_id"
    name = _name(node)
    return (name or f"row-{index}"), ("source_id" if name else "position")


def _collection_rows(
    collection_node: dict[str, Any], kind: str, columns: list[dict[str, str]], object_to_element: dict[int, int]
) -> list[Row]:
    rows: list[Row] = []

    def add_row(node: dict[str, Any], index: int, depth: int, parent_key: str | None) -> None:
        texts = _text_descendants(node)
        labels = [c["id"] for c in columns]
        if not labels:
            width = max(1, len(texts))
            labels = [f"c{i + 1}" for i in range(width)]
            for ident in labels:
                columns.append({"id": ident, "label": ident.upper()})
        cells: list[Cell] = []
        if texts:
            for pos, text_node in enumerate(texts[: len(labels)]):
                cells.append(_cell_from_node(labels[pos], text_node, _cell_text(text_node), object_to_element, node))
        elif _name(node):
            cells.append(_cell_from_node(labels[0], None, _name(node), object_to_element, node))
        key, quality = _row_key(node, len(rows) if index is None else index)
        selected = _selected(node)
        expanded = _expanded(node)
        child_rows = [c for c in _children(node) if _ctype(c) in ROW_TYPES]
        unvisited = node.get("unvisited")
        if unvisited is None and expanded is False and node.get("child_count") is not None:
            unvisited = node.get("child_count")
        rows.append(Row(
            key=key,
            key_quality=quality if quality in {"source_id", "href", "position"} else "position",
            cells=cells,
            actions=_row_actions(node, object_to_element),
            depth=depth if kind == "list" or depth else None,
            parent_key=parent_key,
            selected=selected,
            expanded=expanded,
            unvisited=int(unvisited) if isinstance(unvisited, int) else None,
        ))
        for child_index, child in enumerate(child_rows):
            add_row(child, child_index, depth + 1, key)

    direct_rows = [c for c in _children(collection_node) if _ctype(c) in ROW_TYPES]
    for index, node in enumerate(direct_rows):
        add_row(node, index, 0, None)
    return rows


def _scroll_state(node: dict[str, Any]) -> tuple[float | None, float | None, bool]:
    """Vertical scroll facts for one serialized node: percent, viewsize, vertically-scrollable."""
    patterns = node.get("patterns") or {}
    scroll = patterns.get("Scroll") or patterns.get("scroll") or {}
    if not isinstance(scroll, dict):
        return None, None, False

    def number(value: Any) -> float | None:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    return (
        number(scroll.get("vertical_percent")),
        number(scroll.get("vertical_viewsize")),
        bool(scroll.get("vertical")),
    )


def _scroll_pager(node: dict[str, Any], rows: list[Row], object_to_element: dict[int, int]) -> dict[str, Any]:
    """Pager metadata for a virtualized scrollable collection.

    Desktop lists do not page with buttons: they virtualize rows outside the viewport and advance by
    scrolling. When the scroll position shows more content in a direction, the pager points at the first
    row's element — rows are always actionable elements and the scroll dispatch walks from any row to the
    nearest scrollable owner. `kind` tells the dispatch layer this is scroll advancement, not a click.
    """
    percent, viewsize, scrollable = _scroll_state(node)
    if not scrollable or percent is None or percent < 0 or not rows:
        return {}
    row_node = None

    def first_row_node(candidate: dict[str, Any]) -> dict[str, Any] | None:
        for child in _children(candidate):
            if _ctype(child) in ROW_TYPES:
                return child
        return None

    row_node = first_row_node(node)
    if row_node is None:
        return {}
    element_index = object_to_element.get(id(row_node))
    if element_index is None:
        return {}
    pager: dict[str, Any] = {"kind": "scroll"}
    size = viewsize if viewsize is not None and viewsize > 0 else 0.0
    # UIA reports percent within the scrollable range: 0 is the top and 100 the bottom. Some providers
    # never reach exactly 100, so leave a small epsilon; viewsize of 100 means no scrolling at all.
    if percent > 0.5:
        pager["prev_ref"] = element_index
    if size < 99.5 and percent < 99.5:
        pager["next_ref"] = element_index
    return pager


def _join_realized_row_actions(collection_node: dict[str, Any], rows: list[Row], object_to_element: dict[int, int]) -> None:
    """Attach actionable element ids of realized UIA rows to direct-read rows of the same collection.

    The shell/direct channels enumerate every row cheaply but carry no element identity, so found rows
    were not clickable and agents fell back to coordinates plus screenshot verification — the dominant
    waste in Explorer manipulation tasks. The visible slice still exists as realized row nodes in the
    tree; matching them by display name restores click/select actionability for exactly those rows.
    Hidden-extension matches require unique stems in the full direct inventory and a unique
    realized row. Semantic/path identities override display names; no action is shared by rows.
    """
    realized = [child for child in _children(collection_node) if _ctype(child) in ROW_TYPES]
    if not realized:
        return
    viewport = RowIndex(realized)
    # Keep all possible collisions, even when the colliding file is offscreen.
    # Only names or final-dot prefixes visible in this viewport need indexing.
    candidates: list[tuple[Row, str]] = []
    for row in rows:
        first = row.cells[0].text if row.cells else ""
        name = normalize(first or next((cell.text for cell in row.cells if cell.text), ""))
        if name in viewport.full or name in viewport.display or name.rpartition(".")[0] in viewport.display:
            candidates.append((row, name))
    inventory = NameInventory([name for _, name in candidates])
    assignments: dict[int, list[Row]] = {}
    for row, name in candidates:
        index = viewport.match(name, inventory)
        if index is not None:
            assignments.setdefault(index, []).append(row)
    for index, matched in assignments.items():
        if len(matched) == 1 and not matched[0].actions:
            matched[0].actions = _row_actions(realized[index], object_to_element)


def _direct_rows(provided: dict[str, Any], columns: list[dict[str, str]]) -> list[Row]:
    """Build Row records from direct-read cell text (for example the SysListView32 fast path).

    Keys are positional because the native control exposes no stable per-row identity; content
    fingerprints still protect merge logic downstream. Values keep the number/unit parsing the
    UIA path applies so sort and compare semantics are unchanged.
    """
    labels = [c["id"] for c in columns]
    rows: list[Row] = []
    for index, texts in enumerate(provided.get("rows") or []):
        if not labels:
            width = max(1, len(texts))
            labels = [f"c{i + 1}" for i in range(width)]
            for ident in labels:
                columns.append({"id": ident, "label": ident.upper()})
        cells: list[Cell] = []
        for pos, text in enumerate(texts[: len(labels)]):
            value, unit = _parse_number_unit(str(text))
            cells.append(Cell(column=labels[pos], text=str(text), value=value, unit=unit, state={}, ref=None))
        rows.append(Row(key=f"row-{index}", key_quality="position", cells=cells, actions=[]))
    return rows


def _collections(root: dict[str, Any], object_to_element: dict[int, int], row_provider: Any = None) -> list[Collection]:
    out: list[Collection] = []

    def headers_for(node: dict[str, Any]) -> list[dict[str, str]]:
        explicit = node.get("columns")
        if isinstance(explicit, list) and explicit:
            return [
                {"id": re.sub(r"[^a-z0-9]+", "-", str(c).casefold()).strip("-") or f"c{i + 1}", "label": str(c)}
                for i, c in enumerate(explicit)
            ]
        header = next((c for c in _children(node) if _ctype(c) in {"header", "headerrow"}), None)
        if header:
            out: list[dict[str, str]] = []
            index = 0
            for child in _children(header):
                label = _name(child)
                if not label:
                    continue
                index += 1
                entry: dict[str, Any] = {"id": re.sub(r"[^a-z0-9]+", "-", label.casefold()).strip("-") or f"c{index}", "label": label}
                ref = object_to_element.get(id(child))
                if ref is not None:
                    entry["ref"] = ref
                out.append(entry)
            return out
        return []

    def visit(node: dict[str, Any]) -> None:
        ctype = _ctype(node)
        if ctype in COLLECTION_TYPES:
            columns = headers_for(node)
            provided = row_provider(node) if row_provider is not None else None
            if provided is not None:
                wanted = [c for c in (provided.get("columns") or []) if str(c).strip()]
                if wanted:
                    columns = [
                        {"id": re.sub(r"[^a-z0-9]+", "-", str(label).casefold()).strip("-") or f"c{i + 1}", "label": str(label)}
                        for i, label in enumerate(wanted)
                    ]
                rows = _direct_rows(provided, columns)
                _join_realized_row_actions(node, rows, object_to_element)
                out.append(Collection(
                    id=f"{COLLECTION_TYPES[ctype]}-{len(out) + 1}",
                    kind=COLLECTION_TYPES[ctype],
                    label=_name(node),
                    columns=columns,
                    rows=rows,
                    coverage={"seen": len(rows), "total": int(provided.get("count") or len(rows)), "complete": True, "state": "loaded", "source": "direct"},
                    pager=None,
                ))
                for child in _children(node):
                    visit(child)
                return
            rows = _collection_rows(node, COLLECTION_TYPES[ctype], columns, object_to_element)
            if rows or _name(node):
                seen = len(rows)
                collapsed_rows = sum(1 for row in rows if row.unvisited)
                complete = not collapsed_rows
                unvisited_total = sum(r.unvisited or 0 for r in rows)
                coverage = {"seen": seen, "total": seen + unvisited_total, "complete": complete, **({"collapsed_rows": collapsed_rows} if collapsed_rows else {})}
                if not rows:
                    coverage["state"] = "empty"
                pager = _scroll_pager(node, rows, object_to_element)
                if pager.get("next_ref") is not None or pager.get("prev_ref") is not None:
                    complete = False
                    coverage["complete"] = False
                    if unvisited_total == 0:
                        # With a live pager but no collapsed-row accounting, the realized row count is
                        # a viewport artifact, not a population fact (a virtualized list realizes only
                        # the visible slice). Reporting total==seen there reads as "the list has exactly
                        # this many rows", which is false and inconsistent across scroll positions, so
                        # the honest total is unknown until the pager is exhausted.
                        coverage["total"] = None
                out.append(Collection(
                    id=f"{COLLECTION_TYPES[ctype]}-{len(out) + 1}",
                    kind=COLLECTION_TYPES[ctype],
                    label=_name(node),
                    columns=columns,
                    rows=rows,
                    coverage=coverage,
                    pager=pager or None,
                ))
        for child in _children(node):
            visit(child)

    visit(root)
    return out


def page_from_tree(raw: dict[str, Any], page_id: str = "uia", site: str = "windows", row_provider: Any = None) -> Page:
    """Convert one serialized UIA tree into a validated records.Page.

    Accepted input is either a root node object or `{"window": node}`. Node fields use snake_case or
    pywinauto-ish camelCase: `control_type`, `name`, `rect`, `enabled`, `patterns` and `children`.
    """
    root = raw.get("window") if isinstance(raw.get("window"), dict) else raw
    if not isinstance(root, dict):
        raise ValueError("UIA tree must be a node object or contain a window object")
    rect = _rect(root, raw.get("rect", [0, 0, 1, 1]) if isinstance(raw, dict) else [0, 0, 1, 1])
    width = max(1, int(rect[2] or 1))
    height = max(1, int(rect[3] or 1))
    elements, object_to_element = _flatten_tree(root, rect)
    title = str(raw.get("title") or _name(root) or page_id)
    return Page(
        page_id=page_id,
        url=f"uia://{quote(site, safe='')}",
        site=site,
        title=title,
        viewport=[width, height],
        doc_size=[width, height],
        elements=elements,
        collections=_collections(root, object_to_element, row_provider=row_provider),
    )


def _live_uia_patterns(info: Any) -> dict[str, dict[str, Any]]:
    """Read supported UIA pattern state from a pywinauto element without making conversion Windows-only."""
    element = getattr(info, "element", None)
    if element is None:
        return {}
    uia_defs = None
    try:
        from pywinauto.windows import uia_defs as modern_uia_defs

        uia_defs = modern_uia_defs
    except Exception:
        try:
            from pywinauto import uia_defines as legacy_uia_defs

            uia_defs = legacy_uia_defs
        except Exception:
            return {}

    def interface(name: str) -> Any | None:
        try:
            return uia_defs.get_elem_interface(element, name)
        except Exception:
            return None

    def current(iface: Any, *names: str) -> Any:
        for name in names:
            try:
                value = getattr(iface, name)
            except Exception:
                continue
            try:
                return int(value)
            except (TypeError, ValueError):
                return value
        return None

    patterns: dict[str, dict[str, Any]] = {}
    if interface("Invoke") is not None:
        patterns["Invoke"] = {"present": True}
    if (value := interface("Value")) is not None:
        raw = current(value, "CurrentValue")
        patterns["Value"] = {"value": "" if raw is None else str(raw), "readonly": bool(current(value, "CurrentIsReadOnly"))}
    if (selection := interface("SelectionItem")) is not None:
        patterns["SelectionItem"] = {"selected": bool(current(selection, "CurrentIsSelected"))}
    if (toggle := interface("Toggle")) is not None:
        patterns["Toggle"] = {"state": current(toggle, "CurrentToggleState")}
    if (expand := interface("ExpandCollapse")) is not None:
        patterns["ExpandCollapse"] = {"state": current(expand, "CurrentExpandCollapseState")}
    if (range_value := interface("RangeValue")) is not None:
        patterns["RangeValue"] = {
            "value": current(range_value, "CurrentValue"),
            "minimum": current(range_value, "CurrentMinimum"),
            "maximum": current(range_value, "CurrentMaximum"),
        }
    if (scroll := interface("Scroll")) is not None:
        patterns["Scroll"] = {
            "vertical": bool(current(scroll, "CurrentVerticallyScrollable")),
            "horizontal": bool(current(scroll, "CurrentHorizontallyScrollable")),
            "vertical_percent": current(scroll, "CurrentVerticalScrollPercent"),
            "vertical_viewsize": current(scroll, "CurrentVerticalViewSize"),
            "horizontal_percent": current(scroll, "CurrentHorizontalScrollPercent"),
            "horizontal_viewsize": current(scroll, "CurrentHorizontalViewSize"),
        }
    if (window := interface("Window")) is not None:
        patterns["Window"] = {"modal": bool(current(window, "CurrentIsModal"))}
    return patterns


UIA_CACHE_PROPERTY_NAMES = (
    "UIA_NamePropertyId",
    "UIA_AutomationIdPropertyId",
    "UIA_ControlTypePropertyId",
    "UIA_BoundingRectanglePropertyId",
    "UIA_IsEnabledPropertyId",
    "UIA_IsOffscreenPropertyId",
    "UIA_HasKeyboardFocusPropertyId",
    "UIA_IsDialogPropertyId",
    "UIA_RuntimeIdPropertyId",
    "UIA_NativeWindowHandlePropertyId",
    "UIA_IsInvokePatternAvailablePropertyId",
    "UIA_IsValuePatternAvailablePropertyId",
    "UIA_ValueValuePropertyId",
    "UIA_ValueIsReadOnlyPropertyId",
    "UIA_IsSelectionItemPatternAvailablePropertyId",
    "UIA_SelectionItemIsSelectedPropertyId",
    "UIA_IsTogglePatternAvailablePropertyId",
    "UIA_ToggleToggleStatePropertyId",
    "UIA_IsExpandCollapsePatternAvailablePropertyId",
    "UIA_ExpandCollapseExpandCollapseStatePropertyId",
    "UIA_IsRangeValuePatternAvailablePropertyId",
    "UIA_RangeValueValuePropertyId",
    "UIA_RangeValueMinimumPropertyId",
    "UIA_RangeValueMaximumPropertyId",
    "UIA_IsScrollPatternAvailablePropertyId",
    "UIA_ScrollVerticallyScrollablePropertyId",
    "UIA_ScrollHorizontallyScrollablePropertyId",
    "UIA_ScrollVerticalScrollPercentPropertyId",
    "UIA_ScrollVerticalViewSizePropertyId",
    "UIA_ScrollHorizontalScrollPercentPropertyId",
    "UIA_ScrollHorizontalViewSizePropertyId",
    "UIA_IsWindowPatternAvailablePropertyId",
    "UIA_WindowIsModalPropertyId",
)


def _uia_live_defs() -> Any:
    """The installed pywinauto UIA definitions module across the layouts used by 0.6.x releases."""
    try:
        from pywinauto.windows import uia_defs as modern_uia_defs

        return modern_uia_defs
    except Exception:
        from pywinauto import uia_defines as legacy_uia_defs

        return legacy_uia_defs


def _cached_property(element: Any, property_id: Any, default: Any = None) -> Any:
    try:
        value = element.GetCachedPropertyValue(property_id)
    except Exception:
        return default
    return default if value is None else value


def _rectangle_values(raw: Any) -> list[float]:
    try:
        values = list(raw)
    except Exception:
        values = []
    if len(values) < 4:
        values = [
            float(getattr(raw, name, 0.0))
            for name in ("left", "top", "right", "bottom")
        ] if raw is not None else []
        if len(values) == 4 and any(values):
            left, top, right, bottom = values
            values = [left, top, right - left, bottom - top]
    if len(values) < 4:
        return [0.0, 0.0, 0.0, 0.0]
    try:
        return [float(values[index]) for index in range(4)]
    except (TypeError, ValueError):
        return [0.0, 0.0, 0.0, 0.0]


def _cached_uia_patterns(element: Any, dll: Any) -> dict[str, dict[str, Any]]:
    """Read pattern availability and state cached in bulk; unsupported defaults are not evidence."""

    def prop(name: str, default: Any = None) -> Any:
        property_id = getattr(dll, name, None)
        if property_id is None:
            return default
        return _cached_property(element, property_id, default)

    patterns: dict[str, dict[str, Any]] = {}
    if bool(prop("UIA_IsInvokePatternAvailablePropertyId", False)):
        patterns["Invoke"] = {"present": True}
    if bool(prop("UIA_IsValuePatternAvailablePropertyId", False)):
        raw = prop("UIA_ValueValuePropertyId", "")
        patterns["Value"] = {
            "value": "" if raw is None else str(raw),
            "readonly": bool(prop("UIA_ValueIsReadOnlyPropertyId", False)),
        }
    if bool(prop("UIA_IsSelectionItemPatternAvailablePropertyId", False)):
        patterns["SelectionItem"] = {"selected": bool(prop("UIA_SelectionItemIsSelectedPropertyId", False))}
    if bool(prop("UIA_IsTogglePatternAvailablePropertyId", False)):
        patterns["Toggle"] = {"state": prop("UIA_ToggleToggleStatePropertyId")}
    if bool(prop("UIA_IsExpandCollapsePatternAvailablePropertyId", False)):
        patterns["ExpandCollapse"] = {"state": prop("UIA_ExpandCollapseExpandCollapseStatePropertyId")}
    if bool(prop("UIA_IsRangeValuePatternAvailablePropertyId", False)):
        patterns["RangeValue"] = {
            "value": prop("UIA_RangeValueValuePropertyId"),
            "minimum": prop("UIA_RangeValueMinimumPropertyId"),
            "maximum": prop("UIA_RangeValueMaximumPropertyId"),
        }
    if bool(prop("UIA_IsScrollPatternAvailablePropertyId", False)):
        patterns["Scroll"] = {
            "vertical": bool(prop("UIA_ScrollVerticallyScrollablePropertyId", False)),
            "horizontal": bool(prop("UIA_ScrollHorizontallyScrollablePropertyId", False)),
            "vertical_percent": prop("UIA_ScrollVerticalScrollPercentPropertyId"),
            "vertical_viewsize": prop("UIA_ScrollVerticalViewSizePropertyId"),
            "horizontal_percent": prop("UIA_ScrollHorizontalScrollPercentPropertyId"),
            "horizontal_viewsize": prop("UIA_ScrollHorizontalViewSizePropertyId"),
        }
    if bool(prop("UIA_IsWindowPatternAvailablePropertyId", False)):
        patterns["Window"] = {"modal": bool(prop("UIA_WindowIsModalPropertyId", False))}
    return patterns


def shallow_cached_uia_element(element: Any, uia_defs: Any) -> dict[str, Any]:
    """Serialize one bulk-cached IUIAutomationElement without any per-property cross-process calls."""
    iuia = uia_defs.IUIA()
    dll = iuia.UIA_dll

    def prop(name: str, default: Any = None) -> Any:
        property_id = getattr(dll, name, None)
        if property_id is None:
            return default
        return _cached_property(element, property_id, default)

    raw_type = prop("UIA_ControlTypePropertyId", 0)
    try:
        control_type = str(iuia.known_control_type_ids[int(raw_type)])
    except Exception:
        control_type = str(raw_type or "")
    patterns = _cached_uia_patterns(element, dll)
    runtime_id = prop("UIA_RuntimeIdPropertyId", "")
    is_dialog = bool(prop("UIA_IsDialogPropertyId", False)) or bool((patterns.get("Window") or {}).get("modal"))
    return {
        "control_type": control_type,
        "name": str(prop("UIA_NamePropertyId", "") or ""),
        "automation_id": str(prop("UIA_AutomationIdPropertyId", "") or ""),
        "runtime_id": str(runtime_id or ""),
        "native_window_handle": int(prop("UIA_NativeWindowHandlePropertyId", 0) or 0),
        "rect": _rectangle_values(prop("UIA_BoundingRectanglePropertyId", ())),
        "enabled": bool(prop("UIA_IsEnabledPropertyId", True)),
        "offscreen": bool(prop("UIA_IsOffscreenPropertyId", False)),
        "focused": bool(prop("UIA_HasKeyboardFocusPropertyId", False)),
        "is_dialog": is_dialog,
        "patterns": patterns,
        "children": [],
    }


def make_uia_cache_request(uia_defs: Any) -> Any:
    """One subtree cache request carrying every property extraction needs in a single UIA batch."""
    iuia = uia_defs.IUIA()
    dll = iuia.UIA_dll
    request = iuia.iuia.CreateCacheRequest()
    request.TreeScope = dll.TreeScope_Subtree
    try:
        request.AutomationElementMode = dll.AutomationElementMode_Full
    except Exception:
        pass
    for name in UIA_CACHE_PROPERTY_NAMES:
        property_id = getattr(dll, name, None)
        if property_id is None:
            continue
        request.AddProperty(property_id)
    return request


def serialize_cached_uia_tree(root: Any, uia_defs: Any, max_depth: int = 24) -> tuple[dict[str, Any], dict[str, Any]]:
    """Convert one cache-materialized UIA subtree and retain live element objects by extraction path."""
    elements_by_path: dict[str, Any] = {}
    partial = False

    def visit(element: Any, depth: int, path: str) -> dict[str, Any]:
        nonlocal partial
        node = shallow_cached_uia_element(element, uia_defs)
        elements_by_path[path] = element
        if depth < max_depth:
            children = []
            try:
                cached = element.GetCachedChildren()
                count = int(cached.Length) if cached is not None else 0
            except Exception:
                partial = True
                cached = None
                count = 0
            for index in range(count):
                try:
                    child = cached.GetElement(index)
                except Exception:
                    partial = True
                    continue
                try:
                    # Node IDs follow the serialized children, excluding failed siblings.
                    children.append(visit(child, depth + 1, f"{path}.{len(children)}"))
                except Exception:
                    partial = True
            node["children"] = children
        else:
            partial = True
        return node

    result = visit(root, 0, "0")
    if partial:
        result["_grounder_partial_tree"] = True
    return result, elements_by_path


def make_uia_element_cache_request(uia_defs: Any) -> Any:
    """Element-scope cache request: one node's properties in a single UIA batch, no child materialization.

    Lazy extraction walks children through the tree walker instead of cache scopes precisely so a
    pathologically wide node (MMC legacy list views expose one full element subtree per row) never
    forces the server-side provider to serialize thousands of children in one batch.
    """
    iuia = uia_defs.IUIA()
    dll = iuia.UIA_dll
    request = iuia.iuia.CreateCacheRequest()
    request.TreeScope = dll.TreeScope_Element
    try:
        request.AutomationElementMode = dll.AutomationElementMode_Full
    except Exception:
        pass
    for name in UIA_CACHE_PROPERTY_NAMES:
        property_id = getattr(dll, name, None)
        if property_id is None:
            continue
        request.AddProperty(property_id)
    return request


def serialize_uia_element_lazy(
    element: Any,
    handle: int | None = None,
    max_depth: int = 24,
    *,
    fat_list_hwnds: frozenset[int] | None = None,
    fat_list_child_cap: int = 40,
    node_budget: int = 6000,
    deadline_seconds: float = 10.0,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Serialize a live UIA subtree one node at a time with hard fanout, budget, and deadline guards.

    The subtree cache request (`serialize_uia_element_cached`) is one fast round trip for ordinary
    windows, but a legacy fat-list window (MMC consoles materialize every list row as a full element
    subtree — tens of thousands of nodes) blocks inside the provider for minutes. This walker pays a
    small per-node cost instead and stays bounded no matter what the provider exposes:

    - children of a fat-list node (a direct-readable SysListView32 window handle) are capped at
      `fat_list_child_cap`; the complete row data arrives separately through the win32 row channel;
    - expansion stops when the node budget or the deadline is exhausted, and the truncation is
      reported honestly in the returned metadata rather than hanging the snapshot.

    Returns `(serialized_root, elements_by_path, meta)` where meta carries `nodes`, `truncated`,
    `deadline_exceeded`, and `capped_lists` counts.
    """
    import time as _time

    uia_defs = _uia_live_defs()
    iuia = uia_defs.IUIA()
    request = make_uia_element_cache_request(uia_defs)
    try:
        walker = iuia.iuia.ControlViewWalker
    except Exception:
        walker = None
    fat = frozenset(int(h) for h in (fat_list_hwnds or frozenset()) if h)
    deadline = _time.monotonic() + max(0.5, float(deadline_seconds))
    elements_by_path: dict[str, Any] = {}
    meta = {"nodes": 0, "truncated": 0, "capped_lists": 0, "deadline_exceeded": False}
    state = {"budget": int(node_budget)}

    def cache_one(el: Any) -> Any:
        try:
            return el.BuildUpdatedCache(request)
        except Exception:
            meta["truncated"] += 1
            return el

    def visit(el: Any, depth: int, path: str) -> dict[str, Any]:
        cached = cache_one(el)
        node = shallow_cached_uia_element(cached, uia_defs)
        elements_by_path[path] = cached
        meta["nodes"] += 1
        state["budget"] -= 1
        children: list[dict[str, Any]] = []
        exhausted = state["budget"] <= 0 or _time.monotonic() >= deadline
        if _time.monotonic() >= deadline:
            meta["deadline_exceeded"] = True
        if depth < max_depth and not exhausted and walker is not None:
            hwnd = int(node.get("native_window_handle") or 0)
            cap = fat_list_child_cap if hwnd and hwnd in fat else None
            index = 0
            truncated_here = 0
            try:
                child = walker.GetFirstChildElement(cached)
            except Exception:
                meta["truncated"] += 1
                child = None
            while child is not None:
                if cap is not None and index >= cap:
                    # Do not walk the remaining sibling chain to count it: a fat legacy list has
                    # thousands of siblings and every walker step is a cross-process round trip.
                    truncated_here += 1
                    break
                if state["budget"] <= 0 or _time.monotonic() >= deadline:
                    truncated_here += 1
                    break
                try:
                    # Node IDs follow the serialized children, excluding failed siblings.
                    children.append(visit(child, depth + 1, f"{path}.{len(children)}"))
                except Exception:
                    meta["truncated"] += 1
                index += 1
                try:
                    child = walker.GetNextSiblingElement(child)
                except Exception:
                    meta["truncated"] += 1
                    child = None
            if truncated_here:
                meta["truncated"] += truncated_here
                if cap is not None:
                    meta["capped_lists"] += 1
        else:
            meta["truncated"] += 1
        node["children"] = children
        return node

    try:
        root_element = element if handle is None else None
        if root_element is None:
            root_element = iuia.iuia.ElementFromHandle(int(handle))
        root = visit(root_element, 0, "0")
    except Exception:
        if handle is None:
            raise
        root = {"control_type": "", "name": "", "automation_id": "", "runtime_id": "", "native_window_handle": int(handle or 0), "rect": [0, 0, 0, 0], "enabled": True, "offscreen": False, "focused": False, "is_dialog": False, "patterns": {}, "children": []}
        meta["truncated"] += 1
    if _time.monotonic() >= deadline:
        meta["deadline_exceeded"] = True
    return root, elements_by_path, meta


def serialize_uia_element_cached(element: Any, handle: int | None = None, max_depth: int = 24) -> tuple[dict[str, Any], dict[str, Any]]:
    """Bulk-fetch and serialize a live UIA subtree.

    Returns `(serialized_root, elements_by_path)`. The full-reference cached elements remain suitable for
    constructing live pywinauto wrappers for a subsequent action, while all extracted properties come from
    the same consistent UIA cache snapshot.
    """
    uia_defs = _uia_live_defs()
    request = make_uia_cache_request(uia_defs)
    try:
        root = element.BuildUpdatedCache(request)
    except Exception:
        if handle is None:
            raise
        root = uia_defs.IUIA().iuia.ElementFromHandleBuildCache(int(handle), request)
    return serialize_cached_uia_tree(root, uia_defs, max_depth=max_depth)


def enum_open_popup_menu_hwnds() -> list[int]:
    """Window handles of currently open context/dropdown popup menus, most-recent first.

    Win32 context menus are not children of the window they serve: they are separate top-level
    windows of class #32768 owned by the menu thread, so a walk of the application window never
    contains the items the agent needs to click next. Qt popup menus use per-version class names
    but always carry QWindowMenu/QWindowPopup in them. At most one such menu is open at a time in
    practice, so visibility alone is a safe filter. Windows-only; empty list elsewhere.
    """
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
    except Exception:
        return []
    hwnds: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def callback(hwnd: int, lparam: int) -> bool:
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, buf, 128)
            class_name = buf.value or ""
            if class_name == "#32768" or "QWindowMenu" in class_name or "QWindowPopup" in class_name:
                hwnds.append(int(hwnd))
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows(callback, 0)
    except Exception:
        pass
    return hwnds[:2]


def graft_open_popup_menus(root: dict[str, Any], elements_by_path: dict[str, Any], *, max_depth: int = 8) -> int:
    """Graft open popup menu trees as trailing children of the serialized root.

    Returns the number of popup trees grafted. Paths inside each popup subtree are rebased onto the
    child index the popup occupies under the root, keeping elements_by_path consistent with the
    positional re-walk live_uia_elements_by_node_id performs. A right-clicked agent can then click
    menu items through ordinary refs instead of fragile coordinates.
    """
    hwnds = enum_open_popup_menu_hwnds()
    if not hwnds or not isinstance(root, dict):
        return 0
    children = root.setdefault("children", [])
    if not isinstance(children, list):
        return 0
    grafted = 0
    for hwnd in hwnds:
        try:
            uia_defs = _uia_live_defs()
            iuia = uia_defs.IUIA()
            element = iuia.iuia.ElementFromHandle(int(hwnd))
            sub_root, sub_by_path = serialize_uia_element_cached(element, max_depth=max_depth)
        except Exception:
            root["_grounder_partial_tree"] = True
            continue
        if sub_root.get("_grounder_partial_tree"):
            root["_grounder_partial_tree"] = True
        if not _children(sub_root):
            # An empty popup tree carries no items; grafting the bare shell only confuses row collection.
            continue
        base = len(children)
        rebased: dict[str, Any] = {}
        prefix = f"0.{base}"
        for sub_path, el in sub_by_path.items():
            rebased[prefix + sub_path[1:]] = el
        elements_by_path.update(rebased)
        children.append(sub_root)
        grafted += 1
    return grafted


def live_uia_elements_by_node_id(root: dict[str, Any], elements_by_path: dict[str, Any]) -> dict[str, tuple[Any, dict[str, Any]]]:
    """Index live UIA elements by the same deduplicated node ids extraction assigns."""
    used_ids: set[str] = set()
    out: dict[str, tuple[Any, dict[str, Any]]] = {}

    def visit(node: dict[str, Any], path: str, ancestors: tuple[dict[str, Any], ...] = ()) -> None:
        if is_included_uia_node(node):
            node_id = uia_element_node_id(node, path, used_ids, ancestors)
            element = elements_by_path.get(path)
            if element is not None:
                out[node_id] = (element, node)
        for index, child in enumerate(_children(node)):
            visit(child, f"{path}.{index}", (*ancestors, node))

    visit(root, "0")
    return out


def shallow_current_uia_element(element: Any) -> dict[str, Any]:
    """Fresh type/name/geometry for one already resolved full-reference UIA element."""
    uia_defs = _uia_live_defs()
    iuia = uia_defs.IUIA()
    dll = iuia.UIA_dll

    def prop(name: str, default: Any = None) -> Any:
        property_id = getattr(dll, name, None)
        if property_id is None:
            return default
        try:
            value = element.GetCurrentPropertyValue(property_id)
        except Exception:
            return default
        return default if value is None else value

    control_type_id = getattr(dll, "UIA_ControlTypePropertyId", None)
    # Control type is load-bearing for stale-reference validation: unlike optional metadata, a dead or
    # non-full-reference element must surface its COM error instead of being silently coerced to zero.
    raw_type = element.GetCurrentPropertyValue(control_type_id) if control_type_id is not None else 0
    try:
        control_type = str(iuia.known_control_type_ids[int(raw_type)])
    except Exception:
        control_type = str(raw_type or "")
    return {
        "control_type": control_type,
        "name": str(prop("UIA_NamePropertyId", "") or ""),
        "automation_id": str(prop("UIA_AutomationIdPropertyId", "") or ""),
        "runtime_id": str(prop("UIA_RuntimeIdPropertyId", "") or ""),
        "native_window_handle": int(prop("UIA_NativeWindowHandlePropertyId", 0) or 0),
        "rect": _rectangle_values(prop("UIA_BoundingRectanglePropertyId", ())),
        "enabled": bool(prop("UIA_IsEnabledPropertyId", True)),
        "offscreen": bool(prop("UIA_IsOffscreenPropertyId", False)),
        "focused": bool(prop("UIA_HasKeyboardFocusPropertyId", False)),
        "is_dialog": bool(prop("UIA_IsDialogPropertyId", False)),
        "patterns": {},
        "children": [],
    }


def shallow_uia_element(info: Any) -> dict[str, Any]:
    """Serialize one pywinauto ElementInfo without children; shared by extraction and node resolution."""
    def get(name: str, default: Any = None) -> Any:
        try:
            return getattr(info, name)
        except Exception:
            return default

    rect = get("rectangle")
    bounds = [0, 0, 0, 0]
    if rect is not None:
        try:
            bounds = [int(rect.left), int(rect.top), int(rect.width()), int(rect.height())]
        except Exception:
            pass
    element = getattr(info, "element", None)

    def element_property(*names: str) -> Any:
        for name in names:
            try:
                return getattr(element, name)
            except Exception:
                continue
        return None

    patterns = _live_uia_patterns(info)
    raw_dialog = element_property("CurrentIsDialog", "IsDialog")
    if raw_dialog is None:
        raw_dialog = get("is_dialog", None)
    is_dialog = bool(raw_dialog) or bool((patterns.get("Window") or {}).get("modal"))
    return {
        "control_type": str(get("control_type", "") or ""),
        "name": str(get("name", "") or ""),
        "automation_id": str(get("automation_id", "") or ""),
        "runtime_id": str(get("runtime_id", "") or ""),
        "native_window_handle": int(get("handle", 0) or element_property("CurrentNativeWindowHandle", "NativeWindowHandle") or 0),
        "rect": bounds,
        "enabled": bool(get("enabled", True)),
        "offscreen": not bool(get("visible", True)),
        "focused": bool(element_property("CurrentHasKeyboardFocus", "HasKeyboardFocus") or False),
        "is_dialog": is_dialog,
        "patterns": patterns,
        "children": [],
    }


def serialize_uia_element(info: Any, depth: int = 0, max_depth: int = 24) -> dict[str, Any]:
    """Best-effort pywinauto ElementInfo serializer, kept dependency-free for non-Windows tests."""
    node = shallow_uia_element(info)
    if depth < max_depth:
        try:
            for child in info.children():
                try:
                    serialized = serialize_uia_element(child, depth + 1, max_depth)
                    node["children"].append(serialized)
                    if serialized.get("_grounder_partial_tree"):
                        node["_grounder_partial_tree"] = True
                except Exception:
                    node["_grounder_partial_tree"] = True
        except Exception:
            node["_grounder_partial_tree"] = True
    else:
        node["_grounder_partial_tree"] = True
    return node


def dump_focused_window() -> Page:
    """Serialize the focused window through pywinauto on Windows and convert it to records.Page."""
    if sys.platform != "win32":
        raise RuntimeError("live UI Automation extraction requires Windows")
    try:
        from pywinauto import Desktop
    except ImportError as exc:
        raise RuntimeError("install the Windows-only extra: pip install tiny-grounder[windows]") from exc
    desktop = Desktop(backend="uia")
    window = None
    for candidate in desktop.windows():
        try:
            if candidate.is_active():
                window = candidate
                break
        except Exception:
            continue
    if window is None:
        raise RuntimeError("no active UIA window")
    raw = {"window": serialize_uia_element(window.element_info), "title": window.window_text()}
    page = page_from_tree(raw, page_id="uia-active", site=window.window_text() or "windows")
    if raw["window"].get("_grounder_partial_tree"):
        page._grounder_partial_tree = True
    return page
