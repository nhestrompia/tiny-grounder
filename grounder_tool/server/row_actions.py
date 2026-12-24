"""Interpret row-scoped and verb-shaped control targeting before action validation."""

from __future__ import annotations

import difflib
import re
from typing import Any

from grounder.records import Collection, Element, Page, Row
from grounder_tool.server.actions import ACTION_KEYS
from grounder_tool.server.control_ops import control_descriptor
from grounder_tool.server.errors import ServerError
from grounder_tool.server.inputs import resolve_collection_name
from grounder_tool.server.refs import SurfaceState, ref_for_element
from grounder_tool.server.semantic import canonical_label

ROW_REF_RE = re.compile(r"^(?P<collection>.+?)_row_?(?P<row>\d+)(?::(?P<label>[A-Za-z0-9_ .-]+))?$", re.I)
# `row-12` (positional keys) and `Sound@20` (macOS label@position keys); element refs always carry ':'.
BARE_ROW_KEY_RE = re.compile(r"^(?:row[_-]?\d+|[^:\s][^:]*@\d+)$", re.I)
CLICKABLE_ROLES = {"button", "link", "checkbox", "radio", "switch", "option", "menuitem", "tab"}
CONTROL_LABEL_KEYS = ("control_label", "control", "button", "label", "target")


def control_words(value: Any) -> str:
    text = re.sub(r"[_-]+", " ", str(value or "")).strip()
    text = re.sub(r"^(btn|button|link|control)\s+", "", canonical_label(text))
    return canonical_label(text)


def action_needs_row_resolution(action: dict[str, Any]) -> bool:
    op = str(action.get("op") or action.get("type") or "").casefold()
    if op and op not in ACTION_KEYS:
        return True
    if action.get("row") not in (None, ""):
        return True
    for key in ("ref", "product_ref", "row_ref"):
        if ROW_REF_RE.fullmatch(str(action.get(key) or "")):
            return True
        # Bare row keys are what find/read_rows display, so agents naturally echo them as refs;
        # they are row-shaped even without a collection prefix.
        if BARE_ROW_KEY_RE.fullmatch(str(action.get(key) or "")):
            return True
    return False


def _row_ref_parts(action: dict[str, Any]) -> tuple[str, int | None, str]:
    for key in ("ref", "product_ref", "row_ref"):
        match = ROW_REF_RE.fullmatch(str(action.get(key) or ""))
        if match:
            row = int(match.group("row"))
            return match.group("collection"), row, str(match.group("label") or "")
    return str(action.get("collection") or ""), None, ""


def _target_label(action: dict[str, Any], suffix: str) -> str:
    for key in CONTROL_LABEL_KEYS:
        if action.get(key) not in (None, ""):
            return control_words(action[key])
    if suffix:
        return control_words(suffix)
    return control_words(action.get("op") or action.get("type"))


def _control_payload(state: SurfaceState, element: Element) -> dict[str, Any]:
    ref = ref_for_element(state, element)
    payload = control_descriptor(element, ref)
    payload["context"] = element.context
    payload["act_call"] = {"tool": "act", "arguments": {"action": {"op": "click", "ref": ref}}}
    return payload


def _row_controls(page: Page, row: Row) -> list[Element]:
    by_id = {element.id: element for element in page.elements}
    ids = list(row.actions)
    ids.extend(cell.ref for cell in row.cells if cell.ref is not None)
    controls = []
    for element_id in dict.fromkeys(ids):
        element = by_id.get(element_id)
        if element is not None and element.node_id and element.role in CLICKABLE_ROLES:
            controls.append(element)
    return controls


def _score_control(target: str, element: Element, collection_hint: str = "") -> float:
    label = control_words(element.text)
    context = canonical_label(f"{element.context} {element.group}")
    if not target:
        return 50.0
    score = difflib.SequenceMatcher(None, target, label).ratio() * 55.0
    target_tokens = set(target.split())
    label_tokens = set(label.split())
    if target == label:
        score = 100.0
    elif target_tokens and target_tokens <= label_tokens:
        score = max(score, 86.0)
    elif label_tokens and label_tokens <= target_tokens:
        score = max(score, 75.0)
    elif target in label or label in target:
        score = max(score, 66.0)
    hint = canonical_label(collection_hint)
    if hint and hint in f"{label} {context}":
        score += 6.0
    return score


def _best_control(target: str, controls: list[Element], collection_hint: str = "") -> tuple[Element | None, list[tuple[float, Element]]]:
    ranked = sorted(
        ((_score_control(target, element, collection_hint), element) for element in controls),
        key=lambda item: item[0],
        reverse=True,
    )
    if not ranked or ranked[0][0] < 55.0:
        return None, ranked
    best = ranked[0][0]
    winners = [element for score, element in ranked if score == best]
    if len(winners) != 1:
        return None, ranked
    return winners[0], ranked


def _recovery_controls(state: SurfaceState, ranked: list[tuple[float, Element]], limit: int = 4) -> list[dict[str, Any]]:
    return [{**_control_payload(state, element), "score": round(score, 2)} for score, element in ranked[:limit]]


def _control_error(code: str, detail: str, state: SurfaceState, ranked: list[tuple[float, Element]], row_info: dict[str, Any] | None = None) -> ServerError:
    controls = _recovery_controls(state, ranked)
    return ServerError(code, detail, {
        **({"row": row_info} if row_info else {}),
        "controls": controls,
        "available_controls": controls,
        "corrected_call": controls[0]["act_call"] if controls else None,
        "dispatched": False,
        "action": "copy one control act_call with the intended row/control",
    })


def _row_target(page: Page, state: SurfaceState, collection_name: str, row_number: int | None) -> tuple[Collection, Row]:
    collection_id, _match = resolve_collection_name(page, collection_name, state)
    collection = next((item for item in page.collections if item.id == collection_id), None)
    if collection is None:
        raise ServerError("unknown_collection", f"unknown collection {collection_name!r}")
    if row_number is None or row_number < 1 or row_number > len(collection.rows):
        raise ServerError("invalid_argument", f"row {row_number!r} is outside visible rows 1-{len(collection.rows)}", {
            "collection": collection_name,
            "rows_visible": len(collection.rows),
            "dispatched": False,
        })
    return collection, collection.rows[row_number - 1]


def _page_controls(page: Page) -> list[Element]:
    return [
        element for element in page.elements
        if element.node_id and element.role in CLICKABLE_ROLES and element.enabled is not False
    ]


def _bare_row_key_target(page: Page, key: str, state: SurfaceState | None = None, collection_name: str = "") -> tuple[Collection, Row]:
    """Resolve a bare displayed row key (row-253) to its row. Keys are unique within one
    collection; across collections the match must be unique or the shorthand is honestly ambiguous.
    An explicit collection= narrows the search, as the ambiguity error tells the caller to do."""
    matches = [
        (collection, row)
        for collection in page.collections
        for row in collection.rows
        if row.key == key
    ]
    if len(matches) > 1 and collection_name:
        try:
            collection_id, _match = resolve_collection_name(page, collection_name, state)
        except ServerError:
            collection_id = None
        scoped = [(collection, row) for collection, row in matches if collection.id == collection_id]
        if len(scoped) == 1:
            matches = scoped
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ServerError("unknown_row", f"no visible row has key {key!r}; capture a fresh snapshot or use find first", {"dispatched": False})
    names = sorted({collection.label or collection.id for collection, _row in matches})
    raise ServerError("ambiguous_row", f"row key {key!r} matches rows in multiple collections: {', '.join(names)}; pass collection= to disambiguate", {
        "dispatched": False,
        "collections": [collection.id for collection, _row in matches],
    })


# Ops that name sibling tools rather than actions. Agents write {"op": "find"} / {"op": "snapshot"}
# inside act batches constantly; treating the tool name as a control label manufactures a pointless
# ambiguity sweep plus a page-sized recovery dump, when the answer is one sentence.
TOOL_NAME_OPS = {"open", "snapshot", "find", "read_rows", "done", "surfaces", "navigate", "observe", "query", "wait_for", "ocr", "run"}


def resolve_row_scoped_action(action: dict[str, Any], page: Page, state: SurfaceState) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Rewrite one row/verb-shaped request to a canonical click at a live control ref."""
    op_name = str(action.get("op") or action.get("type") or "").casefold()
    if op_name in TOOL_NAME_OPS:
        detail = (
            "read steps (snapshot/find) are allowed only as the last step of a batch"
            if op_name in {"snapshot", "find"} and state.adapter == "uia"
            else f"{op_name!r} is a separate tool, not an act operation; call the {op_name} tool directly between act calls"
        )
        raise ServerError(
            "invalid_argument",
            detail,
            {"dispatched": False},
        )
    bare_key = next(
        (str(action.get(field)) for field in ("ref", "product_ref", "row_ref")
         if BARE_ROW_KEY_RE.fullmatch(str(action.get(field) or ""))),
        "",
    )
    collection_name, embedded_row, suffix = _row_ref_parts(action)
    row_value = action.get("row", embedded_row)
    try:
        row_number = int(row_value) if row_value not in (None, "") else None
    except (TypeError, ValueError) as exc:
        raise ServerError("invalid_argument", "row must be a 1-based visible row integer", {"dispatched": False}) from exc
    collection_name = str(action.get("collection") or collection_name or "")
    target = _target_label(action, suffix)
    row: Row | None = None
    collection: Collection | None = None
    if bare_key:
        collection, row = _bare_row_key_target(page, bare_key, state, collection_name)
        controls = _row_controls(page, row)
        row_number = collection.rows.index(row) + 1
        scope_detail = f"row {bare_key!r} of {collection.label or collection.id!r}"
    elif row_number is not None:
        collection, row = _row_target(page, state, collection_name, row_number)
        controls = _row_controls(page, row)
        scope_detail = f"row {row_number} of {collection_name!r}"
    else:
        controls = _page_controls(page)
        scope_detail = "the current page"
    best, ranked = _best_control(target, controls, collection_name)
    op = str(action.get("op") or action.get("type") or "click").casefold()
    if best is None and row is not None and op in {"", "click", "select", "context_menu", "double_click"}:
        # Clicking a row means the row itself, not a control inside it: file rows, service entries and
        # their kin carry no inner buttons. Fall back to the row's own backing element — the same
        # target _row_backed_ref treats as a row click for multi-select chaining.
        by_id = {element.id: element for element in page.elements}
        backing = next(
            (by_id[element_id] for element_id in row.actions
             if element_id in by_id and by_id[element_id].node_id),
            None,
        )
        if backing is not None:
            best = backing
    if best is None:
        code = "ambiguous_control" if ranked and ranked[0][0] >= 55.0 else "unknown_control"
        label = target or "a control"
        row_info = {"collection": collection.id, "row": row_number, "row_key": row.key, "handle": collection_name} if row is not None and collection is not None else None
        raise _control_error(code, f"no unambiguous control for {label!r} in {scope_detail}", state, ranked, row_info)
    ref = ref_for_element(state, best)
    rewritten = {"op": op if op in {"select", "context_menu", "double_click"} else "click", "ref": ref}
    if action.get("surface") is not None:
        rewritten["surface"] = action["surface"]
    note = {
        "field": "action",
        "given": action,
        "interpreted_as": {"op": "click", "ref": ref, "label": best.text},
        "reason": "row-scoped control reference" if row is not None else "verb-shaped control operation",
    }
    if row is not None:
        note["row"] = {"collection": collection.id if collection else collection_name, "row": row_number, "row_key": row.key}
    return rewritten, [note]
