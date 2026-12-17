"""Compact public receipts for successful open/act calls."""

from __future__ import annotations

from typing import Any, Iterable

from grounder.records import Collection
from grounder_tool.server.semantic import canonical_label


def _present(value: Any) -> bool:
    return value is not None and value != "" and value != [] and value != {}


def _drop_empty(data: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in data.items() if _present(value)}


def receipt_label(label: str, limit: int) -> str:
    text = " ".join(label.split())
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
        out["actions"] = [{key: item.get(key) for key in ("ref", "label") if item.get(key)} for item in actions[:2]]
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
    first = data.get("first_relevant_row")
    if first:
        out["first_relevant_row"] = _slim_first_row(first)
    for key in ("interpreted_as", "candidates", "suggested_action", "matched_destination", "form"):
        if data.get(key) not in (None, "", [], {}):
            out[key] = data[key]
    if data.get("filter_results"):
        out["filter_results"] = [_slim_filter_result(item) for item in data["filter_results"]]
    if data.get("requested_predicates"):
        failed = [item for item in data["requested_predicates"] if item.get("satisfied") is False]
        if failed:
            out["failed_predicates"] = failed[:3]
    return _drop_empty(out)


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
    if not changes and data.get("record_diff", {}).get("changed"):
        changes.append("records changed")
    return changes or [data.get("change_hint") or "no visible change observed"]


def compact_act_receipt(data: dict[str, Any], desktop: bool = False) -> dict[str, Any]:
    """Keep action outcome, change summary and handles needed for the next step."""
    target = data.get("target") or {}
    verification = data.get("verification")
    out = {
        "status": data.get("status"),
        "action": data.get("normalized_action") or data.get("action"),
        "dispatched": data.get("dispatched"),
        "url": data.get("url"),
        "title": data.get("title"),
        "changed": _act_changes(data),
        "target_ref": target.get("ref"),
        "collections": [item for item in (slim_collection(collection) for collection in data.get("collections", [])[:3]) if item],
        "detail": "compact",
    }
    for key in ("interpreted_as", "resolution", "form", "selected", "missing", "clipboard", "surface_switch", "no_progress", "confirmed"):
        if data.get(key) not in (None, "", [], {}):
            out[key] = data[key]
    if data.get("text") is not None:
        # read_text exists to return exactly this; dropping it in compaction left agents blind and
        # pushed them back onto screenshot-and-clipboard gymnastics.
        out["text"] = data["text"]
    if data.get("verified") is not None:
        out["verified"] = data["verified"]
        if data.get("context"):
            out["evidence"] = data["context"]
        if data["verified"]:
            out["readback"] = "content verified by control readback; no verification screenshot needed"
    if verification:
        out["verification"] = {
            key: verification.get(key) for key in ("ok", "status", "reason", "observed") if verification.get(key) not in (None, "", {}, [])
        }
    if data.get("field_receipts"):
        out["field_receipts"] = [
            {key: item.get(key) for key in ("field", "ok", "value", "error") if item.get(key) not in (None, "", {}, [])}
            for item in data["field_receipts"][:4]
        ]
    post = data.get("post_state") or {}
    if post:
        reported = {str(item.get("handle") or item.get("id")) for item in data.get("collections", [])[:3]}
        if desktop:
            # Form controls already carry ref+label+value; repeating them in handles.controls is pure resubmission cost.
            form_refs = {str(item.get("ref")) for item in data.get("form") or [] if isinstance(item, dict)}
            controls = [item for item in post.get("controls", []) if str(item.get("ref")) not in form_refs][:4]
        else:
            controls = post.get("controls", [])[:4]
        out["handles"] = _drop_empty({
            "collections": [
                slimmed for item in post.get("collections", [])
                if str(item.get("handle") or item.get("id")) not in reported
                for slimmed in [slim_collection(item)]
                if slimmed
            ][:3],
            "navigation": post.get("navigation", [])[:4],
            "controls": controls,
        })
        view = dict(post.get("view_state") or {})
        if post.get("active_filters") or post.get("active_sort"):
            view.update({"active_filters": post.get("active_filters", [])[:3], "active_sort": post.get("active_sort", [])[:3]})
        if view:
            out["view_state"] = view
        if post.get("canonical"):
            out["canonical"] = post["canonical"]
    return _drop_empty(out)
