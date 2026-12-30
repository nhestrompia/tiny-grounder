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


def _short_receipt_value(value: Any, limit: int = 120) -> str:
    rendered = _json(value)
    return rendered if len(rendered) <= limit else rendered[:limit - 1] + "…"


def _remove_list_item(data: dict[str, Any], key: str, index: int) -> None:
    items = data.get(key)
    if not isinstance(items, list):
        return
    items.pop(index)
    if not items:
        data.pop(key, None)


def _remove_duplicate_state_for_label(
    data: dict[str, Any], label: str, *, role: str | None = None, field: str | None = None, value: Any = None,
) -> None:
    def same_control(item: Any) -> bool:
        if not isinstance(item, dict) or str(item.get("label") or "") != label:
            return False
        if role and str(item.get("role") or "").casefold() != role.casefold():
            return False
        if field:
            changes = item.get("changes") if isinstance(item.get("changes"), dict) else {}
            after = changes.get(field)
            if isinstance(after, dict):
                after = after.get("after")
            if after != value:
                return False
        return True

    changes = data.get("state_changes")
    if isinstance(changes, list):
        changes[:] = [item for item in changes if not same_control(item)]
        if not changes:
            data.pop("state_changes", None)
    confirmed = data.get("confirmed")
    if isinstance(confirmed, list):
        needle = label.casefold()
        confirmed[:] = [
            item for item in confirmed
            if needle not in str(item).casefold()
            or (role and f"({role.casefold()})" not in str(item).casefold())
            or (field and f"{field}={str(value).lower()}" not in str(item).casefold())
        ]
        if not confirmed:
            data.pop("confirmed", None)
    post_state = data.get("post_state")
    controls = post_state.get("controls") if isinstance(post_state, dict) else None
    if isinstance(controls, list):
        controls[:] = [
            item for item in controls
            if not isinstance(item, dict)
            or str(item.get("label") or "") != label
            or (role and str(item.get("role") or "").casefold() != role.casefold())
            or (field and item.get(field) != value)
        ]
        if not controls:
            post_state.pop("controls", None)


def _act_result_line(data: dict[str, Any]) -> str:
    """Move one high-signal outcome to the front of the UIA act text block."""
    line = "result: done"
    failure = None
    explicit_unverified = data.get("verified") is False or bool(data.get("unverified"))
    transfer_verified = "transferred" in data and not explicit_unverified
    for step in data.get("steps", []) if isinstance(data.get("steps"), list) else []:
        if not isinstance(step, dict):
            continue
        error = step.get("error")
        if isinstance(error, dict):
            failure = str(error.get("code") or error.get("detail") or "step failed")
            break
        if step.get("status") in {"failed", "not_applied"}:
            failure = str(step.get("verification") or step.get("status") or "verification failed")
            break
        if step.get("verified") is False or step.get("unverified"):
            explicit_unverified = True
        if "transferred" in step and not step.get("unverified"):
            transfer_verified = True
    top_error = data.get("error")
    if isinstance(top_error, dict):
        failure = str(top_error.get("code") or top_error.get("detail") or "action failed")

    status = str(data.get("status") or "")
    mismatch = data.get("file_type_mismatch") is True or any(
        isinstance(step, dict) and step.get("file_type_mismatch") is True
        for step in (data.get("steps") if isinstance(data.get("steps"), list) else [])
    )
    if mismatch:
        target = next((step for step in reversed(data.get("steps", [])) if isinstance(step, dict) and step.get("file_type_mismatch") is True), data)
        selected = str(target.get("file_type") or "")
        extension = str(target.get("requested_extension") or "")
        line = f"result: not applied — file type '{selected}' does not match {extension}"
    elif status in {"not_applied", "failed"} or failure:
        detail = data.get("verification") or failure
        if detail and len(str(detail)) <= 96:
            line = f"result: not applied — {_short_receipt_value(str(detail), 96)}"
            data.pop("verification", None)
        else:
            line = "result: not applied"
        readback = data.get("readback")
        if isinstance(readback, dict) and readback and len(_json(readback)) <= 100:
            line += f"; readback {_short_receipt_value(readback, 100)}"
            data.pop("readback", None)
    elif explicit_unverified:
        line = "result: unverified"
    elif transfer_verified:
        line = "result: verified — transfer"
    else:
        # A focused control or a changed property is observable after input
        # even when the intended action (e.g. opening an editor) did not occur.
        evidence = "verified" if data.get("verified") is True else "observed"
        readback = data.get("readback") if isinstance(data.get("readback"), dict) else {}
        cell = readback.get("cell") if isinstance(readback.get("cell"), dict) else None
        if cell is None:
            focus = data.get("focus_readback")
            cell = focus.get("cell") if isinstance(focus, dict) and isinstance(focus.get("cell"), dict) else None
        committed = data.get("committed")
        if isinstance(committed, list) and committed:
            fact = str(committed[0])
            if fact.endswith(" (committed)"):
                fact = fact[:-12]
            if cell:
                line = f"result: committed — cell {cell.get('ref', '')} = {_json(cell.get('content', ''))}"
                _remove_list_item(data, "committed", 0)
            elif len(fact) <= 112:
                line = f"result: committed — {fact}"
                _remove_list_item(data, "committed", 0)
                match = re.match(r'^([a-z]+)\s+"([^"]+)"\s*=\s*(.*?)$', fact)
                if match:
                    role, label, committed_value = match.groups()
                    field = "checked" if role == "checkbox" else "selected" if role in {"radio", "option", "listitem"} else "value"
                    if committed_value.casefold() in {"on", "off"}:
                        value = committed_value.casefold() == "on"
                    else:
                        value = committed_value
                    _remove_duplicate_state_for_label(data, label, role=role, field=field, value=value)
            else:
                line = "result: committed"
        elif cell and (
            data.get("verified") is True
            or any(
                any(marker in str(item).casefold() for marker in ("state confirmed", "value=", "checked=", "selected="))
                for item in (data.get("confirmed") if isinstance(data.get("confirmed"), list) else [])
            )
            or bool(data.get("state_changes"))
        ):
            line = f"result: {evidence} — cell {cell.get('ref', '')} = {_json(cell.get('content', ''))}"
        elif line == "result: done":
            confirmed = data.get("confirmed")
            confirmed_items = confirmed if isinstance(confirmed, list) else []
            confirmed_index = next((
                index for index, item in enumerate(confirmed_items)
                if any(marker in str(item).casefold() for marker in ("state confirmed", "value=", "checked=", "selected="))
            ), None)
            if confirmed_index is not None:
                fact = str(confirmed_items[confirmed_index])
                for prefix in ("state confirmed: ", "confirmed: "):
                    fact = fact.replace(prefix, "", 1)
                if len(fact) <= 112:
                    line = f"result: {evidence} — {fact}"
                    action = data.get("action")
                    if (isinstance(action, dict) and action.get("op") == "click"
                            and readback.get("selected") is False and "selected=false" in fact):
                        line += "; use select to select the row"
                    label_match = re.match(r"^(.*?) \((?:checkbox|combobox|button|listitem|option|radio|textbox|treeitem)\)", fact)
                    if label_match:
                        state_match = re.search(r"\b(checked|selected|expanded|value)=([^\s]+)", fact)
                        if state_match:
                            field, raw_value = state_match.groups()
                            value = raw_value.strip("'\"")
                            if value.casefold() in {"true", "false"}:
                                value = value.casefold() == "true"
                            _remove_duplicate_state_for_label(
                                data, label_match.group(1).strip('"'),
                                role=re.search(r"\(([^)]+)\)", fact).group(1),
                                field=field, value=value,
                            )
                    _remove_list_item(data, "confirmed", confirmed_index)
                else:
                    line = f"result: {evidence}"
            else:
                changes = data.get("state_changes")
                change_index = next((
                    index for index, item in enumerate(changes)
                    if isinstance(item, dict) and isinstance(item.get("changes"), dict) and item["changes"]
                ), None) if isinstance(changes, list) else None
                if change_index is not None:
                    change = changes[change_index]
                    fields = change["changes"]
                    field, state = next(iter(fields.items()))
                    if isinstance(state, dict):
                        state = state.get("after")
                    label = str(change.get("label") or "")
                    role = str(change.get("role") or "control")
                    if len(_json(state)) <= 60:
                        line = f"result: {evidence} — {role} {_json(label)} {field}={_short_receipt_value(state, 60)}"
                        _remove_list_item(data, "state_changes", change_index)
                        _remove_duplicate_state_for_label(data, label, role=role, field=field, value=state)
                    else:
                        line = f"result: {evidence} — {role} {_json(label)} {field} changed"
                else:
                    readback = data.get("readback")
                    verified_step = next((
                        step for step in data.get("steps", [])
                        if isinstance(step, dict) and step.get("verified") is True
                    ), None) if isinstance(data.get("steps"), list) else None
                    if data.get("verified") is True or verified_step is not None:
                        if verified_step is not None:
                            step_readback = verified_step.get("readback") or verified_step.get("focus_readback")
                            if step_readback and len(_json(step_readback)) <= 120:
                                line = f"result: verified — readback {_short_receipt_value(step_readback)}"
                                verified_step.pop("readback", None)
                                verified_step.pop("focus_readback", None)
                            elif step_readback:
                                line = "result: verified — readback available"
                            else:
                                line = f"result: verified — {verified_step.get('op') or 'action'}"
                            verified_step.pop("verified", None)
                        elif readback:
                            line = f"result: verified — readback {_short_receipt_value(readback)}"
                        else:
                            line = "result: verified"
                        if isinstance(readback, dict) and len(_json(readback)) <= 120:
                            data.pop("readback", None)
                        data.pop("verified", None)
                    elif readback:
                        line = f"result: done — readback {_short_receipt_value(readback)}"
                        if len(_json(readback)) <= 120:
                            data.pop("readback", None)
    if status == "stopped" and not failure and not explicit_unverified and line == "result: done":
        line = "result: done"
    opened = data.get("window_open") or data.get("windows_opened") or data.get("surface_switch")
    closed = data.get("dialog_closed")
    if closed:
        closed_title = str(closed.get("title") or "") if isinstance(closed, dict) else ""
        replacement = closed.get("replacement_surface") if isinstance(closed, dict) else None
        parent_title = str(replacement.get("title") or "") if isinstance(replacement, dict) else ""
        if line.startswith(("result: committed", "result: verified", "result: observed", "result: done — closed")):
            line += f'; closed "{closed_title}"' if closed_title else "; dialog closed"
            if parent_title:
                line += f'; back to "{parent_title}"'
            line += "; snapshot it to act"
        elif not failure and not explicit_unverified:
            line = f'result: done — closed "{closed_title}"' if closed_title else "result: done — dialog closed"
            if parent_title:
                line += f'; back to "{parent_title}"'
            line += "; snapshot it to act"
    if opened:
        windows = opened if isinstance(opened, list) else [opened]
        item = next((entry for entry in windows if isinstance(entry, dict)), {})
        title = str(item.get("title") or data.get("title") or item.get("surface") or "window")
        controls_listed = bool(item.get("buttons") or item.get("controls"))
        suffix = "; controls listed below" if controls_listed else "; snapshot it to act"
        if line.startswith(("result: committed", "result: verified", "result: observed", "result: done — closed")):
            line += f'; opened "{title}"' + suffix
        elif not failure and not explicit_unverified:
            line = f'result: done — opened "{title}"' + suffix
    data.pop("status", None)
    data.pop("dispatched", None)
    return line


class _BlockBuilder:
    def __init__(self) -> None:
        self.sections: list[tuple[str, list[str]]] = []

    def controls(self, data: dict[str, Any], key: str, section: str | None = None) -> None:
        items = data.get(key)
        if not isinstance(items, list):
            return
        if items:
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
    result_line = None
    if out.get("kind") == "ocr":
        lines = data.get("lines")
        if isinstance(lines, list) and lines:
            blocks.sections.append(("lines", [_ocr_line(line) for line in lines]))
            data["lines"] = POINTER
    else:
        result_line = _act_result_line(data) if out.get("kind") == "act" else None
        menu_items = data.get("menu_items") if out.get("kind") == "act" else None
        if isinstance(menu_items, list) and menu_items:
            lines = []
            for item in menu_items:
                if not isinstance(item, dict) or not item.get("name"):
                    continue
                attrs = {}
                if item.get("has_submenu") is True:
                    attrs["submenu"] = True
                if item.get("enabled") is False:
                    attrs["enabled"] = False
                suffix = f" {_json(attrs)}" if attrs else ""
                lines.append(f"{_json(str(item['name']))}{suffix}")
            if lines:
                blocks.sections.append(("menu_items", lines))
                data["menu_items"] = POINTER
        for key in ("navigation", "other_controls", "state_changes", "matches"):
            blocks.controls(data, key)
        blocks.controls(data, "results", "matches")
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
    then_blocks = None
    then = data.get("then") if out.get("kind") == "act" else None
    if isinstance(then, dict) and then.get("kind") in {"snapshot", "find", "ocr"} and isinstance(then.get("data"), dict):
        nested, then_blocks = compact_uia_text_blocks({
            "surface": str(then.get("surface") or out.get("surface") or ""),
            "revision": then.get("revision", out.get("revision", 0)),
            "kind": then["kind"],
            "data": then["data"],
        })
        then["data"] = nested["data"]
        if then_blocks:
            then_blocks = "\n\n".join(
                f"then.{section.splitlines()[0]}\n" + "\n".join(section.splitlines()[1:])
                for section in then_blocks.split("\n\n")
                if section.splitlines()
            )
    if then_blocks:
        block = "\n\n".join(part for part in (block, then_blocks) if part)
    if result_line:
        block = result_line + ("\n\n" + block if block else "")
    return (out, block or None)
