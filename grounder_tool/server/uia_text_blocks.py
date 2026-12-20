"""Move Windows UIA control lists and OCR lines into a second plain-text result block."""

from __future__ import annotations

import copy
import json
import math
import re
from typing import Any


POINTER = "text_block"
_CONTROL_LINE = re.compile(r'^(\S+) (\S+) ("(?:\\.|[^"\\])*")(?: (\{.*\}))?$')


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _label(item: dict[str, Any]) -> str:
    for key in ("label", "text", "name", "value", "key"):
        value = item.get(key)
        if value is not None and not isinstance(value, (dict, list)):
            return str(value)
    return ""


def _control_parts(item: Any, *, role_default: str = "unknown") -> tuple[str, str, str, dict[str, Any]]:
    if not isinstance(item, dict):
        item = {"label": str(item)}
    ref = str(item.get("ref") or item.get("target_ref") or "-")
    role = str(item.get("role") or item.get("kind") or item.get("type") or role_default)
    label = _label(item)
    attrs = {
        key: value for key, value in item.items()
        if key not in {"ref", "target_ref", "role", "label", "text", "name", "cells", "actions"}
    }
    return ref, role, label, attrs


def _control_line(item: Any, *, role_default: str = "unknown") -> str:
    ref, role, label, attrs = _control_parts(item, role_default=role_default)
    base = f"{ref} {role} {_json(label)}"
    parts = [base + (f" {_json(attrs)}" if attrs else "")]
    if isinstance(item, dict):
        cells = item.get("cells")
        if isinstance(cells, dict):
            parts.extend(f"{_json(str(column))} " + _control_line(cell, role_default="cell") for column, cell in cells.items())
        actions = item.get("actions")
        if isinstance(actions, list):
            parts.extend("action " + _control_line(action) for action in actions)
    return " | ".join(parts)


def parse_control_line(line: str) -> dict[str, Any]:
    """Parse one canonical control line; used by tests and offline replay audits."""
    match = _CONTROL_LINE.fullmatch(line)
    if not match:
        raise ValueError(f"not a UIA control line: {line!r}")
    ref, role, label, attrs = match.groups()
    value = json.loads(attrs) if attrs else {}
    if not isinstance(value, dict):
        raise ValueError("control attributes must be a JSON object")
    return {"ref": None if ref == "-" else ref, "role": role, "label": json.loads(label), **value}


def _number(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError("OCR centers must contain finite numbers")
    return str(value) if isinstance(value, int) else format(value, ".12g")


def _ocr_line(item: Any) -> str:
    if not isinstance(item, dict):
        item = {"text": str(item)}
    center = item.get("center")
    if not isinstance(center, list) or len(center) != 2:
        raise ValueError("OCR line has no click_at center")
    return f"{_json(str(item.get('text') or ''))} @{_number(center[0])},{_number(center[1])}"


def _row_line(row: Any, columns: list[str], *, sample: bool = False) -> str:
    if not isinstance(row, dict):
        row = {"label": str(row)}
    base = {key: value for key, value in row.items() if key not in {"cells", "actions"}}
    if sample:
        base["sample"] = True
    if not any(key in base for key in ("ref", "target_ref", "role", "kind", "type", "label", "text", "name", "value", "key")):
        base["role"] = "row"
        base["label"] = ""
    parts = [_control_line(base, role_default="row")]
    cells = row.get("cells") if isinstance(row.get("cells"), dict) else {}
    for column in columns:
        cell = cells.get(column)
        if cell is None:
            parts.append(f"{_json(column)} - cell {_json('')}")
        else:
            parts.append(f"{_json(column)} " + _control_line(cell, role_default="cell"))
    actions = row.get("actions") if isinstance(row.get("actions"), list) else []
    parts.extend("action " + _control_line(action) for action in actions)
    return " | ".join(parts)


class _BlockBuilder:
    def __init__(self) -> None:
        self.sections: list[tuple[str, list[str]]] = []

    def controls(self, data: dict[str, Any], key: str, section: str | None = None) -> None:
        items = data.get(key)
        if not isinstance(items, list):
            return
        if items:
            unnamed: dict[str, list[Any]] = {}
            for item in items:
                if not isinstance(item, dict):
                    continue
                role = str(item.get("role") or "unknown")
                label = _label(item)
                # UIA elements expose no automation/help metadata in the public control schema. If
                # such metadata is added later, the allowlist below keeps these controls intact.
                if not label and role != "unknown" and set(item) <= {"ref", "target_ref", "role", "label", "text", "name"}:
                    unnamed.setdefault(role, []).append(item)
            collapsed: dict[str, list[Any]] = {}
            for role, controls in unnamed.items():
                if len(controls) < 2:
                    continue
                count = len(controls)
                noun = {"button": "buttons", "checkbox": "checkboxes", "textbox": "textboxes"}.get(role, f"{role}s")
                summary = {"role": "summary", "label": f"unnamed {noun}: {count}"}
                old_size = sum(len(_control_line(item)) for item in controls) + len(controls) - 1
                if old_size > len(_control_line(summary)):
                    collapsed[role] = controls
            if collapsed:
                kept = [
                    item for item in items
                    if not (isinstance(item, dict) and str(item.get("role") or "unknown") in collapsed and not _label(item)
                            and set(item) <= {"ref", "target_ref", "role", "label", "text", "name"})
                ]
                for role in sorted(collapsed):
                    count = len(collapsed[role])
                    noun = {"button": "buttons", "checkbox": "checkboxes", "textbox": "textboxes"}.get(role, f"{role}s")
                    kept.append({"role": "summary", "label": f"unnamed {noun}: {count}"})
                items = kept
            data[key] = POINTER
            self.sections.append((section or key, [_control_line(item) for item in items]))

    def collection(self, collection: dict[str, Any], path: str) -> None:
        sample = collection.get("sample_row")
        rows = collection.get("rows")
        sample_present = isinstance(sample, dict)
        rows_list = rows if isinstance(rows, list) else ([rows] if isinstance(rows, dict) else [])
        if not sample_present and not rows_list:
            return
        raw_columns = collection.get("headers", collection.get("columns", collection.get("fields", [])))
        if isinstance(raw_columns, dict):
            columns = list(raw_columns)
        elif isinstance(raw_columns, list):
            columns = [str(column) for column in raw_columns]
        else:
            columns = []
        if not columns:
            for row in ([sample] if sample_present else []) + rows_list:
                cells = row.get("cells") if isinstance(row, dict) else None
                if isinstance(cells, dict):
                    columns.extend(str(column) for column in cells)
            columns = list(dict.fromkeys(columns))
        lines = ["columns " + _json(columns)]
        if sample_present:
            lines.append(_row_line(sample, columns, sample=True))
            collection["sample_row"] = POINTER
        if rows_list:
            lines.extend(_row_line(row, columns) for row in rows_list)
            collection["rows"] = POINTER
        for key in ("headers", "columns", "fields"):
            if key in collection and (isinstance(collection[key], (list, dict))):
                collection[key] = POINTER
        self.sections.append((path, lines))

    def render(self) -> str:
        return "\n\n".join(f"{name}:\n" + "\n".join(lines) for name, lines in self.sections)


def compact_uia_text_blocks(envelope: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """Return an envelope with list pointers and a plain-text block, for UIA receipts only."""
    if not str(envelope.get("surface") or "").startswith("uia-"):
        return envelope, None
    if envelope.get("kind") not in {"snapshot", "find", "act", "ocr"}:
        return envelope, None
    data = envelope.get("data")
    if not isinstance(data, dict):
        return envelope, None
    out = copy.deepcopy(envelope)
    data = out["data"]
    blocks = _BlockBuilder()
    if out.get("kind") == "ocr":
        lines = data.get("lines")
        if isinstance(lines, list) and lines:
            blocks.sections.append(("lines", [_ocr_line(line) for line in lines]))
            data["lines"] = POINTER
    else:
        for key in ("navigation", "other_controls", "state_changes", "matches"):
            blocks.controls(data, key)
        find = data.get("find")
        if isinstance(find, dict):
            blocks.controls(find, "matches", "find.matches")
        post_state = data.get("post_state")
        if isinstance(post_state, dict):
            blocks.controls(post_state, "controls", "post_state.controls")
            post_collections = post_state.get("collections")
            for index, collection in enumerate(post_collections if isinstance(post_collections, list) else []):
                if isinstance(collection, dict):
                    blocks.collection(collection, f"post_state.collections[{index}]")
        collections = data.get("collections")
        collection = data.get("collection")
        collection_alias = isinstance(collections, list) and bool(collections) and collection == collections[0]
        for index, collection in enumerate(collections if isinstance(collections, list) else []):
            if isinstance(collection, dict):
                blocks.collection(collection, f"collections[{index}]")
        if isinstance(collection, dict):
            if collection_alias:
                data["collection"] = POINTER
            else:
                blocks.collection(collection, "collection")
        handles = data.get("handles")
        if isinstance(handles, dict):
            for key in ("controls", "navigation"):
                blocks.controls(handles, key, f"handles.{key}")
        for field in ("window_open", "windows_opened"):
            windows = data.get(field)
            for index, window in enumerate(windows if isinstance(windows, list) else []):
                if isinstance(window, dict):
                    blocks.controls(window, "buttons", f"{field}[{index}].buttons")
    block = blocks.render()
    return (out, block or None)
