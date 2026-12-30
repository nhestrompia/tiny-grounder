"""Compact public receipts for successful open/act calls."""

from __future__ import annotations

import json
import re
from typing import Any, Iterable

from grounder.records import Collection, Element, Page
from grounder_tool.server.control_ops import semantic_operations
from grounder_tool.server.uia_serialization import compact_uia_control, default_operations_for_control
from grounder_tool.server.desktop_file_panel import file_panel_next_call, save_panel_rename_state
from grounder_tool.server.refs import (
    SHORT_UIA_REF_RE,
    SurfaceState,
    element_from_uia_identity,
    identity_candidates,
    ref_for_element,
    uia_identity_matches,
    uia_identity_metadata,
)
from grounder_tool.server.semantic import canonical_label


def _present(value: Any) -> bool:
    return value is not None and value != "" and value != [] and value != {}


def _drop_empty(data: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in data.items() if _present(value)}


def receipt_label(label: str, limit: int) -> str:
    text = " ".join(label.split())
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def receipt_value_text(value: Any, limit: int = 100) -> str:
    """Bounded editable value with line boundaries intact; labels collapse whitespace, values must not."""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n").replace("\u2028", "\n").replace("\u2029", "\n")
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def bounded_receipt_labels(labels: Iterable[str], count: int, characters: int) -> list[str]:
    out = []
    for label in labels:
        if len(out) == count or characters <= 3:
            break
        label = receipt_label(label, min(48, characters))
        if label:
            out.append(label)
            characters -= len(label)
    return out


def receipt_headers(collection: Collection | None) -> list[str]:
    if collection is None or collection.kind not in {"table", "grid"}:
        return []
    labels = (column.get("label", "") for column in collection.columns if not column.get("unnamed"))
    return bounded_receipt_labels(labels, 12, 160)


def slim_collection(collection: dict[str, Any] | None, *, drop_first_rows: bool = False) -> dict[str, Any] | None:
    if collection is None:
        return None
    sample_refs = list(collection.get("sample_refs") or [])
    if not sample_refs:
        sample = collection.get("sample_row") or {}
        sample_refs = [ref for ref in (sample.get("refs") or {}).values() if ref][:2]
    coverage = collection.get("coverage") or {}
    fields = [(field if isinstance(field, str) else field.get("label") or field.get("id")) for field in (collection.get("fields") or [])[:5]]
    first_rows = [] if drop_first_rows else [slim_row_preview(row) for row in (collection.get("first_rows") or [])[:6]]
    preview_keys = list((first_rows[0].get("cells") or {}).keys()) if first_rows else []
    if fields == preview_keys:
        fields = []
    return _drop_empty({
        "handle": collection.get("handle"),
        "name": collection.get("name") or collection.get("title") or collection.get("label"),
        "kind": collection.get("kind"),
        "ref": collection.get("ref"),
        "state": collection.get("state", coverage.get("state")),
        "ready": collection.get("ready"),
        "visible": collection.get("visible", collection.get("rows_visible", coverage.get("seen"))),
        "total": collection.get("total", coverage.get("total")),
        "complete": collection.get("complete", coverage.get("complete")),
        "fields": fields,
        **({"headers": collection["headers"]} if collection.get("headers") else {}),
        "key_values": collection.get("key_values"),
        "sample_refs": sample_refs[:2],
        "first_rows": first_rows,
    })


def slim_row_preview(row: dict[str, Any]) -> dict[str, Any]:
    cells: dict[str, Any] = {}
    for key, value in list((row.get("cells") or {}).items())[:4]:
        if isinstance(value, dict):
            if value.get("ref"):
                value = {part: value.get(part) for part in ("text", "ref") if value.get(part) not in (None, "")}
            else:
                text = value.get("text")
                value = text if text not in (None, "") else value.get("value")
        cells[key] = value
    out = {key: value for key, value in {"key": row.get("key"), "cells": cells}.items() if value not in (None, "", {}, [])}
    actions = row.get("actions") or []
    if actions:
        out["actions"] = [{key: item.get(key) for key in ("ref", "label", "operations") if item.get(key)} for item in actions[:2]]
    return out


def _slim_first_row(first: dict[str, Any]) -> dict[str, Any]:
    cells: dict[str, Any] = {}
    for key, value in list((first.get("cells") or {}).items())[:3]:
        if isinstance(value, dict):
            text = value.get("text")
            value = text if text not in (None, "") else value.get("value")
        cells[key] = value
    return {key: value for key, value in {"key": first.get("key"), "cells": cells}.items() if value not in (None, "", {}, [])}


def _slim_filter_result(item: dict[str, Any]) -> dict[str, Any]:
    evidence = item.get("evidence") or {}
    collection = evidence.get("collection") or {}
    control = evidence.get("control") or {}
    slim_evidence = _drop_empty({
        "mechanism": evidence.get("mechanism"),
        "already_active": evidence.get("already_active"),
        "active_filter": evidence.get("active_filter"),
        "control": _drop_empty({
            "ref": control.get("ref"),
            "checked": control.get("checked"),
            "selected": control.get("selected"),
            "selected_option": control.get("selected_option"),
        }),
        "collection": _drop_empty({
            "changed": collection.get("changed"),
            "consistent": collection.get("consistent"),
            "contradicted": collection.get("contradicted"),
            "rows_checked": collection.get("rows_checked"),
            "rows_consistent": collection.get("rows_consistent"),
            "rows_outside": (collection.get("rows") or {}).get("rows_outside"),
        }),
        "url_filter_parameter": evidence.get("url_filter_parameter"),
    })
    return _drop_empty({
        "field": item.get("field"),
        "operator": item.get("operator"),
        "value": item.get("value"),
        "outcome": item.get("outcome"),
        "available_values": item.get("available_values"),
        "error": item.get("error"),
        "evidence": slim_evidence,
    })


def compact_open_receipt(data: dict[str, Any]) -> dict[str, Any]:
    """Keep destination evidence and executable handles, drop page dumps and verbose predicates."""
    identity = data.get("identity") or {}
    post = data.get("post_state") or {}
    path = [step.get("edge", {}).get("label") for step in data.get("path_taken") or []]
    path = [label for label in path if label]
    changed = {
        **({"path": path} if path else {}),
        **({"active_filters": data.get("active_filters")} if data.get("active_filters") else {}),
        **({"active_sort": data.get("active_sort")} if data.get("active_sort") else {}),
    }
    collection = data.get("collection") or {}
    inlined_key_values = {canonical_label(key) for key in (collection.get("key_values") or {})}

    def handle_collection(item: dict[str, Any]) -> dict[str, Any] | None:
        name = item.get("title") or item.get("name") or item.get("label")
        inlined = item.get("kind") == "key_value" and canonical_label(str(name or "")) in inlined_key_values
        slimmed = slim_collection(item, drop_first_rows=inlined)
        if inlined and slimmed:
            return {key: slimmed[key] for key in ("handle", "name", "kind", "total") if key in slimmed}
        return slimmed

    out = {
        "status": data.get("status"),
        "url": identity.get("url") or post.get("url"),
        "title": identity.get("title") or post.get("title"),
        "http_status": data.get("http_status"),
        "error": data.get("error"),
        "breadcrumb": data.get("breadcrumb"),
        "heading": data.get("heading"),
        **({"summary": data["summary"]} if data.get("summary") else {}),
        "changed": changed,
        "collection": slim_collection(collection),
        "view_state": (data.get("post_state") or {}).get("view_state"),
        "canonical": post.get("canonical"),
        "handles": _drop_empty({
            "collections": [
                slimmed for item in post.get("collections", [])
                if item.get("handle") != (data.get("collection") or {}).get("handle")
                for slimmed in [handle_collection(item)]
                if slimmed
            ][:2],
            "navigation": post.get("navigation", [])[:4],
            "controls": post.get("controls", [])[:4],
        }),
        "detail": "compact",
    }
    windows = data.get("desktop_windows") if isinstance(data.get("desktop_windows"), list) else []
    if len(windows) > 1 or any(isinstance(item, dict) and (item.get("modal") or item.get("kind") == "dialog") for item in windows):
        out["windows"] = [dict(item) for item in windows if isinstance(item, dict)][:8]
    apps = data.get("desktop_apps") if isinstance(data.get("desktop_apps"), list) else []
    if len(apps) > 1:
        out["apps"] = [dict(item) for item in apps if isinstance(item, dict)][:12]
    first = data.get("first_relevant_row")
    if first:
        out["first_relevant_row"] = _slim_first_row(first)
    for key in ("interpreted_as", "candidates", "suggested_action", "matched_destination", "form", "link_hint"):
        if data.get(key) not in (None, "", [], {}):
            out[key] = data[key]
    if data.get("filter_results"):
        out["filter_results"] = [_slim_filter_result(item) for item in data["filter_results"]]
    if data.get("requested_predicates"):
        failed = [item for item in data["requested_predicates"] if item.get("satisfied") is False]
        if failed:
            out["failed_predicates"] = failed[:3]
    failure = open_failure_reason(data)
    if failure:
        out["failure"] = failure
    return _drop_empty(out)


OPEN_FAILURE_REASON_CHARS = 320


def open_failure_reason(data: dict[str, Any]) -> str:
    """One short reason why an open did not arrive, from the navigator's failure list.

    Arrived opens carry none, so successful receipts are unchanged. A failed launch fallback is the most
    specific reason (it names the OS error), otherwise the last recorded failure wins."""
    if data.get("status") == "arrived":
        return ""
    failures = [str(item).strip() for item in data.get("failures") or [] if str(item or "").strip()]
    if not failures:
        return ""
    reason = next((item for item in reversed(failures) if item.startswith("desktop application fallback failed")), failures[-1])
    if len(reason) > OPEN_FAILURE_REASON_CHARS:
        reason = reason[: OPEN_FAILURE_REASON_CHARS - 1].rstrip() + "…"
    return reason


def _act_changes(data: dict[str, Any]) -> list[str]:
    labels = {
        "url_changed": "url changed",
        "title_changed": "title changed",
        "focus_changed": "focus changed",
        "dialog_changed": "dialog changed",
        "page_marker_changed": "page content changed",
    }
    changes = [label for key, label in labels.items() if data.get(key)]
    if data.get("new_alerts"):
        changes.append("new alert")
    record_diff = data.get("record_diff")
    if not changes and isinstance(record_diff, dict) and record_diff.get("changed"):
        changes.append("records changed")
    return changes or [data.get("change_hint") or "no visible change observed"]


def compact_act_receipt(data: dict[str, Any], desktop: bool = False, uia: bool | None = None) -> dict[str, Any]:
    """Keep action outcome, change summary and handles needed for the next step."""
    target = data.get("target") if isinstance(data.get("target"), dict) else {}
    verification = data.get("verification")
    collections = data.get("collections") if isinstance(data.get("collections"), list) else []
    out = {
        "status": data.get("status"),
        "action": data.get("normalized_action") or data.get("action"),
        "dispatched": data.get("dispatched"),
        "url": data.get("url"),
        "title": data.get("title"),
        "changed": _act_changes(data),
        "target_ref": target.get("ref"),
        "collections": [item for item in (slim_collection(collection) for collection in collections[:3] if isinstance(collection, dict)) if item],
        "detail": "compact",
    }
    optional_keys = ("interpreted_as", "form", "selected", "missing", "clipboard", "surface_switch", "ends_with_newline", "line_count", "trailing_newline")
    keep_uia_fields = uia if uia is not None else desktop
    if keep_uia_fields and "transferred" in data:
        for key in ("transferred", "unverified", "destination"):
            if key in data:
                out[key] = data[key]
    if not desktop or keep_uia_fields:
        optional_keys += ("resolution",)
        # These action-loop diagnostics belong to the UIA receipt contract. macOS keeps the
        # pre-branch AX receipt shape, where repeated actions and confirmation strings were absent.
        optional_keys += ("no_progress", "confirmed")
    for key in optional_keys:
        if data.get(key) not in (None, "", [], {}):
            out[key] = data[key]
    if data.get("verified") is not None and not (keep_uia_fields and "transferred" in data):
        out["verified"] = data["verified"]
        if data.get("context"):
            out["evidence"] = data["context"]
        if data["verified"]:
            out["readback"] = "content verified by control readback; no verification screenshot needed"
    if isinstance(verification, dict) and verification:
        out["verification"] = {
            key: verification.get(key) for key in ("ok", "status", "reason", "observed") if verification.get(key) not in (None, "", {}, [])
        }
    field_receipts = data.get("field_receipts") if isinstance(data.get("field_receipts"), list) else []
    if field_receipts:
        out["field_receipts"] = [
            {key: item.get(key) for key in ("field", "ok", "value", "error") if item.get(key) not in (None, "", {}, [])}
            for item in field_receipts[:4]
            if isinstance(item, dict)
        ]
    post = data.get("post_state") if isinstance(data.get("post_state"), dict) else {}
    if post:
        reported = {str(item.get("handle") or item.get("id")) for item in collections[:3] if isinstance(item, dict)}
        post_controls = post.get("controls")
        if not isinstance(post_controls, list):
            # The post-state delta-slimmer replaces an unchanged control list with the string
            # "unchanged"; a non-list sentinel means nothing new to report, not rows to iterate.
            post_controls = []
        if desktop:
            # Form controls already carry ref+label+value; repeating them in handles.controls is pure resubmission cost.
            form_refs = {str(item.get("ref")) for item in data.get("form") or [] if isinstance(item, dict)}
            controls = [item for item in post_controls if isinstance(item, dict) and str(item.get("ref")) not in form_refs][:4]
        else:
            controls = [item for item in post_controls if isinstance(item, dict)][:4]
        navigation = post.get("navigation") if isinstance(post.get("navigation"), list) else []
        post_collections = post.get("collections") if isinstance(post.get("collections"), list) else []
        handles = _drop_empty({
            "collections": [
                slimmed for item in post_collections
                if isinstance(item, dict) and str(item.get("handle") or item.get("id")) not in reported
                for slimmed in [slim_collection(item)]
                if slimmed
            ][:3],
            "navigation": [item for item in navigation[:4] if isinstance(item, dict)],
            "controls": controls,
        })
        # AX enrichment below derives targeted control/navigation handles from the actual action.
        # Keep UIA's generic post-state handle list, which is its measured branch contract.
        if not desktop or keep_uia_fields:
            out["handles"] = handles
        view_state = post.get("view_state")
        view = dict(view_state) if isinstance(view_state, dict) else {}
        if post.get("active_filters") or post.get("active_sort"):
            view.update({"active_filters": post.get("active_filters", [])[:3], "active_sort": post.get("active_sort", [])[:3]})
        if view:
            out["view_state"] = view
        if post.get("canonical"):
            out["canonical"] = post["canonical"]
    out = _drop_empty(out)
    if keep_uia_fields and "transferred" in data:
        out["transferred"] = data["transferred"]
    if data.get("text") is not None:
        # An empty document is a successful read with an exact result.
        out["text"] = data["text"]
    return out


DESKTOP_ACT_HINT = "receipt is current and readback.value is authoritative; do not snapshot/screenshot/OCR just to confirm; batch dependent steps"


def _compact_ax_action_guidance(out: dict[str, Any], adapter: str) -> dict[str, Any]:
    """Project exact AX control/guidance overlaps while keeping per-ref state intact."""
    if adapter != "ax":
        return _drop_empty(out)
    out = dict(out)
    readback = out.get("readback")
    if (
        not isinstance(readback, dict) or not _present(readback.get("value"))
        or out.get("status") not in {"settled", "completed"}
        or out.get("final_extraction_error") or out.get("diff_complete") is False
    ):
        out.pop("hint", None)

    seen: dict[str, dict[str, Any]] = {}
    rename_examples: set[str] = set()

    descriptions = [out.get("focus")]
    for key in ("selected", "form"):
        if isinstance(out.get(key), list):
            descriptions.extend(out[key])
    additions = [item for item in (out.get("state_changes") if isinstance(out.get("state_changes"), list) else [])
                 if isinstance(item, dict) and item.get("type") == "element_added"]

    def same(value: Any, other: Any) -> bool:
        # Python considers False == 0, including inside example payloads. State and
        # actionable instructions require exact JSON types as well as equal values.
        if type(value) is not type(other):
            return False
        if isinstance(value, dict):
            return value.keys() == other.keys() and all(same(item, other[key]) for key, item in value.items())
        if isinstance(value, list):
            return len(value) == len(other) and all(same(a, b) for a, b in zip(value, other))
        return value == other

    def matching(control: dict[str, Any], candidates: list[Any]) -> list[dict[str, Any]]:
        return [item for item in candidates if isinstance(item, dict) and control.get("ref")
                and all(key in control and key in item and same(control[key], item[key])
                        for key in ("ref", "role", "label"))]

    if isinstance(out.get("handles"), dict):
        handles = dict(out["handles"])
        controls = handles.get("controls")
        if isinstance(controls, list):
            # A handle adds no next-step information when one current description
            # already carries every field. Never combine partial/conflicting views
            # to prove coverage, or remove focus/selection/transition membership.
            handles["controls"] = [control for control in controls if not (
                isinstance(control, dict) and any(
                    all(key in item and same(value, item[key]) for key, value in control.items())
                    for item in matching(control, descriptions + additions)
                )
            )]
        out["handles"] = _drop_empty(handles)

    def compact(control: Any) -> Any:
        if not isinstance(control, dict) or not control.get("ref"):
            return control
        item = dict(control)
        previous = seen.setdefault(str(item["ref"]), {})
        # Only guidance is shared: focus/selection membership, labels, values, booleans,
        # context and exceptional instructions remain at their original locations.
        for key in ("operations", "example", "finish_example", "input_hint", "shortcut_hint"):
            if key not in item:
                continue
            value = item[key]
            if key in previous and same(previous[key], value):
                item.pop(key)
            else:
                previous[key] = value
        example = item.get("example")
        operations = control.get("operations")
        if (
            isinstance(example, dict) and example == {
                "op": "type", "ref": item["ref"], "text": "<new item name>",
                "replace": True, "submit": True,
            }
            and isinstance(operations, list) and "type" in operations
            and not any(control.get(key) for key in ("editing", "input_hint", "shortcut_hint", "finish_example"))
        ):
            # This exact generic rename template can teach identical row controls once.
            # Each ref still advertises its own operations; editor and submenu examples
            # encode different behavior and never enter this template pool.
            signature = json.dumps([item.get("role"), operations], sort_keys=True)
            if signature in rename_examples:
                item.pop("example")
            else:
                rename_examples.add(signature)
        return item

    if isinstance(out.get("focus"), dict):
        out["focus"] = compact(out["focus"])
    for key in ("selected", "form"):
        if isinstance(out.get(key), list):
            out[key] = [compact(item) for item in out[key]]
    if isinstance(out.get("handles"), dict):
        handles = dict(out["handles"])
        for key in ("controls", "navigation"):
            if isinstance(handles.get(key), list):
                handles[key] = [compact(item) for item in handles[key]]
        out["handles"] = handles
    if isinstance(out.get("state_changes"), list):
        controls = (out.get("handles") or {}).get("controls") or []
        candidates = [*descriptions, *controls]
        changes = []
        for change in out["state_changes"]:
            item = dict(change) if isinstance(change, dict) else change
            if isinstance(item, dict) and item.get("type") == "element_added":
                for key in ("operations", "example", "finish_example", "input_hint", "shortcut_hint"):
                    if key in item and any(key in control and same(item[key], control[key])
                                           for control in matching(item, candidates)):
                        item.pop(key)
            changes.append(item)
        out["state_changes"] = changes
    return _drop_empty(out)


def _clip_state_text(value: Any, limit: int = 80) -> Any:
    if not isinstance(value, str):
        return value
    return receipt_label(value, limit)


def desktop_element_state(state: SurfaceState, element: Element, *, include_value: bool = True, page: Page | None = None) -> dict[str, Any]:
    """Small executable description of one desktop element in the committed revision."""
    item = {
        "ref": ref_for_element(state, element),
        "role": element.role,
        "label": receipt_label(element.text, 72),
    }
    if include_value and element.value not in (None, ""):
        item["value"] = receipt_value_text(element.value, 100)
    if element.readonly:
        item["readonly"] = True
    if element.focused and element.enabled and not element.readonly and element.role in {"textbox", "searchbox", "combobox"}:
        if element.value in (None, ""):
            item["empty"] = True
            item["example"] = {"op": "type", "ref": item.get("ref"), "text": "<text>", "replace": True}
        if element.collection_row:
            item["editing"] = True
            if element.value in (None, ""):
                item["input_hint"] = "new empty item editor; type the item title here"
            else:
                chord = desktop_inline_commit_chord(element, page)
                item["example"] = {"op": "type", "ref": item.get("ref"), "text": "<replacement title>", "replace": True}
                item["input_hint"] = f"replace this inline row field directly; finish with {chord}"
            item["finish_example"] = {"op": "key", "chord": desktop_inline_commit_chord(element, page)}
    operations = []
    if element.collection_row and element.role != "menuitem" and (element.selected is True or element.focused or element.active_region):
        operations = [op for op in semantic_operations(element) if op in {"type", "click"}]
        # Native list/tree labels often become inline editors when type is directed at the selected row;
        # the adapter implements that rename gesture even when AX reports the label as static/other.
        if element.text and element.enabled and not element.readonly and "type" not in operations:
            operations.insert(0, "type")
        operations.append("context_menu")
    if operations:
        item["operations"] = list(dict.fromkeys(operations))
        if "type" in item["operations"] and not element.focused:
            item["example"] = {"op": "type", "ref": item.get("ref"), "text": "<new item name>", "replace": True, "submit": True}
    for key in ("checked", "selected", "expanded"):
        value = getattr(element, key)
        if value is not None:
            item[key] = value
    item = _drop_empty(item)
    if state.adapter == "uia":
        item = compact_uia_control(item, default_operations=default_operations_for_control(item))
    return item


def _desktop_control_with_state(state: SurfaceState, control: dict[str, Any]) -> dict[str, Any]:
    item = dict(control)
    # The operation schema already says how act is spelled. Repeating an operations list and a full
    # example payload on every desktop control costs more input tokens than the guidance is worth.
    item.pop("operations", None)
    item.pop("example", None)
    element = state.refs.get(str(control.get("ref") or ""))
    if element is not None:
        if element.readonly:
            item["readonly"] = True
        if element.role == "menuitem":
            edit_ops = ["select_option"] if element.submenu else ["click"]
            if element.submenu:
                item["example"] = {"op": "select_option", "ref": item.get("ref"), "values": ["<exact option>"]}
                item["input_hint"] = "select_option opens this submenu directly; do not click or expand first"
        else:
            edit_ops = [op for op in semantic_operations(element) if op in {"type", "select_option", "set_checked", "select", "expand", "adjust"}]
        if element.collection_row and element.role != "menuitem" and (element.selected is True or element.focused or element.active_region):
            if element.text and element.enabled and not element.readonly and "type" not in edit_ops:
                edit_ops.insert(0, "type")
            edit_ops.append("context_menu")
        if edit_ops:
            item["operations"] = list(dict.fromkeys(edit_ops))
        if element.tag == "AXDateTimeArea":
            item["input_hint"] = "type the full date/time directly on this ref; do not click first"
        elif element.tag == "AXTextArea" and element.context and len(element.abs_box) == 4 and element.abs_box[2] >= 250:
            item["input_hint"] = "type directly on this document text area ref; do not use coordinates"
        if element.tag in {"AXTextArea", "AXTextField"} and any(separator in str(element.value or "") for separator in ("\n", "\u2028", "\u2029")):
            item["shortcut_hint"] = "macOS line ends: CMD+LEFT/RIGHT; document start/end: CMD+UP/DOWN; add SHIFT to select. HOME/END only scroll"
        if element.context and ((element.tag == "AXTextArea" and len(element.abs_box) == 4 and element.abs_box[2] >= 250) or (element.value not in (None, "") and element.text == str(element.value))):
            # Large native document areas and value-labelled inputs are ambiguous without their
            # surrounding window/form labels. Include the compact context only for those.
            item["parent"] = receipt_label(element.context, 72)
        for key in ("value", "checked", "selected", "expanded"):
            value = getattr(element, key)
            if value not in (None, ""):
                # AX editable controls often use the current value as their visible label. Repeating the
                # same string as label and value doubles receipt cost without adding state evidence.
                if key == "value" and str(value) == element.text and len(str(value)) <= 72:
                    continue
                item[key] = receipt_value_text(value, 100) if key == "value" else value
    item = _drop_empty(item)
    if state.adapter == "uia":
        item = compact_uia_control(item, default_operations=default_operations_for_control(item))
    return item


def desktop_handles(
    state: SurfaceState,
    post: dict[str, Any],
    form: list[dict[str, Any]] | None = None,
    *,
    control_limit: int = 4,
    exclude_handles: set[str] | None = None,
) -> dict[str, Any]:
    """Executable next-step handles with already-reported collections and form duplication removed."""
    form_refs = {str(item.get("ref") or "") for item in form or []}
    excluded = exclude_handles or set()
    controls = []
    # The uia delta-slimmer can leave the string "unchanged" here; iterating it crashed ax act receipts.
    for control in post.get("controls") if isinstance(post.get("controls"), list) else []:
        if not isinstance(control, dict) or str(control.get("ref") or "") in form_refs:
            continue
        controls.append(control)
    if any((control.get("role") or "") == "menuitem" for control in controls):
        control_limit = max(control_limit, 12)
    editable_count = sum(1 for control in controls if control.get("role") in {"textbox", "searchbox", "combobox", "spinbutton"})
    if editable_count >= 3:
        # Native event/detail popovers often have title/location/start/end/calendar fields. Truncating
        # those active form controls to four makes agents screenshot or retype values that were already
        # verified, while the extra refs are small compared with one image turn.
        control_limit = max(control_limit, 8)
    slim_controls = [_desktop_control_with_state(state, control) for control in controls[:control_limit]]
    return _drop_empty({
        "collections": [
            item for collection in post.get("collections", [])[:3]
            if str(collection.get("handle") or collection.get("id")) not in excluded
            for item in [slim_collection(collection)]
            if item
        ],
        "navigation": post.get("navigation", [])[:4],
        "controls": slim_controls,
    })


def desktop_focus_and_selection(state: SurfaceState, page: Page) -> dict[str, Any]:
    focused = next((element for element in page.elements if element.focused), None)
    selected = [element for element in page.elements if element.selected is True][:3]
    return _drop_empty({
        "focus": desktop_element_state(state, focused, page=page) if focused is not None else None,
        "selected": [desktop_element_state(state, element, include_value=False) for element in selected],
    })


def _desktop_element_change(state: SurfaceState, page: Page, entry: dict[str, Any]) -> dict[str, Any]:
    node_id = str(entry.get("node_id") or "")
    element = next((item for item in page.elements if (item.node_id or str(item.id)) == node_id), None)
    item = {
        "ref": ref_for_element(state, element) if element is not None else "",
        "role": entry.get("role"),
        "label": receipt_label(str(entry.get("label") or ""), 72),
    }
    changes: dict[str, Any] = {}
    for field in ("value", "checked", "selected", "expanded", "enabled", "text"):
        change = (entry.get("changes") or {}).get(field)
        if not isinstance(change, dict):
            continue
        clip = (lambda item: receipt_value_text(item, 80)) if field == "value" else _clip_state_text
        changes[field] = _drop_empty({
            "before": clip(change.get("before")),
            "after": clip(change.get("after")),
        })
    if changes:
        item["changes"] = changes
    return _drop_empty(item)


def _desktop_collection_change(entry: dict[str, Any]) -> dict[str, Any]:
    row_count = entry.get("row_count")
    item = {
        "collection": entry.get("collection"),
        "type": entry.get("type"),
        "row_count": row_count if isinstance(row_count, int) else row_count,
    }
    if isinstance(row_count, dict):
        item["row_count"] = _drop_empty({"before": row_count.get("before"), "after": row_count.get("after")})
    for key, source in (("added_rows", "added_rows"), ("removed_rows", "removed_rows"), ("changed_rows", "changed_rows")):
        rows = entry.get(source)
        if isinstance(rows, list) and rows:
            item[key] = len(rows)
    for key in ("filter", "sort"):
        if entry.get(key) is not None:
            item[key] = entry[key]
    return _drop_empty(item)


def desktop_state_changes(state: SurfaceState, page: Page, record_diff: dict[str, Any] | None, limit: int = 6) -> list[dict[str, Any]]:
    """High-signal state transitions the agent otherwise rediscoveres with a screenshot."""
    if isinstance(record_diff, dict) and "entries" not in record_diff:
        stashed = getattr(state, "last_diff_entries", None)
        if stashed is not None:
            record_diff = {**record_diff, "entries": stashed}
    if not isinstance(record_diff, dict):
        return []
    def element_priority(entry: dict[str, Any]) -> int:
        kind = entry.get("type")
        if kind == "element_added":
            return 6 if entry.get("role") in {"textbox", "searchbox", "combobox", "button", "checkbox", "radio", "tab", "menuitem"} else 5
        if kind == "element_removed":
            return 2
        if kind in {"added", "removed", "changed"} and entry.get("collection"):
            return 3
        if kind != "element_changed":
            return 4
        changes = entry.get("changes") or {}
        if any(field in changes for field in ("value", "checked", "selected", "expanded")):
            return 5
        text_change = changes.get("text") if isinstance(changes.get("text"), dict) else {}
        before, after = str(text_change.get("before") or ""), str(text_change.get("after") or "")
        if before and after:
            return 3
        if before or after:
            return 2
        return 0

    indexed_entries = list(enumerate(record_diff.get("entries") or []))
    indexed_entries.sort(key=lambda pair: (-element_priority(pair[1]), pair[0]))
    out: list[dict[str, Any]] = []
    seen_without_refs: set[str] = set()
    for _order, entry in indexed_entries:
        if len(out) >= limit:
            break
        kind = entry.get("type")
        if kind == "element_changed":
            if element_priority(entry) == 0:
                continue
            item = _desktop_element_change(state, page, entry)
        elif kind in {"added", "removed", "changed"} and entry.get("collection"):
            item = _desktop_collection_change(entry)
        elif kind in {"element_added", "element_removed"}:
            node_id = str(entry.get("node_id") or "")
            element = next((item for item in page.elements if (item.node_id or str(item.id)) == node_id), None)
            # Native node ids are positional. A semantic removal means that identity is absent from the
            # new page, so the same node id there belongs to an unrelated replacement and must not be reified.
            fresh_ref = ref_for_element(state, element) if kind == "element_added" and element is not None else ""
            item = _drop_empty({
                "type": kind,
                "ref": fresh_ref,
                "role": entry.get("role"),
                "label": receipt_label(str(entry.get("label") or ""), 72),
            })
            if (
                state.adapter == "ax" and kind == "element_added" and fresh_ref
                and element is not None and state.page is page
                and element.role == entry.get("role")
                and element.text == entry.get("label", "")
                and ("context" not in entry or element.context == entry["context"])
                and element.role in {"textbox", "searchbox", "combobox", "spinbutton", "button",
                                     "checkbox", "radio", "switch", "tab", "menuitem", "slider"}
            ):
                # The post-state control preview may omit a newly opened editor/menu. Its diff
                # ref is already current: carry the same capabilities/state as a handle so the
                # next action needs no find. Keep this data-only, without another hint/template.
                control = _desktop_control_with_state(state, item)
                for key in ("operations", "value", "checked", "selected", "expanded", "readonly", "parent"):
                    if key in control:
                        item[key] = control[key]
                if element.context:
                    item["parent"] = receipt_label(element.context, 72)
                if not element.enabled or not element.in_viewport or element.readonly:
                    item.pop("operations", None)
                    if not element.enabled:
                        item["enabled"] = False
                    if not element.in_viewport:
                        item["in_viewport"] = False
                elif (
                    element.role in {"textbox", "searchbox", "combobox", "spinbutton"}
                    and element.value == ""
                ):
                    item["empty"] = True
        elif kind in {"dialog_changed", "alert_added", "page_replaced", "page_title_changed", "page_url_changed"}:
            item = {key: entry.get(key) for key in ("type", "before", "after", "text", "title", "url") if entry.get(key) not in (None, "", {}, [])}
        else:
            continue
        if item:
            # Nested native editors often emit the same value/text transition through both their container
            # and child field. They are one visible change; keep the first, most structural report only.
            # Distinct added AX controls can have identical labels and state (e.g. form
            # fields). Each current ref remains independently actionable, even then.
            keep_ref = state.adapter == "ax" and kind == "element_added" and item.get("ref")
            identity = item if keep_ref else {key: value for key, value in item.items() if key != "ref"}
            fingerprint = json.dumps(identity, sort_keys=True, separators=(",", ":"), default=str)
            if fingerprint in seen_without_refs:
                continue
            seen_without_refs.add(fingerprint)
            out.append(item)
    return out


def uia_committed_lines(state: SurfaceState, page: Page | None, steps: list[dict[str, Any]], actions: list[dict[str, Any]]) -> list[str]:
    """One decisive line per mutating batch action, evidence-graded.

    "(committed)" requires a post-act readback of the new value from the final extraction — a
    settled dispatch is not evidence on Windows, where Qt providers silently discard toggles and
    combo selections. Without readback the line says "(dispatched, not read back)"; a readback
    showing the old value says "(not applied: still ...)". Uniform shape, one line per action.
    """
    if page is None:
        return []
    lines: list[str] = []
    for step, action in zip(steps, actions):
        if step.get("status") == "failed":
            continue
        op = action.get("op")
        if op not in {"set_checked", "select_option"}:
            continue
        ref = str(action.get("ref") or "")
        # Agents pass the full canonical ref as displayed; ref_history is keyed by the canonical
        # surface-prefixed form. Normalize bare forms before lookup so both resolve.
        short_identity = None
        if SHORT_UIA_REF_RE.fullmatch(ref) and state.uia_ref_registry is not None:
            ref_surface, _node, short_identity = state.uia_ref_registry.resolve(ref)
            if ref_surface != state.id:
                short_identity = None
        elif ref and not ref.startswith(f"{state.id}:"):
            ref = f"{state.id}:{ref}"
        element = _fresh_identity_element(state, page, "", ref) if ref else None
        label = str(getattr(element, "text", "") or "").strip() if element is not None else ""
        if not label:
            old = element_from_uia_identity("", short_identity) if short_identity is not None else state.ref_history.get(ref) if ref else None
            label = str(getattr(old, "text", "") or getattr(old, "label", "") or "").strip() if old is not None else ""
        name = f' "{label}"' if label else ""
        if op == "set_checked":
            desired = bool(action.get("checked"))
            word = "on" if desired else "off"
            if element is None:
                lines.append(f"checkbox{name} set {word} (dispatched, not read back)")
                continue
            actual = getattr(element, "checked", None)
            if actual is None:
                lines.append(f"checkbox{name} set {word} (dispatched, not read back)")
            elif bool(actual) == desired:
                lines.append(f"checkbox{name} = {word} (committed)")
            else:
                still = "on" if actual else "off"
                lines.append(f"checkbox{name} (not applied: still {still})")
        elif op == "select_option":
            values = action.get("values") or ([action["value"]] if action.get("value") else [])
            wanted = str(values[0]) if values else ""
            if element is None:
                lines.append(f"combobox{name} set to \"{wanted}\" (dispatched, not read back)")
                continue
            actual = str(getattr(element, "value", "") or getattr(element, "text", "") or "").strip()
            if not actual:
                lines.append(f"combobox{name} set to \"{wanted}\" (dispatched, not read back)")
            elif actual.strip().casefold() == wanted.strip().casefold():
                lines.append(f"combobox{name} = \"{actual}\" (committed)")
            else:
                lines.append(f"combobox{name} (not applied: still \"{actual}\")")
        if len(lines) >= 6:
            break
    return lines


def _element_by_node(page: Page) -> dict[str, Element]:
    return {element.node_id or str(element.id): element for element in page.elements}


def _fresh_identity_element(state: SurfaceState, page: Page, node_id: str, old_ref: str) -> Element | None:
    """Resolve an old ref's logical target in the new page, never just the same positional AX index."""
    if SHORT_UIA_REF_RE.fullmatch(old_ref) and state.uia_ref_registry is not None:
        ref_surface, _short_node, identity = state.uia_ref_registry.resolve(old_ref)
        if ref_surface != state.id or identity is None:
            return None
        matches = [
            element for element in page.elements
            if uia_identity_matches(identity, page, element)
        ]
        unique = {element.node_id: element for element in matches}
        return next(iter(unique.values())) if len(unique) == 1 else None
    old = state.ref_history.get(old_ref)
    if old is not None:
        matches = identity_candidates(page, old)
        if len(matches) == 1:
            return matches[0]
        # AX sibling context can contain live display/readout text, so exact context is sometimes
        # brittle even when the visible control itself is unchanged. A unique role+label+tag match is
        # still strong identity; duplicates remain ambiguous and fail closed.
        relaxed = [
            element for element in (page.elements if page is not None else [])
            if element.node_id and element.role == old.role and element.text == old.text and element.tag == old.tag
            and (not (old.group or element.group) or element.group == old.group)
        ]
        unique = {element.node_id: element for element in relaxed}
        if len(unique) == 1:
            return next(iter(unique.values()))
        return None
    return _element_by_node(page).get(str(node_id or ""))


def desktop_fresh_ref(state: SurfaceState, page: Page, node_id: str, old_ref: str) -> str:
    element = _fresh_identity_element(state, page, node_id, old_ref)
    if element is None:
        return ""
    fresh = ref_for_element(state, element)
    return fresh if fresh != old_ref else ""


def compact_record_diff(record_diff: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(record_diff, dict):
        return record_diff
    counts = record_diff.get("counts")
    if isinstance(counts, dict) and record_diff.get("changed") is not True:
        counts = None
    elif isinstance(counts, dict):
        counts = {key: value for key, value in counts.items() if value or key == "total"}
    return _drop_empty({
        "changed": record_diff.get("changed"),
        "counts": counts,
        "truncated": record_diff.get("truncated") if record_diff.get("truncated") is True else None,
        "page_replaced": record_diff.get("page_replaced") if record_diff.get("page_replaced") is True else None,
    })


def compact_desktop_readback(readback: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(readback, dict):
        return {}
    return {key: value for key, value in readback.items() if value not in (None, "") and not (key == "enabled" and value is True)}


def _copy_desktop_document(out: dict[str, Any], post: dict[str, Any]) -> None:
    document = str(post.get("document") or "")
    if document:
        out["document"] = document
    if isinstance(post.get("document_edited"), bool):
        out["document_edited"] = post["document_edited"]


_DESKTOP_FILTER_WORDS = ("filter", "facet", "refine", "narrow", "show only", "search")


def _desktop_filter_context(item: dict[str, Any]) -> bool:
    """Whether a checked desktop checkbox sits in a group that is explicitly about filtering the view."""
    text = " ".join(str(item.get(key) or "") for key in ("field", "label")).casefold()
    return any(word in text for word in _DESKTOP_FILTER_WORDS)


def desktop_slim_view_state(view: Any, *, drop_form_switches: bool = False) -> dict[str, Any]:
    """Keep meaningful native view controls; suppress numeric calendar-grid noise and exact duplicates."""
    if not isinstance(view, dict):
        return {}
    out: dict[str, Any] = {}
    for section in ("filters", "controls", "active_filters", "active_sort"):
        items = view.get(section)
        if not isinstance(items, list):
            continue
        kept = []
        seen = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            label = str(item.get("label") or item.get("value") or "").strip()
            if not label or (len(label) <= 2 and label.isdigit()):
                continue
            if drop_form_switches and item.get("kind") == "filter" and not _desktop_filter_context(item):
                # A checked native switch or checkbox in a form (System Settings rows) is a setting, not a
                # view filter; its checked state already rides on the control handle, so repeating every
                # checked row here only grows the receipt.
                continue
            key = (section, str(item.get("ref") or ""), label, str(item.get("value") or ""), item.get("active"))
            if key in seen:
                continue
            seen.add(key)
            kept.append(item)
        if kept:
            out[section] = kept[:5]
    return out


def apply_desktop_view_state(out: dict[str, Any], adapter: str = "") -> None:
    slim = desktop_slim_view_state(out.get("view_state"), drop_form_switches=adapter == "ax")
    if slim:
        out["view_state"] = slim
    else:
        out.pop("view_state", None)


def _goal_mentions_detail(label: str, goal: str) -> bool:
    if not goal:
        return True
    label_text = canonical_label(label)
    goal_text = canonical_label(goal)
    if label_text and label_text in goal_text:
        return True
    synonyms = {
        "date": ("due", "day", "tomorrow", "today", "weekday"),
        "time": ("at ", "starting", "start", "am", "pm", "o clock"),
        "notes": ("note", "notes field", "comment"),
        "location": ("location", "place", "where"),
    }
    return any(word in goal_text for word in synonyms.get(label_text, ()))


def desktop_inline_detail_actions(state: SurfaceState, page: Page, focused: Element, goal: str = "") -> list[dict[str, Any]]:
    actions = []
    for element in page.elements:
        if element is focused or not element.collection_row or element.role not in {"textbox", "searchbox", "combobox"}:
            continue
        if element.value not in (None, "") or not element.enabled or element.readonly:
            continue
        label = re.sub(r"^add\s+", "", element.text.strip(), flags=re.IGNORECASE) or "detail"
        if not _goal_mentions_detail(label, goal):
            continue
        actions.append({"op": "type", "ref": ref_for_element(state, element), "text": f"<{label.lower()}>", "replace": True})
    return actions


DESKTOP_ROW_PROPERTY_TEXT = re.compile(r"\b(priority|flagged|flag|tags?)\b", re.IGNORECASE)


def desktop_row_property_batch(state: SurfaceState, page: Page, goal: str = "") -> dict[str, Any] | None:
    if not DESKTOP_ROW_PROPERTY_TEXT.search(goal or ""):
        return None
    candidates = [
        element for element in page.elements
        if element.collection_row and element.selected is True and element.role != "menuitem"
    ]
    if not candidates:
        return None
    if state.adapter == "ax":
        if len(candidates) != 1 or not candidates[0].enabled:
            return None
        if any(item.role == "menuitem" and item.in_viewport for item in page.elements):
            return None
    element = next((item for item in candidates if item.expanded is True), candidates[-1])
    return {
        "actions": [{"op": "context_menu", "ref": ref_for_element(state, element)}],
        "reason": ("Use select_option if the property appears." if state.adapter == "ax" else
                   "the goal mentions a row property; use the row context menu, then select_option on the matching submenu"),
    }


def _focused_inline_editor(page: Page) -> Element | None:
    return next((
        element for element in page.elements
        if element.focused and element.collection_row and element.enabled and not element.readonly
        and element.role in {"textbox", "searchbox"}
    ), None)


def desktop_inline_creation_batch(state: SurfaceState, page: Page, goal: str = "") -> dict[str, Any] | None:
    """Copyable multi-field example when a native row creation leaves a blank inline editor focused."""
    focused = _focused_inline_editor(page)
    if focused is None or focused.value not in (None, ""):
        return None
    actions = [{"op": "type", "ref": ref_for_element(state, focused), "text": "<new item title>", "replace": True}]
    details = desktop_inline_detail_actions(state, page, focused, goal)
    actions.extend(details)
    # Put submit on the final required field rather than a separate Return action. Agents often copy only
    # the type operations; this makes the copied batch self-committing while remaining ordinary GUI input.
    actions[-1]["submit"] = True
    out: dict[str, Any] = {"actions": actions}
    if len(actions) > 1 and goal:
        out["required_for_goal"] = True
        out["reason"] = "goal-mentioned inline detail fields are still empty; fill them in order and keep submit=true on the final type action to finish the row"
    if len(actions) > 2:
        out["omit_unneeded_type_steps"] = "remove type actions for details the goal does not mention; keep submit on the final field used"
    return out


def desktop_created_row_batch(state: SurfaceState, page: Page, record_diff: dict[str, Any] | None) -> dict[str, Any] | None:
    """Direct rename example when a creation command selects a new native collection row."""
    grew = any(
        isinstance(entry.get("row_count"), dict) and int(entry["row_count"].get("after") or 0) > int(entry["row_count"].get("before") or 0)
        for entry in ((record_diff or {}).get("entries") or [])
    )
    if not grew:
        return None
    candidates = [
        element for element in page.elements
        if element.selected is True and element.collection_row and element.text and element.role != "menuitem" and element.enabled and not element.readonly
    ]
    if not candidates:
        return None
    # Containers and their static text children are both often selected. The first is normally the row/cell;
    # the desktop adapter accepts either and performs the inline rename gesture.
    element = candidates[0]
    return {"actions": [{"op": "type", "ref": ref_for_element(state, element), "text": "<new item name>", "replace": True, "submit": True}]}


DESKTOP_DATETIME_TEXT = re.compile(r"\b\d{4}-\d{2}-\d{2}[ T]\d{1,2}:\d{2}\b")


def desktop_datetime_editor_open(page: Page) -> bool:
    """A native date/time editor is still visible after field submission."""
    for element in page.elements:
        if element.role not in {"textbox", "combobox", "spinbutton"}:
            continue
        if DESKTOP_DATETIME_TEXT.search(str(element.value or element.text or "")):
            return True
    return False


DESKTOP_EXPLICIT_COMMIT_LABELS = ("apply", "save", "done", "create", "add", "ok")


def desktop_explicit_commit_batch(state: SurfaceState, page: Page) -> dict[str, Any] | None:
    """Visible explicit commit control for a native editor, preferred over ambiguous Escape."""
    buttons = [
        element for element in page.elements
        if element.role == "button" and element.enabled and canonical_label(element.text) in DESKTOP_EXPLICIT_COMMIT_LABELS
    ]
    if not buttons:
        return None
    buttons.sort(key=lambda element: (DESKTOP_EXPLICIT_COMMIT_LABELS.index(canonical_label(element.text)), element.id))
    button = buttons[0]
    label = receipt_label(button.text, 30)
    return {
        "actions": [{"op": "click", "ref": ref_for_element(state, button)}],
        "reason": f"a date/time value changed but the editor is still open; click {label} to commit it when the required fields are filled",
    }


def desktop_datetime_editor_commit_batch(state: SurfaceState, page: Page, changes: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Commit a native date/time editor after a value edit while its fields remain visible."""
    if not desktop_datetime_editor_open(page):
        return None
    for item in changes:
        value_changes = item.get("changes") if isinstance(item, dict) else None
        if isinstance(value_changes, dict) and DESKTOP_DATETIME_TEXT.search(json.dumps(value_changes, default=str)):
            explicit = desktop_explicit_commit_batch(state, page)
            if explicit is not None:
                return explicit
            return {"actions": [{"op": "key", "chord": "Escape"}], "reason": "a date/time value changed but the editor is still open; press Escape to commit it"}
    return None


def desktop_datetime_editor_commit_evidence(data: dict[str, Any], page: Page) -> dict[str, Any] | None:
    """Commit evidence when the recommended Escape closes a native date/time editor."""
    if desktop_datetime_editor_open(page):
        return None
    normalized = data.get("normalized_action") or {}
    raw_actions = normalized.get("actions") if isinstance(normalized.get("actions"), list) else [normalized]
    escape = any(
        isinstance(action, dict) and action.get("op") == "key" and str(action.get("chord", "")).lower() in {"escape", "esc"}
        for action in raw_actions
    ) or any(
        isinstance(step, dict) and step.get("action") == "key" and str(step.get("chord", "")).lower() in {"escape", "esc"}
        for step in data.get("steps", [])
    )
    if not escape:
        return None
    values = []
    for entry in ((data.get("record_diff") or {}).get("entries") or []):
        if entry.get("type") != "element_removed":
            continue
        label = str(entry.get("label") or "")
        if DESKTOP_DATETIME_TEXT.search(label):
            values.append(receipt_label(label, 80))
    if not values:
        return None
    return {
        "status": "committed",
        "method": "Escape",
        "values": values[:3],
        "note": "the date/time editor closed after the commit key; do not reopen it just to verify",
    }


def desktop_uncommitted_submit_batch(data: dict[str, Any], page: Page) -> dict[str, Any] | None:
    """One extra commit when a requested submit leaves the same small native field focused."""
    normalized = data.get("normalized_action") or {}
    raw_actions = normalized.get("actions") if isinstance(normalized.get("actions"), list) else [normalized]
    if not any(isinstance(action, dict) and action.get("submit") is True for action in raw_actions):
        # Compact batch steps do not carry the whole normalized payload, but they do preserve whether a
        # text step requested submit; that is enough to detect the same uncommitted-editor state.
        raw_actions = [*raw_actions, *(step for step in data.get("steps", []) if isinstance(step, dict))]
    typed_submit = any(
        isinstance(action, dict) and action.get("op", action.get("action")) in {"type", "fill"} and action.get("submit") is True
        for action in raw_actions
    )
    if not typed_submit:
        return None
    if desktop_datetime_editor_open(page):
        return {"actions": [{"op": "key", "chord": "Escape"}], "reason": "requested submit updated a date/time editor that is still open; press Escape to commit it"}
    focused = next((element for element in page.elements if element.focused and element.role in {"textbox", "searchbox", "combobox", "spinbutton"}), None)
    if focused is None or focused.readonly or not focused.enabled or focused.collection_row or focused.value in (None, ""):
        return None
    if focused.tag == "AXTextArea" or (len(focused.abs_box) == 4 and focused.abs_box[2] >= 300 and focused.abs_box[3] >= 80):
        return None
    return {"actions": [{"op": "key", "chord": "ENTER"}], "reason": "requested submit left the field editing; press ENTER again to commit the enclosing editor"}


def desktop_calendar_apply_batch(state: SurfaceState, page: Page) -> dict[str, Any] | None:
    """Prefer Calendar's explicit Apply button over Escape, which can discard pending date/time edits."""
    if page.title.strip().casefold() != "calendar":
        return None
    apply_button = next(
        (element for element in page.elements
         if element.role == "button" and canonical_label(element.text) == "apply" and element.enabled),
        None,
    )
    if apply_button is None:
        return None
    return {
        "actions": [{"op": "click", "ref": ref_for_element(state, apply_button)}],
        "reason": "Calendar has unapplied event edits; click Apply to commit them (Escape can revert them)",
    }


def desktop_calendar_event_editor_open(page: Page) -> bool:
    """Whether Calendar's detailed event/reminder editor popover is open."""
    if page.title.strip().casefold() != "calendar":
        return False
    event = any(element.role == "radio" and element.text.strip().casefold() == "event" for element in page.elements)
    reminder = any(element.role == "radio" and element.text.strip().casefold() == "reminder" for element in page.elements)
    return event and reminder


def desktop_calendar_event_editor_commit_batch(page: Page, goal: str = "") -> dict[str, Any] | None:
    """Commit Calendar's detailed editor with Escape once goal-mentioned empty detail inputs are filled."""
    if not desktop_calendar_event_editor_open(page):
        return None
    goal_text = canonical_label(goal)
    if any(word in goal_text for word in ("location", "place", "where")):
        empty_location = any(
            element.role in {"textbox", "searchbox", "combobox"}
            and element.value in (None, "")
            and "location" in canonical_label(element.text)
            for element in page.elements
        )
        if empty_location:
            return None
    if "note" in goal_text and any("add notes" in canonical_label(element.text) for element in page.elements):
        return None
    return {
        "actions": [{"op": "key", "chord": "Escape"}],
        "reason": "the detailed Calendar event editor is still open; press Escape to commit it",
    }


def desktop_inline_commit_chord(element: Element, page: Page | None = None) -> str:
    if element.tag == "AXTextArea":
        return "CMD+ENTER"
    if (
        page is not None and page.title.strip().casefold() == "reminders" and element.collection_row
        and len(element.abs_box) == 4 and element.abs_box[2] >= 150
    ):
        return "CMD+ENTER"
    return "ENTER"


def desktop_inline_commit_batch(page: Page) -> dict[str, Any] | None:
    """Committing the focused row editor is the safest next step once it contains text."""
    focused = _focused_inline_editor(page)
    if focused is not None and focused.value not in (None, ""):
        return {"actions": [{"op": "key", "chord": desktop_inline_commit_chord(focused, page)}]}
    return None


def enrich_desktop_open_receipt(out: dict[str, Any], data: dict[str, Any], state: SurfaceState, page: Page) -> dict[str, Any]:
    """Make a desktop open receipt sufficient for immediate deterministic action in ordinary windows."""
    post = data.get("post_state") or {}
    _copy_desktop_document(out, post)
    form = data.get("form") if isinstance(data.get("form"), list) else []
    collection = data.get("collection") if isinstance(data.get("collection"), dict) else {}
    handles = desktop_handles(
        state, post, form, control_limit=20,
        exclude_handles={str(collection.get("handle") or collection.get("id") or "")},
    )
    if handles:
        out["handles"] = handles
    elif post:
        out.pop("handles", None)
    first = out.get("first_relevant_row") if isinstance(out.get("first_relevant_row"), dict) else {}
    collection_rows = ((out.get("collection") or {}).get("first_rows") or []) if isinstance(out.get("collection"), dict) else []
    if first and collection_rows and first.get("key") == collection_rows[0].get("key"):
        out.pop("first_relevant_row", None)
    apply_desktop_view_state(out, state.adapter)
    out.update(desktop_focus_and_selection(state, page))
    out["hint"] = DESKTOP_ACT_HINT
    return _drop_empty(out)


def enrich_desktop_act_receipt(out: dict[str, Any], data: dict[str, Any], state: SurfaceState, page: Page, goal: str = "") -> dict[str, Any]:
    """Add the state evidence desktop agents need, without changing the compact web receipt shape."""
    post = data.get("post_state") or {}
    _copy_desktop_document(out, post)
    if isinstance(data.get("document_renamed"), dict):
        out["document_renamed"] = data["document_renamed"]
        # A silent backing-document extension rename is almost always a conversion artifact the task
        # did not ask for. Offer the concrete first step back, not just advice: v2/v3 dev evidence
        # shows agents finish convert+save tasks without ever reconsidering the rename.
        renamed = data["document_renamed"]
        out["next_call"] = {
            "actions": [{"op": "menu", "path": ["File", "Save As…"]}],
            "reason": f"the document was silently renamed from {renamed.get('before')} to {renamed.get('after')}; the conversion task means the original document, so save it back at the original name",
            "then": f"type the original name {renamed.get('before')} in the save panel's name field and save; when macOS asks about the extension, choose the button that keeps the original extension",
            "skip_if": "the goal explicitly asks for the new name or extension",
        }
    form = data.get("form") if isinstance(data.get("form"), list) else []
    readback = compact_desktop_readback(data.get("readback"))
    action = data.get("normalized_action") if isinstance(data.get("normalized_action"), dict) else data.get("action")
    target = data.get("target") if isinstance(data.get("target"), dict) else {}
    if isinstance(action, dict) and action.get("op") == "type" and not readback.get("value"):
        target_element = next((item for item in page.elements if item.node_id == str(target.get("node_id") or "")), None)
        if target_element is not None and target_element.value in (None, "") and target_element.text:
            # Inline collection rename commits to the visible item label rather than an AX value. After a
            # verified type, that label is the authoritative committed text and prevents a needless OCR pass.
            readback["value"] = receipt_label(target_element.text, 100)
    if isinstance(action, dict) and action.get("op") == "type" and readback.get("value"):
        typed_text = str(action.get("text") or "")
        value = str(readback.get("value") or "")
        suffix = typed_text[len(value):] if value and typed_text.startswith(value) else ""
        if typed_text and value and typed_text != value and suffix.startswith(".") and 2 <= len(suffix) <= 6 and "/" not in suffix:
            # Save/export panels strip the format-owned extension out of typed input, so a verified type
            # leaves the bare stem in the field. Agents that compare against the goal's full filename read
            # this as a typing failure and undo correct input; tell them the stem is the correct end state.
            out["extension_note"] = (
                f"the panel owns the {suffix} extension: the field correctly holds the stem and the extension "
                "is re-added automatically when the panel commits; do not retype, undo, or correct it"
            )
    if readback:
        out["readback"] = readback
    fresh_target = desktop_fresh_ref(state, page, str(target.get("node_id") or ""), str(target.get("ref") or ""))
    if fresh_target:
        out["target_fresh_ref"] = fresh_target
    if data.get("surface_closed") is True:
        out["surface_closed"] = True
    if data.get("window_open") is False:
        out["window_open"] = False
    if data.get("window_changed") is True:
        out["window_changed"] = True
    if data.get("dialog"):
        dialog = data["dialog"]
        out["dialog"] = _drop_empty({"count": dialog.get("count"), "text": receipt_label(str(dialog.get("text") or ""), 100)})
    if data.get("new_alerts"):
        out["new_alerts"] = [receipt_label(str(text), 100) for text in data["new_alerts"][:3]]
    if data.get("opened"):
        out["opened"] = data["opened"]
        first = data["opened"][0]
        target = str(first.get("target") or first.get("app") or "")
        destination = {"window": target} if "::" in target else {"app": target}
        out["next_call"] = {"tool": "open", "arguments": {"destination": destination}, "reason": "the action opened this window; switch to it"}
    if data.get("paste_effect"):
        out["paste_effect"] = data["paste_effect"]
    if data.get("file_op"):
        out["file_op"] = data["file_op"]
    out.update(desktop_focus_and_selection(state, page))
    record_diff = data.get("record_diff")
    stashed_entries = getattr(state, "last_diff_entries", None)
    if isinstance(record_diff, dict) and "entries" not in record_diff and stashed_entries is not None:
        record_diff = {**record_diff, "entries": stashed_entries}
    changes = desktop_state_changes(state, page, record_diff)
    if changes:
        out["state_changes"] = changes
    commit_evidence = desktop_datetime_editor_commit_evidence(data, page)
    if commit_evidence:
        out["editor_commit"] = commit_evidence
    reported = {str(item.get("handle") or item.get("id")) for item in data.get("collections", [])[:3]}
    handles = desktop_handles(state, post, form, exclude_handles=reported)
    if handles:
        out["handles"] = handles
    elif post:
        out.pop("handles", None)
    apply_desktop_view_state(out, state.adapter)
    action = out.get("action")
    if isinstance(action, dict):
        out["action"] = action.get("op")
    if fresh_target:
        out.pop("target_ref", None)
    out.pop("dispatched", None)
    out.pop("detail", None)
    inline_batch = desktop_inline_creation_batch(state, page, goal)
    if inline_batch is None and data.get("creation_command") is True:
        inline_batch = desktop_created_row_batch(state, page, data.get("record_diff"))
    detail_actions = []
    focused_editor = _focused_inline_editor(page)
    if inline_batch is None and focused_editor is not None:
        detail_actions = desktop_inline_detail_actions(state, page, focused_editor, goal)
        if not detail_actions:
            inline_batch = desktop_inline_commit_batch(page) or desktop_row_property_batch(state, page, goal)
    if inline_batch is None:
        inline_batch = desktop_row_property_batch(state, page, goal)
    if inline_batch is None:
        inline_batch = desktop_calendar_apply_batch(state, page)
    if inline_batch is None:
        inline_batch = desktop_calendar_event_editor_commit_batch(page, goal)
    if inline_batch is None:
        inline_batch = desktop_inline_commit_batch(page)
    if inline_batch is None:
        inline_batch = desktop_datetime_editor_commit_batch(state, page, changes)
    if inline_batch is None:
        inline_batch = desktop_uncommitted_submit_batch(data, page)
    file_panel_batch = file_panel_next_call(page, goal)
    if file_panel_batch is None:
        rename_state = save_panel_rename_state(page)
        if rename_state is not None:
            commit_button, _name_field = rename_state
            commit_ref = ref_for_element(state, commit_button)
            if commit_ref:
                file_panel_batch = {
                    "actions": [{"op": "click", "ref": commit_ref}],
                    "reason": "the new name is already typed in the panel's name field; save panels stay open until their Save/Export button is clicked, so do not undo the correct typing",
                    "then": "if macOS asks which extension to use, choose the button matching the typed name",
                }
    if file_panel_batch is not None:
        # The copyable Go-to batch is the decision evidence in a file panel; full sidebar/column rows
        # only push it past the receipt budget, and v2 export attempts showed agents never reading it.
        if isinstance(out.get("collections"), list):
            compacted = []
            for collection in out["collections"]:
                if not isinstance(collection, dict):
                    continue
                compacted.append(_drop_empty({
                    "handle": collection.get("handle") or collection.get("id"),
                    "name": collection.get("name") or collection.get("label"),
                    "total": collection.get("total"),
                }))
            out["collections"] = compacted[:4]
        out["next_call"] = file_panel_batch
        out["hint"] = DESKTOP_ACT_HINT
        return _compact_ax_action_guidance(out, state.adapter)
    if detail_actions and inline_batch and inline_batch.get("actions") and all(
        isinstance(action, dict) and action.get("op") == "key" and str(action.get("chord", "")).upper() in {"ENTER", "CMD+ENTER"}
        for action in inline_batch["actions"]
    ):
        finish_action = dict(inline_batch["actions"][-1])
        inline_batch = {"actions": [*detail_actions, finish_action]}
        if goal:
            inline_batch["required_for_goal"] = True
            inline_batch["reason"] = "goal-mentioned inline detail fields are still empty; fill them before finishing the row"
        if len(detail_actions) > 1:
            inline_batch["omit_unneeded_type_steps"] = "remove type actions for details the goal does not mention"
        detail_actions = []
    if inline_batch:
        # Inline creation/editing receipts are decision points: the focused editor and copyable next batch
        # are the evidence. Row-count and sidebar-selection repetition only buries that batch and invites
        # confirmation screenshots.
        out.pop("collections", None)
        out.pop("selected", None)
        control_refs = {str(item.get("ref") or "") for item in ((out.get("handles") or {}).get("controls") or [])}
        if control_refs and isinstance(out.get("state_changes"), list):
            out["state_changes"] = [
                item for item in out["state_changes"]
                if not (item.get("type") == "element_added" and str(item.get("ref") or "") in control_refs)
            ]
            if not out["state_changes"]:
                out.pop("state_changes", None)
        out["next_call"] = inline_batch
        if detail_actions:
            out["optional_detail_steps"] = {"actions": detail_actions, "before_final_enter": True}
    out["hint"] = DESKTOP_ACT_HINT
    return _compact_ax_action_guidance(out, state.adapter)


def _slim_recovery_control(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    return _drop_empty({
        "ref": item.get("ref"),
        "role": item.get("role"),
        "label": receipt_label(str(item.get("label") or item.get("text") or ""), 72),
        "parent": receipt_label(str(item.get("parent") or ""), 72),
        "value": receipt_label(str(item.get("value") or ""), 80),
        "kind": item.get("kind"),
    })


def compact_desktop_error(error: dict[str, Any], *, uia: bool = False) -> dict[str, Any]:
    """One actionable desktop error copy; static operation schemas and duplicate reasons stay out."""
    out = {
        "code": error.get("code"),
        "detail": receipt_label(str(error.get("detail") or ""), 240),
    }
    if error.get("reason") not in (None, "", out["detail"]):
        out["reason"] = receipt_label(str(error.get("reason")), 160)
    recovery = error.get("recovery") if isinstance(error.get("recovery"), dict) else {}
    slim_recovery = _drop_empty({
        "action": recovery.get("action"),
        "dispatched": recovery.get("dispatched"),
        "pre_dispatch": recovery.get("pre_dispatch"),
        "outcome": recovery.get("outcome"),
        "repeated_failure": recovery.get("repeated_failure"),
        "failure_count": recovery.get("failure_count"),
        "next_call": recovery.get("next_call"),
    })
    if uia:
        slim_recovery.update(_drop_empty({
            "replacement_surface": recovery.get("replacement_surface"),
        }))
        surfaces = recovery.get("surfaces")
        if isinstance(surfaces, list) and surfaces:
            slim_recovery["surfaces"] = [
                _drop_empty({key: item.get(key) for key in ("id", "adapter", "kind", "title", "url")})
                for item in surfaces if isinstance(item, dict)
            ]
    for source_key in ("alternatives", "candidates"):
        items = recovery.get(source_key) or error.get(source_key)
        if isinstance(items, list) and items:
            slim_items = [item for item in (_slim_recovery_control(item) for item in items[:3]) if item]
            if slim_items:
                slim_recovery[source_key] = slim_items
    if slim_recovery:
        out["recovery"] = slim_recovery
    if uia:
        corrected = error.get("corrected_call") or recovery.get("corrected_call")
        if corrected:
            out["corrected_call"] = corrected
    if error.get("next_call"):
        out["next_call"] = error["next_call"]
    return _drop_empty(out)


def _compact_desktop_batch_step(step: dict[str, Any], *, uia: bool = False) -> dict[str, Any]:
    out = {
        "index": step.get("index"),
        "status": step.get("status"),
        "action": step.get("action"),
        "surface_closed": step.get("surface_closed") if step.get("surface_closed") is True else None,
    }
    readback = compact_desktop_readback(step.get("readback"))
    if readback:
        out["readback"] = readback
    for key in ("opened", "paste_effect", "file_op", "wait_timeout", "wait_matched"):
        if step.get(key):
            out[key] = step[key]
    error = step.get("error")
    if isinstance(error, dict):
        out["error"] = compact_desktop_error(error, uia=uia)
    return _drop_empty(out)


def compact_desktop_batch_receipt(data: dict[str, Any], state: SurfaceState, page: Page, post: dict[str, Any], goal: str = "") -> dict[str, Any]:
    """Compact native batch outcome while preserving every fact needed to continue without re-observation."""
    form = data.get("form") if isinstance(data.get("form"), list) else []
    record_diff = data.get("record_diff")
    compact_steps = [_compact_desktop_batch_step(step, uia=state.adapter == "uia") for step in data.get("steps", [])]
    simple_steps = all(set(step) <= {"index", "status", "action"} and step.get("status") == "settled" for step in compact_steps)
    out: dict[str, Any] = {"status": data.get("status")}
    if compact_steps and simple_steps:
        out["steps_completed"] = len(compact_steps)
    else:
        out["steps"] = compact_steps
    out["record_diff"] = compact_record_diff(record_diff)
    for key in ("stopped_at", "diff_complete", "final_extraction_error", "form", "interpreted_as"):
        if data.get(key) not in (None, "", [], {}):
            out[key] = data[key]
    readback = compact_desktop_readback(data.get("readback"))
    if readback:
        out["readback"] = readback
    if any(step.get("surface_closed") is True for step in data.get("steps", [])):
        out["surface_closed"] = True
    out.update(desktop_focus_and_selection(state, page))
    if state.adapter == "ax" and isinstance(record_diff, dict) and "entries" not in record_diff:
        stashed_entries = getattr(state, "last_diff_entries", None)
        if stashed_entries is not None:
            record_diff = {**record_diff, "entries": stashed_entries}
    changes = desktop_state_changes(state, page, record_diff)
    if changes:
        out["state_changes"] = changes
        out.pop("record_diff", None)
    commit_evidence = desktop_datetime_editor_commit_evidence(data, page)
    if commit_evidence:
        out["editor_commit"] = commit_evidence
    reported = {str(item.get("handle") or item.get("id")) for item in data.get("collections", [])[:3]}
    handles = desktop_handles(state, post, form, exclude_handles=reported)
    if handles:
        out["handles"] = handles
    apply_desktop_view_state(out, state.adapter)
    inline_batch = (desktop_inline_creation_batch(state, page, goal) or desktop_calendar_apply_batch(state, page)
                    or desktop_calendar_event_editor_commit_batch(page, goal)
                    or desktop_inline_commit_batch(page)
                    or desktop_datetime_editor_commit_batch(state, page, changes) or desktop_uncommitted_submit_batch(data, page))
    if (
        inline_batch is None and state.adapter == "ax" and data.get("status") == "completed"
        and data.get("stopped_at") is None and data.get("diff_complete") is not False
        and not data.get("final_extraction_error") and compact_steps
        and all(step.get("status") == "settled" and not step.get("error")
                and not step.get("opened") and not step.get("surface_closed") for step in compact_steps)
        and compact_steps[-1].get("action") != "context_menu"
    ):
        # A selected row exposes the same property menu after a batch as after a single
        # action. Offer that existing route only after a known successful batch; pending
        # editor commits above and partial/unknown outcomes must keep their own guidance.
        inline_batch = desktop_row_property_batch(state, page, goal)
    if inline_batch:
        out["next_call"] = inline_batch
    out["hint"] = DESKTOP_ACT_HINT
    return _compact_ax_action_guidance(out, state.adapter)
