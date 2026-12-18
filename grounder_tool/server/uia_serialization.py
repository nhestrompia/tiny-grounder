"""Compact the known Windows UIA control lists in snapshots and action receipts."""

from __future__ import annotations

from collections import Counter
from typing import Any
from urllib.parse import unquote

from grounder.records import Element, ROLE_TO_ID
from grounder_tool.server.control_ops import semantic_operations

_FALSE_DEFAULTS = ("selected", "expanded", "checked")
_OBVIOUS_EXAMPLE_OPS = {"click", "select", "expand", "set_checked"}
_SNAPSHOT_GENERIC_OPS = {"click", "hover", "focus"}


def default_operations_by_role() -> dict[str, tuple[str, ...]]:
    """Role defaults derived from the same semantic operation source used by control hints."""
    return {
        role: tuple(op for op in semantic_operations(Element(id=0, role=role, text=""), role_defaults=True) if op not in _SNAPSHOT_GENERIC_OPS)
        for role in ROLE_TO_ID
    }


def default_operations_by_kind() -> dict[str, tuple[str, ...]]:
    return {
        kind: tuple(op for op in semantic_operations(Element(id=0, role="unknown", text=""), kind=kind, role_defaults=True) if op not in _SNAPSHOT_GENERIC_OPS)
        for kind in ("tree", "menu", "tab")
    }


def default_operations_for_control(payload: dict[str, Any]) -> tuple[str, ...]:
    element = Element(
        id=0,
        role=str(payload.get("role") or "unknown"),
        text="",
        tag=str(payload.get("tag") or ""),
        checked=payload.get("checked") if "checked" in payload else None,
        selected=payload.get("selected") if "selected" in payload else None,
        expanded=payload.get("expanded") if "expanded" in payload else None,
    )
    return tuple(op for op in semantic_operations(element, kind=str(payload.get("kind") or ""), role_defaults=True) if op not in _SNAPSHOT_GENERIC_OPS)


def default_operations_description() -> str:
    defaults = default_operations_by_role()
    groups: dict[tuple[str, ...], list[str]] = {}
    for role, operations in defaults.items():
        groups.setdefault(operations, []).append(role)
    roles = "; ".join(
        f"{'/'.join(roles)}={'/'.join(operations) if operations else 'none'}"
        for operations, roles in groups.items()
    )
    kinds = "; ".join(f"{kind}={'/'.join(operations)}" for kind, operations in default_operations_by_kind().items())
    return f"{roles}; kinds: {kinds}"


def _compact_control(
    payload: dict[str, Any],
    *,
    duplicate_label: bool,
    default_operations: tuple[str, ...] | None = None,
    keep_openable: bool = False,
    default_kind: str | None = None,
) -> dict[str, Any]:
    out = dict(payload)
    role = str(out.get("role") or "")
    if role == "unknown":
        out.pop("role", None)
    if default_kind is not None and out.get("kind") == default_kind:
        out.pop("kind", None)
    operations = out.get("operations")
    if isinstance(operations, list) and default_operations is not None and tuple(operations) == default_operations:
        out.pop("operations", None)
    for key in _FALSE_DEFAULTS:
        # A false checked value still identifies an unchecked control when its role is missing,
        # unknown, or the operation list says it can be toggled.
        if out.get(key) is False and not (
            key == "checked"
            and (not role or role == "unknown" or "set_checked" in (operations or []) or "set_checked" in (default_operations or ()))
        ):
            out.pop(key)
    example = out.get("example")
    if isinstance(example, dict) and example.get("op") in _OBVIOUS_EXAMPLE_OPS:
        out.pop("example", None)
    group, parent = out.get("group"), out.get("parent")
    if isinstance(group, str) and isinstance(parent, str) and group.casefold() in parent.casefold():
        out.pop("group", None)
    item_next = out.get("next_call")
    item_args = item_next.get("arguments") if isinstance(item_next, dict) else None
    path_in_next = isinstance(item_args, dict) and item_args.get("destination") == out.get("openable")
    if not duplicate_label and out.get("label"):
        out.pop("parent", None)
        if not out.get("hidden") and not keep_openable:
            out.pop("openable", None)
    elif out.get("openable"):
        out.pop("parent", None)
    if path_in_next:
        out.pop("openable", None)
    return out


def compact_uia_control(payload: dict[str, Any], *, default_operations: tuple[str, ...] | None = None) -> dict[str, Any]:
    """Apply UIA defaults to one control while retaining any path used for disambiguation."""
    return _compact_control(payload, duplicate_label=True, default_operations=default_operations)


def compact_control_list(
    controls: list[Any],
    *,
    label_key: str = "label",
    preserve_paths: set[str] | None = None,
    default_kind: str | None = None,
) -> list[Any]:
    """Compact one known control list, keeping duplicate-label paths for disambiguation."""
    labels = Counter(
        str(item.get(label_key) or "").casefold()
        for item in controls
        if isinstance(item, dict) and item.get(label_key) is not None
    )
    out: list[Any] = []
    for item in controls:
        if not isinstance(item, dict):
            out.append(item)
            continue
        role = str(item.get("role") or "")
        kind = str(item.get("kind") or "")
        default = default_operations_for_control(item)
        out.append(_compact_control(
            item,
            duplicate_label=bool(item.get(label_key) and labels[str(item.get(label_key) or "").casefold()] > 1),
            default_operations=default,
            keep_openable=str(item.get("openable") or "") in (preserve_paths or set()),
            default_kind=default_kind,
        ))
    return out


def _compact_find_matches(matches: list[Any]) -> list[Any]:
    control_indexes = [i for i, item in enumerate(matches) if isinstance(item, dict) and item.get("type") in {"control", "view_control"}]
    controls = compact_control_list([matches[i] for i in control_indexes], label_key="text")
    compact_matches = list(matches)
    for i, item in zip(control_indexes, controls):
        compact_matches[i] = item
    for index, item in enumerate(compact_matches):
        if not isinstance(item, dict):
            continue
        item = dict(item)
        item.pop("score", None)
        call = item.get("call")
        args = call.get("arguments") if isinstance(call, dict) else None
        action = args.get("action") if isinstance(args, dict) else None
        if item.get("type") in {"control", "view_control"} and isinstance(action, dict) and action.get("ref") == item.get("ref"):
            item.pop("ref", None)
        compact_matches[index] = item
    return compact_matches


def compact_uia_data(data: dict[str, Any]) -> dict[str, Any]:
    """Compact only the enumerated control-list fields; leave unrelated nested data untouched."""
    out = dict(data)
    if out.get("status") == "settled":
        out.pop("status", None)
    if out.get("detail") == "compact":
        out.pop("detail", None)
    if out.get("status") == "completed" and isinstance(out.get("steps"), list):
        out["steps"] = [
            {key: value for key, value in step.items() if key != "op"} if isinstance(step, dict) else step
            for step in out["steps"]
        ]
    for key in ("navigation", "other_controls", "state_changes"):
        if isinstance(out.get(key), list):
            next_call = out.get("next_call")
            next_args = next_call.get("arguments") if isinstance(next_call, dict) else None
            preserve_paths = {str(next_args.get("destination"))} if isinstance(next_args, dict) and next_args.get("destination") else set()
            out[key] = compact_control_list(
                out[key],
                preserve_paths=preserve_paths if key == "navigation" else None,
                default_kind="tree" if key == "navigation" else None,
            )
            if key == "state_changes":
                out[key] = [
                    {field: value for field, value in item.items() if not (field == "type" and value == "element_added")}
                    if isinstance(item, dict) else item
                    for item in out[key]
                ]
    find = out.get("find")
    if isinstance(find, dict) and isinstance(find.get("matches"), list):
        out["find"] = dict(find, matches=_compact_find_matches(find["matches"]))
    if isinstance(out.get("matches"), list):
        out["matches"] = _compact_find_matches(out["matches"])
    next_call = out.get("next_call")
    if isinstance(next_call, dict):
        matches = out.get("matches")
        if not isinstance(matches, list):
            nested_find = out.get("find")
            matches = nested_find.get("matches") if isinstance(nested_find, dict) else None
        if isinstance(matches, list) and matches and isinstance(matches[0], dict) and matches[0].get("call") == next_call:
            matches[0] = {key: value for key, value in matches[0].items() if key != "call"}
    post_state = out.get("post_state")
    if isinstance(post_state, dict) and isinstance(post_state.get("controls"), list):
        out["post_state"] = dict(post_state, controls=compact_control_list(post_state["controls"]))
    handles = out.get("handles")
    if isinstance(handles, dict):
        compact_handles = dict(handles)
        for key in ("controls", "navigation"):
            if isinstance(compact_handles.get(key), list):
                compact_handles[key] = compact_control_list(compact_handles[key])
        out["handles"] = compact_handles
    return out


def compact_uia_act_receipt(data: dict[str, Any], surface: str = "") -> dict[str, Any]:
    """Remove repeated UIA act facts whose source fields are already present in the receipt."""
    out = dict(data)
    url, title = out.get("url"), out.get("title")
    if isinstance(url, str) and isinstance(title, str) and url.startswith("uia://") and unquote(url[6:]) == title:
        out.pop("url", None)
    action = out.get("action")
    action_ref = action.get("ref") if isinstance(action, dict) else None
    target_ref = out.get("target_ref")
    if isinstance(surface, str) and isinstance(action_ref, str) and target_ref == f"{surface}:{action_ref}":
        out.pop("target_ref", None)
    resolution = out.get("resolution")
    if isinstance(resolution, dict) and not resolution.get("re_resolved") and resolution.get("identity_match") in {
        "exact", "exact_role_label_context", "recorded_visible_identity"
    }:
        out.pop("resolution", None)
    changes = out.get("changed")
    unchanged_prose = {"same revision content; no record changes observed", "no visible change observed"}
    if isinstance(changes, list) and all(item in unchanged_prose for item in changes):
        out.pop("changed", None)
    state_changes = out.get("state_changes")
    record_diff = out.get("record_diff")
    if isinstance(state_changes, list) and state_changes and out.get("diff_complete") is not False:
        if isinstance(record_diff, dict) and record_diff.get("page_replaced") is True:
            out["record_diff"] = {"page_replaced": True}
        else:
            out.pop("record_diff", None)
    elif isinstance(record_diff, dict):
        record_diff = dict(record_diff)
        if record_diff.get("page_replaced") is False:
            record_diff.pop("page_replaced", None)
        counts = record_diff.get("counts")
        if isinstance(counts, dict):
            counts = {key: value for key, value in counts.items() if key != "total" and value != 0}
            if counts:
                record_diff["counts"] = counts
            else:
                record_diff.pop("counts", None)
        out["record_diff"] = record_diff
    return compact_uia_data(out)


def compact_uia_ocr(data: dict[str, Any]) -> dict[str, Any]:
    """Drop OCR geometry repeated by its box and identical coordinate-frame aliases."""
    out = dict(data)
    frame = out.get("coordinate_frame")
    if isinstance(frame, dict):
        frame = dict(frame)
        if frame.get("image_size") == frame.get("viewport"):
            frame.pop("image_size", None)
        if frame.get("box_origin") == frame.get("origin"):
            frame.pop("box_origin", None)
        out["coordinate_frame"] = frame
    lines = out.get("lines")
    if isinstance(lines, list):
        compact_lines = []
        for line in lines:
            if not isinstance(line, dict):
                compact_lines.append(line)
                continue
            item = dict(line)
            box, center = item.get("box"), item.get("center")
            if isinstance(box, list) and len(box) == 4 and isinstance(center, list) and len(center) == 2:
                midpoint = [box[0] + box[2] / 2, box[1] + box[3] / 2]
                if all(abs(float(a) - float(b)) <= 0.5 for a, b in zip(center, midpoint)):
                    item.pop("center", None)
            compact_lines.append(item)
        out["lines"] = compact_lines
    return out


def compact_uia_read_rows(data: dict[str, Any]) -> dict[str, Any]:
    """Remove source examples already represented by returned rows, while keeping schema and cues."""
    out = dict(data)
    answer_format = out.get("answer_format")
    if isinstance(answer_format, dict) and isinstance(answer_format.get("columns"), dict) and isinstance(out.get("rows"), list) and out["rows"]:
        compact_format = dict(answer_format)
        columns = {}
        for key, column in answer_format["columns"].items():
            if not isinstance(column, dict):
                columns[key] = column
                continue
            compact_column = dict(column)
            compact_column.pop("examples", None)
            compact_column.pop("example_count", None)
            columns[key] = compact_column
        compact_format["columns"] = columns
        out["answer_format"] = compact_format
    coverage = out.get("coverage")
    if isinstance(coverage, dict) and coverage.get("complete") is True:
        out.pop("coverage_guidance", None)
    return out


def compact_uia_envelope(envelope: dict[str, Any]) -> dict[str, Any]:
    """Replay helper for the same UIA snapshot/find/act lists used by production builders."""
    if envelope.get("kind") not in {"snapshot", "find", "act", "ocr", "read_rows"} or not str(envelope.get("surface") or "").startswith("uia-"):
        return envelope
    data = envelope.get("data")
    if not isinstance(data, dict):
        return envelope
    if envelope.get("kind") == "act":
        data = compact_uia_act_receipt(data, str(envelope.get("surface") or ""))
    elif envelope.get("kind") == "ocr":
        data = compact_uia_ocr(data)
    elif envelope.get("kind") == "read_rows":
        data = compact_uia_read_rows(data)
    else:
        data = compact_uia_data(data)
    return {**envelope, "data": data}
