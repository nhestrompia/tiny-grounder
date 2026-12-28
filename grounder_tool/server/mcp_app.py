"""MCP stdio binding for the revisioned tiny-grounder server.

    tiny-grounder                             # headless web adapter
    tiny-grounder --storage-state state.json  # pre-authenticated browser context

Every tool returns one compact JSON envelope as text: `{surface,revision,kind,data,next?}` on success
or `{surface,revision,error:{code,detail,recovery?}}` on failure. The server does not return parallel
structured content and prose copies of the same payload. Windows UIA tools may place control/OCR
lists in a second plain-text content block, with pointers in the JSON envelope.
"""

from __future__ import annotations

import argparse
import copy
import dataclasses
import inspect
import json
import logging
import os
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from contextvars import copy_context
from typing import Annotated, Any

from pydantic import Field
from mcp import types

from grounder_tool.server.bench import BenchRecorder
from grounder_tool.server.binder import GoalContext, binder_from_spec
from grounder_tool.server import compat_v1 as compat_v1_ops
from grounder_tool.server.adapter import AdapterError, DesktopAdapter
from grounder_tool.server.completion import normalise_done
from grounder_tool.server.core import ACT_PHASE_TIMING, GrounderCore, Safety
from grounder_tool.server.errors import DONE_ARGUMENT_CONFLICT, ServerError
from grounder_tool.server.relevance_oracle import RelevanceOracle
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.static_population import DEFAULT_POPULATION_TIME_BUDGET_SECONDS
from grounder_tool.server.traverse import (
    DEFAULT_TRAVERSE_MAX_PAGES,
    DEFAULT_TRAVERSE_ROW_LIMIT,
)
from grounder_tool.server.web import WebAdapter
from grounder_tool.server.visual import ImageToolResult
from grounder_tool.server.uia_serialization import default_operations_description
from grounder_tool.server.uia_text_blocks import compact_uia_text_blocks

INSTRUCTIONS = (
    "Start with snapshot. Prefer visible links over guessed URLs. "
    "Use view={'sort':{'field':'Price','direction':'desc'},'filters':[...]} for view state; if no control fits, edit a filter URL on the page, never invent one. "
    "Receipts are current: use first_rows, refs, fields, view state and next; re-snapshot only for stale refs/missing data. "
    "find(text) greps controls, navigation and rows; prefer next_call. act accepts one or up to 16 batched actions. "
    "Use read_rows for rows or one read-only SELECT. If all rows are needed and coverage is incomplete, rerun with scope='traverse'. "
    "Ranked retrieval: sort='-price' plus limit; ranked/limited reads use native site sort, else traverse. Plain reads stay visible. "
    "Operations omit default actions. read_rows detail=\"full\" adds diagnostics. "
    "Asked to show/open/view a page, report or list? Displaying it IS the result: finish as a navigation outcome with no data. Asked for values? Return them. Add no unrequested sort or filter. "
    "Finish with the done tool (the host may prefix its name) using result={\"answered\": value}; tags completed, blocked, not_found; navigation outcomes pass check=true."
)

_OMITTED = object()
DESKTOP_SHARED_INSTRUCTIONS = (
    "Native desktop apps, not web pages. Call context(goal=<task goal>), then open({'app':'exact name'}); never pass a URL. Use only current desktop refs from receipts/snapshot. Receipts are current and readback.value is authoritative: never snapshot/screenshot/OCR to confirm or relocate a ref already returned. Batch dependent act steps (1-16) on one surface. Typing focuses its target; replace=true selects existing text, so do not pre-click/select-all; replace=false appends in document text areas. After Add/New or a focused transient editor, batch ref-less type {'op':'type','text':'name'}. Fill only next_call placeholders the goal needs. "
    "Inline rename/edit by typing the item ref with submit=true; never click+Enter first. Preserve exact text/punctuation; if readback.value matches, stop. Commit single-line fields with Enter; never use Enter to exit multi-line notes—use the commit/details control or owning row. Never click blank space to exit. Commit editors/dialogs before done. Title fields edit existing items; use Add/New or menus to create. Open exact listed window targets; use exact menu paths when no reliable control ref exists. open({'app':'exact name'}) switches apps; one batch cannot mix surfaces. Screenshot only for visual layout/errors. Advertised drag/click_at coordinates require a fresh full-window screenshot; click_at only clicks. "
)
MACOS_DESKTOP_INSTRUCTIONS = DESKTOP_SHARED_INSTRUCTIONS + "\n" + (
    "macOS AX refs look ax-<app>:r<revision>:<node>; shortcuts use CMD. Use key amount for repeats. open names only an application or window target, never a file path or document. For row properties use context_menu on the row, then select_option on the submenu ref with values=[\"exact option\"]. In file panels use the receipt's next_call: normally CMD+SHIFT+G, then ref-less type the complete path with submit=true. document=backing file; Cmd+S is enough. Format > Make Plain Text renames to .txt; restore a required .rtf name afterward. Copy/paste across apps with CMD+C/CMD+V; never retype copied content. Finish with done."
)
WINDOWS_DESKTOP_INSTRUCTIONS = DESKTOP_SHARED_INSTRUCTIONS + "\n" + (
    "Windows UIA refs look uia-h<handle>:r<revision>:<node>; shortcuts use CTRL/ALT, not CMD. OCR, context_menu, adjust and select_option are not available. Use select for SelectionItem controls. Copy/paste across apps with CTRL+C/CTRL+V; never retype copied content. Finish with done."
)
# Keep the established import name for the primary desktop platform.
DESKTOP_INSTRUCTIONS = MACOS_DESKTOP_INSTRUCTIONS

DONE_DESCRIPTION = "Finish with result tagged exactly once: {'answered': value}, {'completed': true}, {'blocked': reason}, or {'not_found': reason}. Set check=true to self-check once."
DONE_COMPAT_DESCRIPTION = "Finish with tagged result. Legacy answer/schema are accepted only for compatibility; non-null answer and result must not conflict."
ACTION_DESCRIPTION = (
    "Run action as one op object or actions as a batch of 1-16; batches stop at the first failure or target change. "
    "Single {\"op\":\"click\",\"ref\":\"R\"}; batch [{\"op\":\"click\",\"ref\":\"R\"},{\"op\":\"key\",\"chord\":\"ENTER\"}]."
)
DESKTOP_ACTION_DESCRIPTION = (
    "Run one action or 1-16 steps. Stop on failure. Typing focuses its target. replace=true selects all. "
    'actions=[{"op":"type","ref":"R","text":"x","replace":true},{"op":"key","chord":"CMD+S"}]. '
    "Use actions alone for a batch. Optional last step: snapshot, find(text), screenshot or ocr."
)
MACOS_DESKTOP_ACTION_DESCRIPTION = DESKTOP_ACTION_DESCRIPTION
MIXED_ACTION_DESCRIPTION = (
    "1-16 ops on one surface. "
    "fill/back/hover are web-only; context_menu/adjust/expand/menu/click_at/drag are desktop-only when advertised. "
    "Stop on failure or target change. Desktop may end with snapshot, find(text), screenshot or ocr."
)
# Windows UIA advertises select_option itself, so it is not web-only in a mixed Windows session.
WINDOWS_MIXED_ACTION_DESCRIPTION = MIXED_ACTION_DESCRIPTION

SNAPSHOT_DESCRIPTION = "Capture initial/stale/missing state; open/act receipts are current."
DESKTOP_SNAPSHOT_DESCRIPTION = "Capture missing/stale state after open; open/act receipts are current."
MIXED_SNAPSHOT_DESCRIPTION = "Capture initial/stale/missing state on the active web or desktop surface; open/act receipts are current."
SCREENSHOT_DESCRIPTION = "Capture a web viewport or desktop window as an image; ref crops one element. Example: screenshot(ref='web-1:r2:n5')"
DESKTOP_SCREENSHOT_DESCRIPTION = "Capture image for visual layout/errors; act receipts carry state. ref crops one element."
MIXED_SCREENSHOT_DESCRIPTION = "Capture a web viewport or desktop window; ref crops one element. Full desktop window reads can authorize gated coordinates."
OPEN_DESCRIPTION = "Open a URL/app/window/path; prefer visible paths over guessed URLs. Optional view applies sort/filter."
READ_ROWS_DESCRIPTION = "Read/filter/sort/aggregate rows or one read-only SELECT. Resume bounded scope='traverse' scans with coverage_guidance.next_call. row_links expose detail hrefs/next_call."
RUN_DESCRIPTION = "Run sandboxed async JS with open/snapshot/rows/fetchRows/lookupRows/checkpoint/timeLeft, fill-only act and read-only evaluate. lookupRows('Orders',{scope:'traverse',linked:'item'}) uses the read_rows linked scan, including cursor/coverage."
MACOS_DESKTOP_OPEN_DESCRIPTION = "Open one native app or listed App::window target by exact name; never a URL, file path or document. Example: open({'app':'TextEdit'})"
WINDOWS_DESKTOP_OPEN_DESCRIPTION = "Open one native app by exact name, a listed window/surface target, or {'document': path}; never a URL."
MIXED_OPEN_DESCRIPTION = "Open a web URL/visible path or desktop {'app':'exact name'}/App::window target. view is web-only; desktop targets are never URLs."
WINDOWS_MIXED_OPEN_DESCRIPTION = "Open a web URL/visible path, desktop {'app':'exact name'}/uia-* target, or {'document': path}. view is web-only; desktop targets are never URLs."
DESKTOP_READ_ROWS_DESCRIPTION = "Read/filter/sort/aggregate native table rows or one read-only SELECT; scope='traverse' continues incomplete native row coverage."
MIXED_READ_ROWS_DESCRIPTION = "Read/filter/sort/aggregate rows or one read-only SELECT. Web scope/row_links use pages/detail hrefs; desktop reads use native collections."
MIXED_RUN_DESCRIPTION = "Web only. " + RUN_DESCRIPTION
OCR_DESCRIPTION = "Read macOS desktop text lines with native OCR. Boxes/centers use click_at screen-point coordinates; full-window reads carry the same policy-gated coordinate authority. Example: ocr(ref='ax-app:r2:n5')"

# Windows keeps the text measured in the windows-mcp A/B runs (r79-r85); main's shared desktop
# text still lists OCR, context_menu, adjust and select_option as unavailable on Windows.
WINDOWS_DESKTOP_INSTRUCTIONS = (
    "Native desktop windows, not web pages. Start with snapshot; act on elements by ref, never coordinates. "
    'UIA JSON then lines: ref role "label"; OCR: "text" @x,y. '
    "Batch up to 16 related actions in one act call; batch stops at failure. "
    "Completed act receipts include the resulting state; trust them, and screenshot only when a target has no UIA ref. "
    "Typing needs no ref when the target has no element: type without ref types into whatever has focus — "
    "grids, canvases, cell editors — and one type op enters the whole text, never per-character key chords. "
    "When extraction misses grids or canvases, ocr reads visible text as lines with click-ready centers, far cheaper than screenshot guessing loops. "
    "Multi-select files: select_files with the file names selects them all in one op. "
    "new_folder creates and names a folder in one composite op — never build it from keystrokes. "
    "In file save/open dialogs type the path straight into the filename field — subpaths like outgoing\\final\\name.txt or a full path — and submit; never navigate folder trees level by level. "
    "read_text and replace_text are act ops, not tools: read_text reads editor content and reports ends_with_newline/line_count — a saved text file must keep its final newline; replace_text rewrites exact text incl. line breaks. "
    "Multi-line type on a ref requires explicit replace:true (overwrite) or replace:false (insert); omitting it is an error, never a silent wipe. "
    "For counts/aggregates use read_rows aggregate or SELECT, never full row reads. "
    "Finish with the done tool using result={\"answered\": value} or {\"completed\": true}; tags blocked, not_found."
)
WINDOWS_DESKTOP_ACTION_DESCRIPTION = (
    "One step: action={\"op\":\"click\",\"ref\":\"R\"}; batch: actions=[...] (1-16), never both; stops on failure. "
    "Observed reports current state. Verified confirms an effect. Use select for rows. "
    "End a batch with {\"op\":\"snapshot\"}, {\"op\":\"find\",\"text\":\"…\"}, {\"op\":\"screenshot\"} or {\"op\":\"ocr\"} to read in one call. "
    "Menus in one op: {\"op\":\"context_menu\",\"ref\":\"R\",\"path\":[\"New\",\"Key\"]} or {\"op\":\"menu\",\"path\":[\"Edit\",\"New\",\"Key\"]}; batch a ref-less type after it to name the new item. "
    "Key {\"op\":\"key\",\"chord\":\"CTRL+S\"} saves; prefer key chords over menus. "
    "Wait in act after the step: {\"wait\":1} (seconds, max 5) or {\"wait\":\"Save\"} until shown. "
    "read_text reads editors; replace_text rewrites exact text; omit replace. "
    "type without ref types into whatever has focus (grids, canvases) — one op for the text. "
    "Batched row clicks multi-select (ctrl+click). "
    "select_files selects; move_files/copy_files transfer. "
    "new_folder(name) creates and names a folder in one op. "
    "rename(ref,name): select, F2, type and verify in one op. "
    "Comboboxes: select_option on the combo ref with values=[\"exact option\"] opens, picks and commits in one op — never click the combo and hunt the popup item. "
    "set_checked on a checkbox ref sets or clears it directly regardless of current state. "
    f"Absent booleans are false; absent operations use defaults: {default_operations_description()}."
)
WINDOWS_DESKTOP_READ_ROWS_DESCRIPTION = (
    "Read/filter/sort/aggregate rows or one read-only SELECT. For counts/sums/any aggregate question go straight "
    "to sql or measures+where - a full row listing costs hundreds of tokens per hundred rows and is never needed "
    "to count. scope='traverse' scans within budget."
)


class UnavailableDesktopAdapter(DesktopAdapter):
    """Capability-shaped placeholder that lets the server start when the OS desktop backend is missing."""

    platform_unavailable = True

    def __init__(self, name: str, capabilities: dict[str, bool], capability_notes: dict[str, str], detail: str):
        self.name = name
        self.capabilities = dict(capabilities)
        self.capability_notes = dict(capability_notes)
        self.detail = detail

    def _fail(self) -> None:
        raise AdapterError("desktop_unavailable", self.detail, pre_dispatch=True)

    def surfaces(self):
        return []

    def snapshot(self, surface):
        self._fail()

    def act(self, surface, action, node_id=None):
        self._fail()

    def open_target(self, kind, target, disposition="current"):
        self._fail()

    def crop_bounds(self, surface, node_id):
        self._fail()


def desktop_platform_name(core: GrounderCore) -> str | None:
    """Return the single live desktop adapter platform used to choose model-facing text."""
    desktop_names = [adapter.name for adapter in core.adapters.values() if isinstance(adapter, DesktopAdapter)]
    if "ax" in desktop_names:
        return "macos"
    if "uia" in desktop_names:
        return "windows"
    return "desktop" if desktop_names else None


def has_web_adapter(core: GrounderCore) -> bool:
    return any(not isinstance(adapter, DesktopAdapter) and getattr(adapter, "capabilities", {}).get("open_url") for adapter in core.adapters.values())


def desktop_instructions_for(platform: str | None) -> str:
    if platform == "windows":
        return WINDOWS_DESKTOP_INSTRUCTIONS
    return MACOS_DESKTOP_INSTRUCTIONS


MIXED_WEB_INSTRUCTIONS = (
    "Web: Start with snapshot and prefer visible links over guessed URLs. Receipts are current: use first_rows, refs, fields, view state and next; re-snapshot only for stale refs or missing data. "
    "find(text) greps controls, navigation and rows; prefer next_call. Use read_rows for rows or one read-only SELECT. For all rows use scope='traverse' and resume with coverage_guidance.next_call. Ranked retrieval uses sort plus limit. "
    "Display-only goals finish as navigation outcomes; otherwise finish with done using result={\"answered\": value}."
)
MIXED_MACOS_DESKTOP_INSTRUCTIONS = (
    "macOS desktop: open({'app':'exact name'}) or an exact listed window target, never a URL, file path or document. Receipts are current and readback.value is authoritative; never re-snapshot or OCR to confirm a returned ref. "
    "Batch 1-16 dependent act steps on one surface. Typing focuses its target; replace=true selects existing text. After Add/New use ref-less type. Inline rename by typing the item ref with submit=true; commit editors/dialogs before done. "
    "Use CMD shortcuts and key amount for repeats. File panels follow next_call, normally CMD+SHIFT+G then the complete path. For row properties use context_menu then select_option. Copy/paste across apps with CMD+C/CMD+V; never retype copied content. Finish with done."
)
MIXED_WINDOWS_DESKTOP_INSTRUCTIONS = (
    "Windows desktop: open({'app':'exact name'}), a listed uia window/surface target, or {'document': path}; never a URL. Receipts are current and readback.value is authoritative. "
    "Batch 1-16 dependent act steps on one surface. Typing focuses its target; replace=true selects existing text. Use CTRL/ALT, not CMD. adjust is unavailable; use select for SelectionItem controls. "
    "Copy/paste across apps with CTRL+C/CTRL+V; never retype copied content. Commit editors/dialogs and finish with done."
)


def mixed_instructions_for(platform: str | None) -> str:
    windows = platform == "windows"
    desktop_ref = "uia-h<handle>:r<revision>:<node>" if windows else "ax-<app>:r<revision>:<node>"
    web_only_ops = "fill/back/hover"
    routing = (
        "Platform routing: refs choose their surface and one batch cannot mix surfaces; web refs look web-1:r2:n5, desktop refs look "
        f"{desktop_ref}. For other calls pass platform='web' or platform='desktop'; else one active or last open/act/snapshot surface wins, then the default platform. "
        f"{web_only_ops}, open.view, read_rows.linked and run are web-only; context_menu/adjust/expand/menu/click_at/drag/OCR are desktop-only where advertised.\n"
    )
    desktop = MIXED_WINDOWS_DESKTOP_INSTRUCTIONS if windows else MIXED_MACOS_DESKTOP_INSTRUCTIONS
    return routing + MIXED_WEB_INSTRUCTIONS + "\n" + desktop


PLATFORM_SCHEMA = {
    "type": "string",
    "enum": ["web", "desktop"],
}
DEFAULT_PLATFORM_SCHEMA = {
    "type": "string",
    "enum": ["web", "desktop"],
    "description": "session default for ambiguous calls",
}

ACTION_OPERATIONS = [
    "click", "context_menu", "adjust", "type", "fill", "select_option", "set_checked", "select", "expand", "menu", "focus",
    "key", "back", "scroll", "click_at", "hover", "drag", "replace_text", "read_text", "rename", "new_folder", "select_files",
    "move_files", "copy_files",
]
ACTION_PROPERTIES = {
    "op": {"type": "string", "enum": ACTION_OPERATIONS},
    "ref": {"type": "string"},
    "text": {"type": "string"},
    "replace": {"type": "boolean"},
    "submit": {"type": "boolean"},
    "fields": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "name": {"type": "string"},
                "text": {"type": "string"},
                "value": {},
            },
        },
    },
    "values": {"type": "array", "items": {"type": "string"}},
    "checked": {"type": "boolean"},
    "amount": {"type": "integer"},
    "value": {"type": "number"},
    "row": {"type": "integer"},
    "column": {"type": "integer"},
    "expanded": {"type": "boolean"},
    "path": {"type": "array", "items": {"type": "string"}},
    "chord": {"type": "string"},
    "name": {"type": "string"},
    "names": {"type": "array", "items": {"type": "string"}},
    "destination": {"type": "string"},
    "find": {"type": "string"},
    "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
    "pages": {"type": "number"},
    "x": {"type": "number"},
    "y": {"type": "number"},
    "to_ref": {"type": "string"},
    "to_x": {"type": "number"},
    "to_y": {"type": "number"},
}
ACTION_OPERATION_PROPERTIES = {
    "click": {"ref"}, "context_menu": {"ref"}, "adjust": {"ref", "amount", "value"}, "type": {"ref", "text", "replace", "submit"}, "fill": {"fields"},
    "select_option": {"ref", "values"}, "set_checked": {"ref", "checked"}, "select": {"ref"},
    "expand": {"ref", "expanded"}, "menu": {"path"}, "context_menu": {"ref", "path"}, "focus": {"ref"}, "key": {"ref", "chord"},
    "back": set(), "scroll": {"ref", "direction", "pages"}, "click_at": {"x", "y"}, "hover": {"ref"}, "drag": {"ref", "to_ref", "x", "y", "to_x", "to_y"},
    "replace_text": {"ref", "find", "text"},
    "read_text": {"ref"},
    "rename": {"ref", "name"},
    "new_folder": {"name"},
    "select_files": {"names"},
    "move_files": {"names", "destination"},
    "copy_files": {"names", "destination"},
}


def action_object_schema(operations: list[str]) -> dict[str, Any]:
    """Build the advertised single-op object using scalar OpenAPI-compatible schema types."""
    op: dict[str, Any] = {"type": "string"}
    if operations:
        op["enum"] = operations
    properties = {"op": op}
    needed = set().union(*(ACTION_OPERATION_PROPERTIES.get(op_name, set()) for op_name in operations)) if operations else set()
    properties.update({key: copy.deepcopy(ACTION_PROPERTIES[key]) for key in ACTION_PROPERTIES if key != "op" and key in needed})
    return {"type": "object", "properties": properties, "required": ["op"]}


def adapter_action_schema(operations: list[str], *, uia_grid: bool = False) -> dict[str, Any]:
    schema = action_object_schema(operations)
    if uia_grid and "type" in operations:
        schema["properties"]["row"] = copy.deepcopy(ACTION_PROPERTIES["row"])
        schema["properties"]["column"] = copy.deepcopy(ACTION_PROPERTIES["column"])
    return schema


def done_result_schema() -> dict[str, Any]:
    """Advertise the optional tagged keys accepted by the strict done validator."""
    return {
        "type": "object",
        "description": "Tagged outcome: answered, completed, blocked, or not_found.",
        "properties": {
            "answered": {"description": "final answer value"},
            "completed": {"type": "boolean"},
            "blocked": {"type": "string"},
            "not_found": {"type": "string"},
        },
    }

_ACT_TOOL_LEVEL_KEYS = {"action", "actions", "detail"}


def forgive_act_shape(arguments: dict[str, Any]) -> dict[str, Any]:
    """Repack malformed act arguments into the canonical action/actions shape.

    Agents routinely send one bare op at the top level ({"op": "click", "ref": ...}) or wrap a
    batch in the singular key. fastmcp drops unknown keys during validation, so without this the
    payload never reaches the handler and the attempt pays a full round-trip plus error tokens."""
    if not isinstance(arguments, dict):
        return arguments
    fixed = dict(arguments)
    action = fixed.get("action")
    if action is not None and fixed.get("actions") is None and isinstance(action, list):
        # singular key carrying a batch: agents conflate the two documented shapes
        fixed["actions"] = action
        fixed["action"] = None
        return fixed
    if fixed.get("action") is None and fixed.get("actions") is None:
        bare = {key: value for key, value in fixed.items() if key not in _ACT_TOOL_LEVEL_KEYS}
        if "op" in bare or "wait" in bare:
            detail = fixed.get("detail")
            fixed = {"action": bare, "actions": None}
            if detail is not None:
                fixed["detail"] = detail
    return fixed


def act_shape_error(detail: str) -> ServerError:
    """Build the no-dispatch recovery for malformed action/actions tool input."""
    click = {"op": "click", "ref": "<ref from snapshot>"}
    return ServerError(
        "invalid_argument",
        detail,
        {
            "action": "pass exactly one of action or actions",
            "dispatched": False,
            "retry": {
                "single": {"tool": "act", "arguments": {"action": dict(click)}},
                "batch": {"tool": "act", "arguments": {"actions": [dict(click)]}},
            },
        },
    )


MAX_READ_SECONDS = 20.0
# A blocking UIA/COM provider call cannot be killed once running; this cap keeps one stuck call from
# hanging the whole session. Ordinary extractions/actions finish in well under a second, read_rows caps
# itself at MAX_READ_SECONDS, and even a full 16-action batch should stay far below this budget.
TOOL_CALL_TIMEOUT_SECONDS = 45.0

CHECK_KEYS = ("url_contains", "url_regex", "text_contains", "text_not_contains", "text_regex")


def dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _format_tool_result(text: Any) -> Any:
    """Keep JSON as the first block and append UIA line data as a plain-text block."""
    if not isinstance(text, str):
        return text
    try:
        envelope = json.loads(text)
    except json.JSONDecodeError:
        return text
    if not isinstance(envelope, dict):
        return text
    compacted, plain_text = compact_uia_text_blocks(envelope)
    if plain_text is None:
        return text
    return [
        types.TextContent(type="text", text=dumps(compacted)),
        types.TextContent(type="text", text=plain_text),
    ]


def report_read_budget_cap(result: str, requested: float, effective: float) -> str:
    """Expose a boundary cap in the same interpreted_as channel used for other argument normalization."""
    if not isinstance(requested, (int, float)) or isinstance(requested, bool) or requested <= effective:
        return result
    try:
        payload = json.loads(result)
    except (TypeError, json.JSONDecodeError):
        return result
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return result
    note = {
        "field": "population_time_budget_seconds",
        "given": requested,
        "interpreted_as": effective,
        "reason": f"one read is capped at {effective:g} seconds; continue the returned cursor",
    }
    notes = data.get("interpreted_as") if isinstance(data.get("interpreted_as"), list) else []
    if note not in notes:
        data["interpreted_as"] = [note, *notes]
    return dumps(payload)


def compact_input_schema(schema: dict[str, Any], *, root: bool = False) -> dict[str, Any]:
    """Remove schema metadata that does not change valid model calls."""
    if isinstance(schema, list):
        return [compact_input_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key in {"title", "default", "additionalProperties"}:
            continue
        if key == "anyOf" and isinstance(value, list):
            options = [compact_input_schema(item) for item in value if item != {"type": "null"}]
            merged = {k: v for k, v in schema.items() if k not in {"anyOf", "title"}}
            if len(options) == 1:
                merged.update(options[0])
            # Multi-type unions cannot be represented in OpenAPI 3.0 protobuf schemas. Advertise the
            # shared metadata without a type constraint; the server remains permissive and validates semantics.
            return compact_input_schema(merged)
        if key in {"oneOf", "allOf"}:
            continue
        out[key] = compact_input_schema(value)
    if not root and out.get("type") == "object" and not out.get("properties"):
        # OpenAPI protobuf translators treat a bare object as an empty schema in inconsistent ways.
        # Leave permissive free-form values untyped instead.
        out.pop("type", None)
        if out.get("properties") == {}:
            out.pop("properties", None)
    return out


def legacy_answer_value(answer: Any, schema: dict[str, Any] | None = None) -> Any:
    """Accept the stringified JSON some MCP hosts substitute for an object-valued legacy answer."""
    if not isinstance(answer, str) or not isinstance(schema, dict) or schema.get("type") not in {"object", "array"}:
        return answer
    text = answer.strip()
    if not text.startswith(("{", "[")):
        return answer
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return answer
    return parsed if isinstance(parsed, (dict, list)) else answer


def build_mcp(
    core: GrounderCore,
    *,
    recorder: BenchRecorder | None = None,
    default_done_schema: dict[str, Any] | None = None,
    compat_v1: bool = False,
    profile: str = "full",
    context_enabled: bool = False,
    startup_open: dict[str, Any] | None = None,
    pool: ThreadPoolExecutor | None = None,
    instructions: str | None = None,
    action_description: str | None = None,
    snapshot_description: str | None = None,
    screenshot_description: str | None = None,
    phase_meta: bool = False,
):
    from mcp.server.fastmcp import FastMCP, Image

    web_enabled = has_web_adapter(core)
    desktop_platform = getattr(core, "desktop_platform", None) or desktop_platform_name(core)
    desktop_enabled = bool(getattr(core, "desktop_expected", desktop_platform is not None))
    mixed = web_enabled and desktop_enabled

    if desktop_platform == "windows":
        desktop_open_description = WINDOWS_DESKTOP_OPEN_DESCRIPTION
        mixed_open_description = WINDOWS_MIXED_OPEN_DESCRIPTION
        desktop_action_description = WINDOWS_DESKTOP_ACTION_DESCRIPTION
    else:
        desktop_open_description = MACOS_DESKTOP_OPEN_DESCRIPTION
        mixed_open_description = MIXED_OPEN_DESCRIPTION
        desktop_action_description = DESKTOP_ACTION_DESCRIPTION

    if instructions is None:
        instructions = mixed_instructions_for(desktop_platform) if mixed else desktop_instructions_for(desktop_platform) if desktop_enabled else INSTRUCTIONS
    if action_description is None:
        action_description = (WINDOWS_MIXED_ACTION_DESCRIPTION if desktop_platform == "windows" else MIXED_ACTION_DESCRIPTION) if mixed else desktop_action_description if desktop_enabled else ACTION_DESCRIPTION
    if snapshot_description is None:
        snapshot_description = MIXED_SNAPSHOT_DESCRIPTION if mixed else DESKTOP_SNAPSHOT_DESCRIPTION if desktop_enabled else SNAPSHOT_DESCRIPTION
    if screenshot_description is None:
        screenshot_description = MIXED_SCREENSHOT_DESCRIPTION if mixed else DESKTOP_SCREENSHOT_DESCRIPTION if desktop_enabled else SCREENSHOT_DESCRIPTION
    if not web_enabled:
        open_description = desktop_open_description
        read_rows_description = WINDOWS_DESKTOP_READ_ROWS_DESCRIPTION if desktop_platform == "windows" else DESKTOP_READ_ROWS_DESCRIPTION
        run_description = RUN_DESCRIPTION
    elif mixed:
        open_description = mixed_open_description
        read_rows_description = MIXED_READ_ROWS_DESCRIPTION
        run_description = MIXED_RUN_DESCRIPTION
    else:
        open_description = OPEN_DESCRIPTION
        read_rows_description = READ_ROWS_DESCRIPTION
        run_description = RUN_DESCRIPTION

    all_desktop = bool(core.adapters) and all(isinstance(adapter, DesktopAdapter) for adapter in core.adapters.values())
    mcp = FastMCP("tiny-grounder", instructions=instructions)

    def com_initializer() -> None:
        # Replacement workers must look exactly like the original one for COM-backed desktop adapters:
        # pythoncom apartments are per-thread, and an uninitialized fresh worker cannot talk to UIA.
        # The apartment must be multithreaded: in an STA every COM object is bound to its creating
        # thread, so one abandoned modal-opening Invoke marshaled into that thread wedges every later
        # UIA call process-wide — including the recovery worker. In the MTA, cross-thread use of the
        # same objects executes on the calling thread instead of marshaling, so a blocked call only
        # strands its own disposable thread.
        try:
            import pythoncom

            pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
        except Exception:
            pass

    def new_worker() -> ThreadPoolExecutor:
        return ThreadPoolExecutor(max_workers=1, initializer=com_initializer)

    if pool is None:
        pool = new_worker()
    worker_pool = {"executor": pool}

    def timeout_payload(timeout: float) -> str:
        return dumps({
            "surface": "",
            "revision": 0,
            "error": {
                "code": "timeout",
                "detail": (
                    f"the tool call exceeded {timeout:.0f}s and was abandoned; it may or may not have been "
                    "applied, so snapshot fresh state before retrying anything"
                ),
            },
        })

    def submit_guarded(execute, *, timeout: float | None = None):
        """Run one call on the single worker with a hard session-safety cap.

        The worker thread cannot be killed when a provider call blocks, so an expired call is abandoned
        and the pool replaced: later calls run on a fresh worker instead of queueing behind the stuck one.
        """
        if timeout is None:
            timeout = TOOL_CALL_TIMEOUT_SECONDS
        if phase_meta:
            future = worker_pool["executor"].submit(copy_context().run, execute)
        else:
            future = worker_pool["executor"].submit(execute)
        try:
            return future.result(timeout=timeout)
        except FutureTimeoutError:
            future.cancel()
            stale = worker_pool["executor"]
            worker_pool["executor"] = new_worker()
            try:
                stale.shutdown(wait=False)
            except Exception:
                pass
            # The abandoned worker may stay blocked inside a COM provider call forever, and every proxy
            # it created belongs to its apartment. Adapters must drop those cached objects or the fresh
            # worker would marshal into the dead apartment and block on the very next call.
            adapters = getattr(core, "adapters", None) or {}
            for adapter in adapters.values() if isinstance(adapters, dict) else ():
                reset = getattr(adapter, "reset_thread_state", None)
                if reset is None:
                    continue
                try:
                    reset()
                except Exception:
                    pass
            return timeout_payload(timeout)

    surface_tool_names = {"surfaces", "open", "snapshot", "find", "act", "read_rows", "run", "observe", "query", "wait_for", "ocr"}

    def consume_startup_error(tool_name: str) -> dict[str, Any] | None:
        if startup_open is None or tool_name not in surface_tool_names or startup_open.get("reported"):
            return None
        future = startup_open.get("future")
        if future is None or not future.done():
            return None
        startup_open["reported"] = True
        try:
            opened = future.result()
        except Exception as exc:
            return {"code": "startup_open_failed", "detail": f"{type(exc).__name__}: {exc}"}
        if "error" not in opened:
            return None
        error = dict(opened["error"])
        return {"code": "startup_open_failed", "detail": f"could not open --start-url: {error.get('code')}: {error.get('detail')}", "source_error": error}

    def run(fn, *args, _tool_name: str = "", **kwargs):
        def execute() -> Any:
            value = fn(*args, **kwargs)
            if isinstance(value, ImageToolResult):
                startup_error = consume_startup_error(_tool_name)
                if startup_error is None:
                    return value
                payload = json.loads(value.text)
                if isinstance(payload, dict):
                    payload["startup_error"] = startup_error
                    return ImageToolResult(dumps(payload), value.data, value.mime_type)
                return value
            text = dumps(value)
            startup_error = consume_startup_error(_tool_name)
            if startup_error is None:
                return text
            payload = json.loads(text)
            if isinstance(payload, dict):
                payload["startup_error"] = startup_error
                return dumps(payload)
            return text

        return submit_guarded(execute)

    def invoke(name: str, fn, args: dict[str, Any], *fn_args, **fn_kwargs):
        operation = lambda: run(fn, *fn_args, _tool_name=name, **fn_kwargs)
        result = operation() if recorder is None else recorder.invoke(name, operation, args)
        return _format_tool_result(result)

    def context(
        goal: str | None = None,
        output_schema: dict[str, Any] | None = None,
        current_date: str | None = None,
        clear: bool = False,
        default_platform: str | None = None,
    ) -> str:
        args = {"goal": goal, "output_schema": output_schema, "current_date": current_date, "clear": clear, "default_platform": default_platform}
        return invoke("context", core.context, args, goal, output_schema, current_date, clear, default_platform)

    def surfaces() -> str:
        return invoke("surfaces", core.surfaces, {})

    def open_(target: Any, disposition: str = "current") -> str:
        return invoke("open", compat_v1_ops.open_target, {"target": target, "disposition": disposition}, core, target, disposition)

    if web_enabled:
        def snapshot_(surface: str | None = None, text: str | None = None, root: str | None = None, budget: int = 500, platform: str | None = None) -> str:
            args = {"surface": surface, "text": text, "root": root, "budget": budget, "platform": platform}
            return invoke("snapshot", core.snapshot, args, surface, text, root, budget, platform)
    else:
        # Desktop-only servers leave budget unset so the platform default applies (1000 on Windows UIA).
        def snapshot_(surface: str | None = None, text: str | None = None, root: str | None = None, budget: int | None = None, platform: str | None = None) -> str:
            args = {"surface": surface, "text": text, "root": root, "platform": platform}
            if budget is not None:
                args["budget"] = budget
            return invoke("snapshot", core.snapshot, args, surface, text, root, budget, platform)

    def open_destination(destination: Any, view: dict[str, Any] | None = None, detail: str = "compact", platform: str | None = None) -> str:
        args = {"destination": destination, "view": view, "detail": detail, "platform": platform}
        return invoke("open", core.open, args, destination, view, "current", "standard", detail, platform)

    def find_text(text: str, surface: str | None = None, k: int = 8, subgoal: str | None = None, platform: str | None = None) -> str:
        args = {"text": text, "surface": surface, "k": k, "subgoal": subgoal, "platform": platform}
        return invoke("find", core.find_text, args, text, surface, k, subgoal, platform)

    def act_inferred_ref(
        action: dict[str, Any] | list[dict[str, Any]] | None = None,
        actions: list[dict[str, Any]] | None = None,
        detail: str = "compact",
        platform: str | None = None,
    ) -> Any:
        args = {"action": action, "actions": actions, "detail": detail, "platform": platform}
        if action is not None and actions is not None:
            if isinstance(action, dict) and isinstance(actions, list):
                merged = actions if actions and actions[0] == action else [action, *actions]
                resolved_adapter = (core._batch_read_adapter(merged) if platform is None
                                    else core._batch_read_adapter(merged, platform=platform))
            else:
                merged = []
                resolved_adapter = None
            # Some clients send the write in action and only its readback in actions.
            # On AX accept that unambiguous pair, never two competing write lists.
            # The normal batch preflight still validates the read before dispatch.
            ax_readback = (
                resolved_adapter == "ax" and len(merged) == 2 and len(actions) == 1
                and isinstance(merged[1], dict)
                and merged[1].get("op") in ("snapshot", "find", "screenshot", "ocr")
            )
            if resolved_adapter == "uia" or ax_readback:
                if len(merged) > 16:
                    error = act_shape_error("combined action list must contain at most 16 steps")
                    return invoke("act", core._error_envelope, args, "", error, tool="act", arguments=args)
                effective = merged
            else:
                error = act_shape_error("pass either action or actions, not both")
                return invoke("act", core._error_envelope, args, "", error, tool="act", arguments=args)
        else:
            effective = actions if actions is not None else action
        if action is None and actions is None:
            error = act_shape_error("pass one action object or an actions batch")
            return invoke("act", core._error_envelope, args, "", error, tool="act", arguments=args)
        def act_with_image(action_value: Any, detail_value: str, platform_value: str | None):
            out = core.act(action_value, detail_value, platform_value)
            image_payload = out.pop("_then_image_payload", None) if isinstance(out, dict) else None
            if isinstance(image_payload, dict) and isinstance(image_payload.get("data"), bytes):
                return ImageToolResult(dumps(out), image_payload["data"], str(image_payload.get("mime_type") or "image/png"))
            return out

        result = invoke("act", act_with_image, args, effective, detail, platform)
        if isinstance(result, ImageToolResult):
            formatted = _format_tool_result(result.text)
            blocks = formatted if isinstance(formatted, list) else [types.TextContent(type="text", text=str(formatted))]
            return [*blocks, Image(data=result.data, format=result.mime_type.removeprefix("image/"))]
        return result

    def screenshot(surface: str | None = None, ref: str | None = None, max_side: int = 1024, platform: str | None = None):
        args = {"surface": surface, "ref": ref, "max_side": max_side, "platform": platform}

        def capture():
            out = core.screenshot_image(surface, ref, max_side, platform)
            if isinstance(out, tuple) and len(out) == 3:
                envelope, image, mime_type = out
                return ImageToolResult(dumps(envelope), image, mime_type)
            return dumps(out)

        def capture_guarded():
            return submit_guarded(capture)

        operation = capture_guarded
        result = operation() if recorder is None else recorder.invoke("screenshot", operation, args)
        if isinstance(result, ImageToolResult):
            return (result.text, Image(data=result.data, format=result.mime_type.removeprefix("image/")))
        return result

    def ocr(surface: str | None = None, ref: str | None = None, platform: str | None = None) -> str:
        args = {"surface": surface, "ref": ref, "platform": platform}
        return invoke("ocr", core.ocr, args, surface, ref, platform)

    def read_rows(
        collection: str,
        surface: str | None = None,
        columns: list[str] | str | None = None,
        where: list[Any] | dict[str, Any] | str | None = None,
        group_by: list[str] | str | None = None,
        measures: list[Any] | dict[str, Any] | str | None = None,
        sort: list[Any] | dict[str, Any] | str | None = None,
        limit: int | None = None,
        scope: str | None = None,
        cursor: str | None = None,
        max_pages: int | None = None,
        sql: str | None = None,
        subgoal: str | None = None,
        population_time_budget_seconds: float = DEFAULT_POPULATION_TIME_BUDGET_SECONDS,
        detail: str = "compact",
        linked: str | None = None,
        platform: str | None = None,
    ) -> str:
        # One read must not hold the conversation for minutes; a longer scan continues from the returned cursor.
        requested_population_budget = population_time_budget_seconds
        population_time_budget_seconds = min(population_time_budget_seconds, MAX_READ_SECONDS)
        args = {
            "collection": collection, "surface": surface, "columns": columns, "where": where,
            "group_by": group_by, "measures": measures, "sort": sort, "limit": limit,
            "scope": scope, "cursor": cursor, "max_pages": max_pages, "sql": sql, "subgoal": subgoal,
            "population_time_budget_seconds": population_time_budget_seconds, "detail": detail, "linked": linked, "platform": platform,
        }
        return report_read_budget_cap(
            invoke(
                "read_rows", core.read_rows, args, collection, surface, columns, where, group_by,
                measures, sort, limit, scope, cursor, max_pages, sql, subgoal, population_time_budget_seconds, detail, linked, platform,
            ),
            requested_population_budget,
            population_time_budget_seconds,
        )

    def observe(
        surface: str,
        goal: str = "",
        view: str = "auto",
        root: str | None = None,
        budget: int = 400,
        next: str | None = None,
    ) -> str:
        args = {"surface": surface, "goal": goal, "view": view, "root": root, "budget": budget, "next": next}
        return invoke("observe", core.observe, args, surface, goal, view, root, budget, next)

    def find(surface: str, subgoal: str, root: str | None = None, k: int = 5) -> str:
        args = {"surface": surface, "subgoal": subgoal, "root": root, "k": k}
        return invoke("find", core.find, args, surface, subgoal, root, k)

    def act(surface: str, revision: int, action: dict[str, Any]) -> str:
        args = {"surface": surface, "revision": revision, "action": action}
        return invoke("act", compat_v1_ops.act_action, args, core, surface, revision, action)

    def wait_for(surface: str, predicate: dict[str, Any], timeout_ms: int = 3000) -> str:
        args = {"surface": surface, "predicate": predicate, "timeout_ms": timeout_ms}
        return invoke("wait_for", core.wait_for, args, surface, predicate, timeout_ms)

    def query(
        surface: str,
        collection: str,
        columns: list[str] | None = None,
        where: list[Any] | None = None,
        group_by: list[str] | None = None,
        measures: list[Any] | None = None,
        sort: list[Any] | None = None,
        limit: int | None = None,
        scope: str = "visible",
        cursor: str | None = None,
        max_pages: int = DEFAULT_TRAVERSE_MAX_PAGES,
    ) -> str:
        args = {
            "surface": surface,
            "collection": collection,
            "columns": columns,
            "where": where,
            "group_by": group_by,
            "measures": measures,
            "sort": sort,
            "limit": limit,
            "scope": scope,
            "cursor": cursor,
            "max_pages": max_pages,
        }
        return invoke(
            "query", core.query, args, surface, collection, columns, where, group_by, measures,
            sort, limit, scope, cursor, max_pages,
        )

    def run_code(script: str) -> str:
        args = {"script": script}
        return invoke("run", core.run, args, script)

    def finish_done(result: Any, answer: Any = _OMITTED, schema: dict[str, Any] | None = None, check: bool = False) -> str:
        effective_schema = schema if schema is not None else default_done_schema
        answer_supplied = answer is not _OMITTED
        answer_value = legacy_answer_value(answer, effective_schema) if answer_supplied else None
        answer_terminal = {"answered": answer_value}
        args = {
            "result": None if result is _OMITTED else result, "schema": schema,
            "answer": None if answer is _OMITTED else answer, "check": check,
        }
        result_supplied = result is not _OMITTED and result is not None
        if result_supplied and answer_supplied and answer is not None:
            try:
                agree = json.dumps(normalise_done(result), sort_keys=True) == json.dumps(normalise_done(answer_terminal), sort_keys=True)
            except ServerError:
                agree = False
            if not agree:
                retry = {"answer": answer}
                if schema is not None:
                    retry["schema"] = schema
                error = ServerError(
                    DONE_ARGUMENT_CONFLICT,
                    "Arguments 'answer' and 'result' conflict. Retry with one payload.",
                    {"retry": {"tool": "done", "arguments": retry}},
                )
                return invoke("done", core._error_envelope, args, "", error)
        if result_supplied:
            terminal = result
        elif answer_supplied and answer is not None:
            terminal = answer_terminal
        else:
            terminal = {}
        return invoke("done", core.done, args, terminal, effective_schema, check)

    def done(
        result: Annotated[dict[str, Any] | None, Field(default_factory=lambda: _OMITTED, description="Tagged outcome: answered, completed, blocked, or not_found.")],
        check: bool = False,
    ) -> str:
        return finish_done(result, check=check)

    def done_compat(
        result: Annotated[dict[str, Any] | None, Field(default_factory=lambda: _OMITTED, description="Tagged outcome: answered, completed, blocked, or not_found.")],
        answer: Annotated[Any, Field(default_factory=lambda: _OMITTED, description="Legacy raw answer. Omit result.")],
        schema: dict[str, Any] | None = None,
        check: bool = False,
    ) -> str:
        return finish_done(result, answer, schema, check)

    if compat_v1:
        tools = [
            (surfaces, "surfaces", "List open browser/native surfaces. Example: surfaces()"),
            (open_, "open", "Open exactly one URL/surface/app/window target. Example: open({'url':'https://example.test/'})"),
            (observe, "observe", "Observe a surface as auto/compact/full/image. Example: observe(surface='web-1', budget=400)"),
            (find, "find", "Rank controls for one immediate subgoal. Example: find(surface='web-1', subgoal='open the orders tab')"),
            (act, "act", "Dispatch one v1 action at an explicit surface/revision. Example: act(surface='web-1', revision=3, action={'op':'click','ref':'web-1:r3:n12'})"),
            (wait_for, "wait_for", "Wait for text/ref/surface/revision state. Example: wait_for(surface='web-1', predicate={'text_contains':'Orders'}, timeout_ms=3000)"),
            (query, "query", "Execute a typed collection query. Example: query(surface='web-1', collection='C1', columns=['Name'], scope='visible')"),
            (done_compat, "done", DONE_COMPAT_DESCRIPTION),
        ]
    else:
        tools = [
            (snapshot_, "snapshot", snapshot_description),
            (open_destination, "open", open_description),
            (find_text, "find", "Grep controls/navigation/rows; returns refs/handles and next call. Example: find(text='orders')"),
            (act_inferred_ref, "act", action_description),
            (read_rows, "read_rows", read_rows_description),
            (run_code, "run", run_description),
            (done, "done", DONE_DESCRIPTION),
        ]
    desktop_adapters = [adapter for adapter in core.adapters.values() if isinstance(adapter, DesktopAdapter)]
    if any(getattr(adapter, "capabilities", {}).get("screenshot") for adapter in core.adapters.values()):
        screenshot_tool_description = screenshot_description
        screenshot_fn = screenshot
        windows_uia = all_desktop and any(adapter.name == "uia" for adapter in desktop_adapters)
        if windows_uia:
            screenshot_tool_description = DESKTOP_SCREENSHOT_DESCRIPTION + " Defaults to 500 px; use OCR for text."
            # Windows UIA screenshots are for visual orientation; OCR reads text more cheaply.
            # Explicit max_side remains available for cases that need more detail.
            def screenshot_fn(surface: str | None = None, ref: str | None = None, max_side: int = 500):  # type: ignore[misc]
                return screenshot(surface, ref, max_side)
        elif all_desktop and screenshot_description is SCREENSHOT_DESCRIPTION:
            # Preserve the established 640px profile for non-UIA desktop deployments created
            # without --desktop-only (for example, AX-only macOS). Passing max_side still overrides.
            screenshot_tool_description = DESKTOP_SCREENSHOT_DESCRIPTION + " Keep max_side small: 400-500 px is enough for layout orientation and costs a fraction of full resolution."
            def screenshot_fn(surface: str | None = None, ref: str | None = None, max_side: int = 640):  # type: ignore[misc]
                return screenshot(surface, ref, max_side)
        tools.append((screenshot_fn, "screenshot", screenshot_tool_description))
    if any(adapter.capabilities.get("ocr") for adapter in desktop_adapters):
        ocr_description = (
            "Read desktop text lines with native OCR. Boxes/centers use click_at screen-point coordinates; full-window reads carry the same policy-gated coordinate authority. Example: ocr(ref='ax-app:r2:n5')"
            if desktop_platform == "windows" else OCR_DESCRIPTION
        )
        tools.append((ocr, "ocr", ocr_description))
    if context_enabled:
        insert_at = 1 if compat_v1 else 1
        tools.insert(insert_at, (context, "context", "Set or echo session goal, output schema/units and current date. Example: context(goal='find exact rows')"))
    if not web_enabled and not compat_v1:
        tools = [item for item in tools if item[1] != "run"]
    if profile == "small" and not compat_v1:
        tools = [item for item in tools if item[1] != "run"]
    elif profile != "full":
        raise ValueError("profile must be full or small")
    if all_desktop and not compat_v1:
        # The sandbox exists for page.evaluate against web surfaces; on desktop-only deployments it
        # degenerates into an expensive alias for snapshot/fetch with a 100 second timeout, and agents
        # repeatedly burn that timeout escaping into it. Direct tools do everything it can, faster.
        tools = [item for item in tools if item[1] != "run"]
    unstructured = {"structured_output": False} if "structured_output" in inspect.signature(FastMCP.add_tool).parameters else {}
    for fn, name, description in tools:
        mcp.add_tool(fn, name=name, description=description, **unstructured)
        tool = mcp._tool_manager.get_tool(name)
        if tool is not None:
            tool.parameters = compact_input_schema(tool.parameters, root=True)
            properties = tool.parameters.setdefault("properties", {})
            if fn in {snapshot_, open_destination, find_text, act_inferred_ref, read_rows, screenshot, ocr}:
                if mixed:
                    properties["platform"] = copy.deepcopy(PLATFORM_SCHEMA)
                else:
                    properties.pop("platform", None)
            if fn is context:
                if mixed:
                    properties["default_platform"] = copy.deepcopy(DEFAULT_PLATFORM_SCHEMA)
                else:
                    properties.pop("default_platform", None)
            if fn is act_inferred_ref:
                inner_run = tool.run

                async def forgiving_run(arguments: dict[str, Any], *run_args: Any, _inner: Any = inner_run, **run_kwargs: Any) -> Any:
                    return await _inner(forgive_act_shape(arguments), *run_args, **run_kwargs)

                object.__setattr__(tool, "run", forgiving_run)  # pydantic model: instance attr shadows the method
                operations = [
                    op for op in ACTION_OPERATIONS
                    if any(
                        getattr(adapter, "capabilities", {}).get(op)
                        and (op not in {"click_at", "drag"} or isinstance(adapter, DesktopAdapter))
                        for adapter in core.adapters.values()
                    )
                ]
                if not core.safety_policy.allow_desktop_click_at:
                    operations = [op for op in operations if op not in {"click_at", "drag"}]
                single = adapter_action_schema(
                    operations,
                    uia_grid=any(getattr(adapter, "name", "") == "uia" for adapter in core.adapters.values()),
                )
                if desktop_platform == "macos" and "key" in operations:
                    amount = copy.deepcopy(single["properties"].get("amount") or ACTION_PROPERTIES["amount"])
                    amount["description"] = "desktop adjust delta (-50..50 except 0) or key repeat count (1-100)"
                    single["properties"]["amount"] = amount
                properties = tool.parameters.setdefault("properties", {})
                properties["action"] = dict(single, description="One canonical op object.")
                properties["actions"] = {
                    "type": "array",
                    "description": "Ordered batch of 1-16 canonical op objects.",
                    "minItems": 1,
                    "maxItems": 16,
                    "items": copy.deepcopy(single),
                }
                if desktop_platform in {"macos", "windows"}:
                    # Only a final batch step can request a desktop read. Keep single ops and web unchanged.
                    properties["action"].pop("description")
                    properties["actions"].pop("description")
                    batch = properties["actions"]["items"]["properties"]
                    batch["op"]["enum"] = [*operations, "snapshot", "find", "screenshot", "ocr"]
                    batch.update(surface={"type": "string"}, query={"type": "string"},
                                 budget={"type": "integer"}, max_side={"type": "integer"})
                    if "amount" in batch:
                        batch["amount"].pop("description", None)
            elif fn in {done, done_compat}:
                tool.parameters.setdefault("properties", {})["result"] = done_result_schema()
                if fn is done:
                    tool.parameters["required"] = ["result"]
            elif fn is open_destination:
                properties = tool.parameters.setdefault("properties", {})
                if not web_enabled:
                    properties.pop("view", None)
                elif mixed and isinstance(properties.get("view"), dict):
                    properties["view"]["description"] = "web-only sort/filter state; do not use for desktop targets"
            elif fn is read_rows:
                properties = tool.parameters.setdefault("properties", {})
                if not web_enabled:
                    properties.pop("linked", None)
                elif isinstance(properties.get("linked"), dict):
                    properties["linked"]["description"] = (
                        "linked='text' also checks each row's linked page for that text" if not mixed
                        else "web-only: linked='text' also checks each row's linked page for that text"
                    )
            elif fn is screenshot:
                properties = tool.parameters.setdefault("properties", {})
                if isinstance(properties.get("max_side"), dict):
                    properties["max_side"]["description"] = "longest delivered image side in pixels"
    _attach_phase_timing_meta(mcp, enabled=phase_meta)
    return mcp, pool


def _attach_phase_timing_meta(mcp: Any, *, enabled: bool = False) -> None:
    """Carry act timings in MCP metadata so the benchmark can log them without exposing them as text."""
    if not enabled:
        return
    from mcp import types

    handlers = mcp._mcp_server.request_handlers
    original = handlers[types.CallToolRequest]

    async def with_phase_timing(request):
        tool_name = request.params.name
        if tool_name != "act":
            return await original(request)
        timings: dict[str, float] = {}
        token = ACT_PHASE_TIMING.set(timings)
        try:
            result = await original(request)
        finally:
            ACT_PHASE_TIMING.reset(token)
        if timings and isinstance(result.root, types.CallToolResult):
            call_result = result.root
            meta = dict(call_result.meta or {})
            meta["tiny_grounder_phase_ms"] = timings
            return types.ServerResult(call_result.model_copy(update={"meta": meta}))
        return result

    handlers[types.CallToolRequest] = with_phase_timing


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="tiny-grounder revisioned MCP server (stdio)")
    parser.add_argument("--headed", action="store_true", help="show the browser window")
    parser.add_argument("--storage-state", default="", help="Playwright storage state JSON to load into the browser context")
    parser.add_argument(
        "--allow-schemes",
        default="http,https",
        help="comma-separated URL schemes open/click may navigate to (default http,https)",
    )
    parser.add_argument(
        "--allow-origins",
        default="",
        help="optional comma-separated origins that define the web surface scope; empty allows every http(s) origin",
    )
    parser.add_argument(
        "--safety-policy",
        default="",
        help="path to a JSON action-safety policy with rule ids to disable/extend globally, per surface kind or per app",
    )
    parser.add_argument(
        "--allow-actions",
        action="store_true",
        help="disable the conservative default action-refusal rules for a disposable benchmark surface",
    )
    parser.add_argument(
        "--allow-desktop-click-at",
        action="store_true",
        help="enable desktop coordinate click_at/drag for fresh full-window screenshots/OCR reads (not implied by --allow-actions)",
    )
    parser.add_argument(
        "--no-redact-passwords",
        action="store_true",
        help="disable exact-value redaction for secrets typed through this server (DOM password values are never extracted regardless)",
    )
    parser.add_argument("--settle-ms", type=int, default=150, help="post-navigation/input settle time in milliseconds")
    parser.add_argument("--run-timeout-seconds", type=float, default=100.0, help="sandboxed run wall-clock budget in seconds (default 100, below common 120 second client timeouts)")
    parser.add_argument("--timing", action="store_true", help="include observe extract/render/core timing measurements in tool output")
    parser.add_argument("--phase-meta", action="store_true", help="attach per-act phase timings as private MCP metadata for the Windows benchmark logger")
    parser.add_argument("--no-desktop", action="store_true", help="web-only kill switch; keep native AX/UIA desktop control off")
    parser.add_argument("--desktop", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--desktop-only", action="store_true", help="expose only the native desktop adapter; never start or install a browser")
    parser.add_argument("--default-platform", choices=("web", "desktop"), default="web", help="platform used for ambiguous calls without refs (default web)")
    parser.add_argument("--compat-v1", action="store_true", help="advertise the legacy surfaces/open/observe/find/act/wait_for/query/done tool surface")
    parser.add_argument("--profile", choices=("full", "small"), default="full", help="tool profile; small hides the JavaScript run tool for small local models")
    parser.add_argument("--edge-ranker", default="rules", help="navigation edge ranker: rules or ettin:<model-dir> (default rules)")
    parser.add_argument("--relevance-oracle", help="evaluation-only JSON file with relevance matchers")
    parser.add_argument("--binder", default="none", help="evidence binder: none, oracle:<labels.json>, or model:<model-dir> (default none)")
    parser.add_argument("--goal-context", choices=("on", "off"), default="on", help="expose context and seed it from benchmark goal/schema (default on)")
    parser.add_argument("--answer-format", choices=("on", "off"), default=None, help="surface deterministic answer-form hints and done notes (default on)")
    parser.add_argument("--current-date", default="", help="optional session current date supplied by the host task")

    # Benchmark harness arguments. `--log` selects harness accounting; the first five mirror demo.mcp_server.
    parser.add_argument("--start-url", default="", help="URL to open before the first client tool call")
    parser.add_argument("--goal", default="", help="benchmark goal recorded in the run log")
    parser.add_argument("--check", default="", help="benchmark page check as a JSON object")
    parser.add_argument("--task-id", default="", help="benchmark task id recorded in the run log")
    parser.add_argument("--log", default="", help="benchmark JSONL server log path")
    parser.add_argument("--max-calls", type=int, default=60, help="benchmark tool-call budget")
    parser.add_argument("--answer-regex", default="", help="optional benchmark answer regex")
    parser.add_argument("--answer-schema", default="", help="default JSON schema used to validate answered done values")
    parser.add_argument("--net-log", default="", help="incremental HAR-entry JSONL network log path")
    args = parser.parse_args(argv)
    if args.check:
        try:
            args.check = json.loads(args.check)
        except json.JSONDecodeError as exc:
            parser.error(f"--check is not valid JSON: {exc}")
        if not isinstance(args.check, dict) or set(args.check) - set(CHECK_KEYS):
            parser.error(f"--check must be an object using only: {', '.join(CHECK_KEYS)}")
    else:
        args.check = {}
    if args.answer_schema:
        try:
            args.answer_schema = json.loads(args.answer_schema)
        except json.JSONDecodeError as exc:
            parser.error(f"--answer-schema is not valid JSON: {exc}")
        if not isinstance(args.answer_schema, dict):
            parser.error("--answer-schema must be a JSON object")
    else:
        args.answer_schema = None
    if args.log and not args.start_url and not args.desktop_only:
        parser.error("--log requires --start-url unless --desktop-only is used")
    if args.desktop_only and args.no_desktop:
        parser.error("--desktop-only conflicts with --no-desktop")
    if args.desktop_only and args.start_url:
        parser.error("--desktop-only cannot open a start URL")
    if args.max_calls < 1:
        parser.error("--max-calls must be positive")
    if not 1 <= args.run_timeout_seconds <= 115:
        parser.error("--run-timeout-seconds must be between 1 and 115")
    if args.edge_ranker != "rules" and not args.edge_ranker.startswith("ettin:"):
        parser.error("--edge-ranker must be rules or ettin:<model-dir>")
    if args.edge_ranker == "ettin:":
        parser.error("--edge-ranker ettin requires a model directory")
    try:
        binder_from_spec(args.binder, task_id=args.task_id)
    except ValueError as exc:
        parser.error(str(exc))
    if args.answer_format is None:
        args.answer_format = "on"
    return args


def wait_for_startup_open(startup_open: dict[str, Any], timeout: float = 60.0) -> bool:
    """Bench mode only: make the ready clock mean the start page has finished its open attempt."""
    future = startup_open.get("future") if isinstance(startup_open, dict) else None
    if future is None:
        return True
    try:
        future.result(timeout=timeout)
    except Exception:
        # The ordinary startup_error path owns the structured error; readiness must still be bounded.
        pass
    return bool(future.done())


def install_browser() -> int:
    """Install the Chromium runtime used by Playwright (never Google Chrome)."""
    return subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=False).returncode


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["install-browser"]:
        return install_browser()
    if argv[:1] == ["setup"]:
        from grounder_tool.server.onboarding import setup_main

        return setup_main(argv[1:])
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    schemes = tuple(part.strip() for part in args.allow_schemes.split(",") if part.strip()) or ("http", "https")
    origins = tuple(part.strip().rstrip("/") for part in args.allow_origins.split(",") if part.strip())
    if args.safety_policy:
        safety_policy = SafetyPolicy.from_file(args.safety_policy)
    elif args.allow_actions:
        safety_policy = SafetyPolicy(rules=())
    else:
        safety_policy = SafetyPolicy.default()
    if args.allow_desktop_click_at:
        safety_policy = dataclasses.replace(safety_policy, allow_desktop_click_at=True)
    adapters = []
    if not args.desktop_only:
        adapters.append(WebAdapter(
            headless=not args.headed,
            storage_state=args.storage_state or None,
            allowed_schemes=schemes,
            allowed_origins=origins,
            settle_ms=max(0, args.settle_ms),
            safety_policy=safety_policy,
            net_log=args.net_log or None,
        ))
        adapters[0].browser_installer.start_if_missing()
    desktop_requested = not args.no_desktop
    desktop_expected = False
    desktop_platform = None
    desktop_unavailable = None
    if desktop_requested:
        if sys.platform == "darwin":
            from grounder.extract.ax import AXDUMP
            from grounder_tool.server.ax import AXAdapter

            desktop_expected = True
            desktop_platform = "macos"
            from grounder_tool.server.ax import AX_CAPABILITIES, AX_CAPABILITY_NOTES
            from grounder_tool.server.onboarding import macos_accessibility_trusted

            if not AXDUMP.exists():
                detail = f"macOS Accessibility helper is unavailable: {AXDUMP} is not built"
                desktop_unavailable = {
                    "detail": detail,
                    "action": f"build it once with `cd {AXDUMP.parents[2]} && swift build -c release`, then restart the MCP server",
                }
                adapters.append(UnavailableDesktopAdapter("ax", AX_CAPABILITIES, AX_CAPABILITY_NOTES, detail))
            elif macos_accessibility_trusted() is False:
                detail = "macOS Accessibility permission is not granted to the terminal or MCP client"
                desktop_unavailable = {
                    "detail": detail,
                    "action": "enable it in System Settings > Privacy & Security > Accessibility, then restart the terminal or MCP client; grant Screen Recording too for screenshots/OCR",
                }
                adapters.append(UnavailableDesktopAdapter("ax", AX_CAPABILITIES, AX_CAPABILITY_NOTES, detail))
            else:
                adapters.append(AXAdapter(safety_policy=safety_policy))
        elif sys.platform == "win32":
            desktop_expected = True
            desktop_platform = "windows"
            try:
                from grounder_tool.server.uia import UIAutomationAdapter

                adapters.append(UIAutomationAdapter(safety_policy=safety_policy))
            except Exception as exc:
                detail = f"Windows UI Automation is unavailable: {exc}"
                desktop_unavailable = {
                    "detail": detail,
                    "action": 'install the Windows extra and use `uvx --from "tiny-grounder[windows]" tiny-grounder`',
                }
                from grounder_tool.server.uia import UIA_CAPABILITIES, UIA_CAPABILITY_NOTES

                adapters.append(UnavailableDesktopAdapter("uia", UIA_CAPABILITIES, UIA_CAPABILITY_NOTES, detail))
                logging.getLogger(__name__).warning("UIA adapter unavailable: %s", exc)
        else:
            logging.getLogger(__name__).warning("native desktop control is not supported on %s; continuing without it", sys.platform)
    pool = ThreadPoolExecutor(max_workers=1)
    if args.start_url:
        web_adapter = next((adapter for adapter in adapters if isinstance(adapter, WebAdapter)), None)
        if web_adapter is not None:
            pool.submit(web_adapter._ensure_browser)
    edge_ranker = None
    if args.edge_ranker.startswith("ettin:"):
        from grounder_tool.server.navigation_model import TinyBertEdgeRanker

        edge_ranker = TinyBertEdgeRanker(args.edge_ranker.removeprefix("ettin:"))
    binder = binder_from_spec(args.binder, task_id=args.task_id)
    initial_context = GoalContext(
        goal=args.goal if args.goal_context == "on" else "",
        output_schema=args.answer_schema if args.goal_context == "on" else None,
        current_date=args.current_date if args.goal_context == "on" else "",
    )
    core = GrounderCore(
        adapters,
        safety=Safety(redact_passwords=not args.no_redact_passwords),
        safety_policy=safety_policy,
        allowed_schemes=schemes,
        instrument_timing=args.timing,
        edge_ranker=edge_ranker,
        code_timeout_seconds=args.run_timeout_seconds,
        binder=binder,
        session_context=initial_context,
        answer_format=args.answer_format == "on",
        relevance_oracle=RelevanceOracle.load(args.relevance_oracle),
        default_platform=args.default_platform,
        desktop_expected=desktop_expected,
        desktop_platform=desktop_platform,
        desktop_unavailable=desktop_unavailable,
    )
    recorder = None
    if args.log:
        recorder = BenchRecorder(
            core,
            log_path=args.log,
            task_id=args.task_id,
            goal=args.goal,
            check=args.check or {"url_regex": "."},
            max_calls=args.max_calls,
            answer_regex=args.answer_regex,
            require_done=args.answer_schema is not None,
        )
    startup_open: dict[str, Any] = {}
    if args.start_url:
        startup_open["future"] = pool.submit(core.open, args.start_url)
    mcp, pool = build_mcp(core, recorder=recorder, default_done_schema=args.answer_schema, compat_v1=args.compat_v1,
                          profile=args.profile, context_enabled=args.goal_context == "on", startup_open=startup_open, pool=pool,
                          phase_meta=args.phase_meta)
    if recorder is not None:
        wait_for_startup_open(startup_open)
        recorder.ready()

    closed = False

    def shutdown(reason: str) -> None:
        nonlocal closed
        if closed:
            return
        closed = True
        if recorder is not None:
            recorder.finish(reason)
        try:
            pool.submit(core.close).result(timeout=15)
        except Exception:
            pass

    def on_signal(_signum: int, _frame: object) -> None:
        shutdown("signal")
        os._exit(0)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    try:
        mcp.run("stdio")
    finally:
        shutdown("exit")
        pool.shutdown(wait=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
