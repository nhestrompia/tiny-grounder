"""MCP stdio binding for the revisioned tiny-grounder server.

    tiny-grounder                             # headless web adapter
    tiny-grounder --storage-state state.json  # pre-authenticated browser context

Every tool returns one compact JSON envelope as text: `{surface,revision,kind,data,next?}` on success
or `{surface,revision,error:{code,detail,recovery?}}` on failure. The server does not return parallel
structured content and prose copies of the same payload.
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
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated, Any

from pydantic import Field

from grounder_tool.server.bench import BenchRecorder
from grounder_tool.server.binder import GoalContext, binder_from_spec
from grounder_tool.server import compat_v1 as compat_v1_ops
from grounder_tool.server.completion import normalise_done
from grounder_tool.server.core import GrounderCore, Safety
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

INSTRUCTIONS = (
    "Start with snapshot: it returns navigation, controls, named collections with one fresh sample row, and refs. "
    "Use open for URLs/apps/windows or a destination path ('A > B'); it performs bounded visible navigation and returns an arrival receipt. "
    "Native menu dispatch is limited to deterministic navigation items, never commands. Use find(text) to grep controls, navigation and rows. "
    "Use act with one action object or a list of up to 16 actions; use refs from the latest snapshot because surface and revision are embedded in them. "
    "Use read_rows for typed retrieval or one read-only SQL SELECT; aggregate reads default to traverse "
    f"(up to {DEFAULT_TRAVERSE_MAX_PAGES} pages/{DEFAULT_TRAVERSE_ROW_LIMIT:,} rows), plain reads to visible. "
    f"Static population coverage is bounded by population_time_budget_seconds (default {DEFAULT_POPULATION_TIME_BUDGET_SECONDS:g}s); incomplete coverage returns a copyable cursor. "
    "Refs are fail-closed: after stale_ref, call snapshot instead of reusing indices. "
    "Finish by calling the done tool (the host may prefix its name) with result={\"answered\": value}; other tags are completed, blocked and not_found."
)

_OMITTED = object()
DONE_DESCRIPTION = "Finish with result tagged exactly once: {'answered': value}, {'completed': true}, {'blocked': reason}, or {'not_found': reason}."
DONE_COMPAT_DESCRIPTION = "Finish with tagged result. Legacy answer/schema are accepted only for compatibility; non-null answer and result must not conflict."
ACTION_DESCRIPTION = (
    "Run one action object or a batch list of 1-16; batching stops at the first failure or target change. "
    "Examples: click {\"op\":\"click\",\"ref\":\"R\"}; type {\"op\":\"type\",\"ref\":\"R\",\"text\":\"hi\"}; "
    "fill {\"op\":\"fill\",\"fields\":[{\"ref\":\"R\",\"text\":\"hi\"}]}; select {\"op\":\"select_option\",\"ref\":\"R\",\"values\":[\"s\"]}; "
    "press {\"op\":\"key\",\"chord\":\"ENTER\"}; scroll {\"op\":\"scroll\",\"direction\":\"down\"}; "
    "check {\"op\":\"set_checked\",\"ref\":\"R\",\"checked\":true}; "
    "batch [{\"op\":\"click\",\"ref\":\"R\"},{\"op\":\"key\",\"chord\":\"ENTER\"}]."
)
ACTION_OPERATIONS = [
    "click", "type", "fill", "select_option", "set_checked", "select", "expand", "menu", "focus",
    "key", "back", "scroll", "click_at", "hover",
]
ACTION_PROPERTIES = {
    "op": {"enum": ACTION_OPERATIONS},
    "ref": {"type": "string"},
    "text": {"type": "string"},
    "replace": {"type": "boolean"},
    "submit": {"type": "boolean"},
    "fields": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
    "values": {"type": "array", "items": {"type": "string"}},
    "checked": {"type": "boolean"},
    "expanded": {"type": "boolean"},
    "path": {"type": "array", "items": {"type": "string"}},
    "chord": {"type": "string"},
    "direction": {"enum": ["up", "down", "left", "right"]},
    "pages": {"type": "number", "minimum": 0},
    "x": {"type": "number"},
    "y": {"type": "number"},
}
ACTION_INPUT_SCHEMA = {
    "description": "One canonical op object, or an ordered batch array.",
    "type": ["object", "array"],
    "properties": ACTION_PROPERTIES,
    "required": ["op"],
    "additionalProperties": True,
    "items": {
        "type": "object",
        "properties": {"op": {"enum": ACTION_OPERATIONS}},
        "required": ["op"],
        "additionalProperties": True,
    },
    "minItems": 1,
    "maxItems": 16,
}

CHECK_KEYS = ("url_contains", "url_regex", "text_contains", "text_not_contains", "text_regex")


def dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def compact_input_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Remove schema metadata that does not change valid model calls."""
    if isinstance(schema, list):
        return [compact_input_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key == "title" or (key == "default" and value is None):
            continue
        if key == "anyOf" and isinstance(value, list):
            options = [compact_input_schema(item) for item in value if item != {"type": "null"}]
            if len(options) == 1:
                merged = {k: v for k, v in schema.items() if k not in {"anyOf", "title"} and not (k == "default" and v is None)}
                merged.update(options[0])
                return compact_input_schema(merged)
            simple = all(isinstance(item, dict) and set(item) <= {"type", "items", "additionalProperties"} for item in options)
            if simple and all(isinstance(item.get("type"), str) for item in options):
                types = list(dict.fromkeys(str(item["type"]) for item in options))
                merged_option: dict[str, Any] = {"type": types[0] if len(types) == 1 else types}
                array_option = next((item for item in options if item.get("type") == "array"), None)
                object_option = next((item for item in options if item.get("type") == "object"), None)
                if array_option is not None and "items" in array_option:
                    merged_option["items"] = array_option["items"]
                if object_option is not None and "additionalProperties" in object_option:
                    merged_option["additionalProperties"] = object_option["additionalProperties"]
                if len(types) != len(options):
                    out[key] = options
                    continue
                merged = {k: v for k, v in schema.items() if k not in {"anyOf", "title"} and not (k == "default" and v is None)}
                merged.update(merged_option)
                return compact_input_schema(merged)
            out[key] = options
            continue
        out[key] = compact_input_schema(value)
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
):
    from mcp.server.fastmcp import FastMCP, Image

    mcp = FastMCP("tiny-grounder", instructions=INSTRUCTIONS)
    pool = ThreadPoolExecutor(max_workers=1)

    def run(fn, *args, **kwargs):
        return pool.submit(lambda: dumps(fn(*args, **kwargs))).result()

    def invoke(name: str, fn, args: dict[str, Any], *fn_args, **fn_kwargs) -> str:
        operation = lambda: run(fn, *fn_args, **fn_kwargs)
        if recorder is None:
            return operation()
        return recorder.invoke(name, operation, args)

    def context(
        goal: str | None = None,
        output_schema: dict[str, Any] | None = None,
        current_date: str | None = None,
        clear: bool = False,
    ) -> str:
        args = {"goal": goal, "output_schema": output_schema, "current_date": current_date, "clear": clear}
        return invoke("context", core.context, args, goal, output_schema, current_date, clear)

    def surfaces() -> str:
        return invoke("surfaces", core.surfaces, {})

    def open_(target: Any, disposition: str = "current") -> str:
        return invoke("open", compat_v1_ops.open_target, {"target": target, "disposition": disposition}, core, target, disposition)

    def snapshot_(surface: str | None = None, text: str | None = None, root: str | None = None, budget: int = 500) -> str:
        args = {"surface": surface, "text": text, "root": root, "budget": budget}
        return invoke("snapshot", core.snapshot, args, surface, text, root, budget)

    def open_destination(destination: Any, view: dict[str, Any] | None = None, detail: str = "compact") -> str:
        args = {"destination": destination, "view": view, "detail": detail}
        return invoke("open", core.open, args, destination, view, "current", "standard", detail)

    def find_text(text: str, surface: str | None = None, k: int = 8, subgoal: str | None = None) -> str:
        args = {"text": text, "surface": surface, "k": k, "subgoal": subgoal}
        return invoke("find", core.find_text, args, text, surface, k, subgoal)

    def act_inferred_ref(action: dict[str, Any] | list[dict[str, Any]], detail: str = "compact") -> str:
        args = {"action": action, "detail": detail}
        return invoke("act", core.act, args, action, detail)

    def screenshot(surface: str | None = None, ref: str | None = None, max_side: int = 1280):
        args = {"surface": surface, "ref": ref, "max_side": max_side}

        def capture():
            out = core.screenshot_image(surface, ref, max_side)
            if isinstance(out, tuple) and len(out) == 3:
                envelope, image, mime_type = out
                return ImageToolResult(dumps(envelope), image, mime_type)
            return dumps(out)

        operation = lambda: pool.submit(capture).result()
        result = operation() if recorder is None else recorder.invoke("screenshot", operation, args)
        if isinstance(result, ImageToolResult):
            return (result.text, Image(data=result.data, format=result.mime_type.removeprefix("image/")))
        return result

    def ocr(surface: str | None = None, ref: str | None = None) -> str:
        args = {"surface": surface, "ref": ref}
        return invoke("ocr", core.ocr, args, surface, ref)

    def read_rows(
        collection: str,
        surface: str | None = None,
        columns: list[str] | str | None = None,
        where: list[Any] | dict[str, Any] | None = None,
        group_by: list[str] | str | None = None,
        measures: list[Any] | dict[str, Any] | str | None = None,
        sort: list[Any] | dict[str, Any] | str | None = None,
        limit: int | None = None,
        scope: str | None = None,
        cursor: str | None = None,
        max_pages: int = DEFAULT_TRAVERSE_MAX_PAGES,
        sql: str | None = None,
        subgoal: str | None = None,
        population_time_budget_seconds: float = DEFAULT_POPULATION_TIME_BUDGET_SECONDS,
    ) -> str:
        args = {
            "collection": collection, "surface": surface, "columns": columns, "where": where,
            "group_by": group_by, "measures": measures, "sort": sort, "limit": limit,
            "scope": scope, "cursor": cursor, "max_pages": max_pages, "sql": sql, "subgoal": subgoal,
            "population_time_budget_seconds": population_time_budget_seconds,
        }
        return invoke(
            "read_rows", core.read_rows, args, collection, surface, columns, where, group_by,
            measures, sort, limit, scope, cursor, max_pages, sql, subgoal, population_time_budget_seconds,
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

    def finish_done(result: Any, answer: Any = _OMITTED, schema: dict[str, Any] | None = None) -> str:
        effective_schema = schema if schema is not None else default_done_schema
        answer_supplied = answer is not _OMITTED
        answer_value = legacy_answer_value(answer, effective_schema) if answer_supplied else None
        answer_terminal = {"answered": answer_value}
        args = {"result": None if result is _OMITTED else result, "schema": schema, "answer": None if answer is _OMITTED else answer}
        if result is not _OMITTED and answer_supplied and answer is not None:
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
        if result is not _OMITTED:
            terminal = result
        elif answer_supplied and answer is not None:
            terminal = answer_terminal
        else:
            terminal = {}
        return invoke("done", core.done, args, terminal, effective_schema)

    def done(
        result: Annotated[dict[str, Any] | None, Field(default_factory=lambda: _OMITTED, description="Tagged outcome: answered, completed, blocked, or not_found.")],
    ) -> str:
        return finish_done(result)

    def done_compat(
        result: Annotated[dict[str, Any] | None, Field(default_factory=lambda: _OMITTED, description="Tagged outcome: answered, completed, blocked, or not_found.")],
        answer: Annotated[Any, Field(default_factory=lambda: _OMITTED, description="Legacy raw answer. Omit result.")],
        schema: dict[str, Any] | None = None,
    ) -> str:
        return finish_done(result, answer, schema)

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
            (snapshot_, "snapshot", "Capture current navigation, controls, collections and fresh refs. Example: snapshot(text='Orders', budget=500)"),
            (open_destination, "open", "Open a URL/app/window or visible destination path, optionally with sort/filter view state. Example: open(destination='Beauty & Personal Care > Skin Care', view={'sort':{'field':'Price','direction':'desc'}})"),
            (find_text, "find", "Grep controls, navigation and rows; returns matches with refs/handles and a copyable next call. Example: find(text='orders')"),
            (act_inferred_ref, "act", ACTION_DESCRIPTION),
            (read_rows, "read_rows", f"""Read/filter/sort/aggregate rows or run one read-only SELECT. Tables are the collection handle (C1) or normalized title; columns are snake_case. Example: read_rows(collection="Orders", sql="SELECT status, COUNT(*) n FROM orders GROUP BY status", scope="traverse")"""),
            (run_code, "run", "Run sandboxed async JS with open(), snapshot(), rows(), static fetchRows(), checkpoint/timeLeft(), fill-only act() and read-only evaluate. Example: return await rows('Orders', {columns:['Order','Total'], limit:5})"),
            (done, "done", DONE_DESCRIPTION),
        ]
    from grounder_tool.server.adapter import DesktopAdapter

    desktop_adapters = [adapter for adapter in core.adapters.values() if isinstance(adapter, DesktopAdapter)]
    if any(getattr(adapter, "capabilities", {}).get("screenshot") for adapter in core.adapters.values()):
        tools.append((screenshot, "screenshot", "Capture the active or named web/desktop view as an image; ref crops to one element. Coordinates use the unscaled frame units. Example: screenshot(ref='web-1:r2:n5', max_side=1280)"))
    if any(adapter.capabilities.get("ocr") for adapter in desktop_adapters):
        tools.append((ocr, "ocr", "Read desktop text lines with native OCR. Boxes/centers use click_at screen-point coordinates; full-window reads carry the same policy-gated coordinate authority. Example: ocr(ref='ax-app:r2:n5')"))
    if context_enabled:
        insert_at = 1 if compat_v1 else 1
        tools.insert(insert_at, (context, "context", "Set or echo session goal, output schema/units and current date. Example: context(goal='find exact rows')"))
    if profile == "small" and not compat_v1:
        tools = [item for item in tools if item[1] != "run"]
    elif profile != "full":
        raise ValueError("profile must be full or small")
    unstructured = {"structured_output": False} if "structured_output" in inspect.signature(FastMCP.add_tool).parameters else {}
    for fn, name, description in tools:
        mcp.add_tool(fn, name=name, description=description, **unstructured)
        tool = mcp._tool_manager.get_tool(name)
        if tool is not None:
            tool.parameters = compact_input_schema(tool.parameters)
            if fn is act_inferred_ref:
                tool.parameters.setdefault("properties", {})["action"] = copy.deepcopy(ACTION_INPUT_SCHEMA)
            elif fn is done:
                tool.parameters["required"] = ["result"]
            elif fn is screenshot:
                properties = tool.parameters.setdefault("properties", {})
                if isinstance(properties.get("max_side"), dict):
                    properties["max_side"]["description"] = "longest delivered image side in pixels"
    return mcp, pool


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
        help="enable coordinate click_at on desktop surfaces captured by a fresh full-window screenshot (not implied by --allow-actions)",
    )
    parser.add_argument(
        "--no-redact-passwords",
        action="store_true",
        help="disable exact-value redaction for secrets typed through this server (DOM password values are never extracted regardless)",
    )
    parser.add_argument("--settle-ms", type=int, default=150, help="post-navigation/input settle time in milliseconds")
    parser.add_argument("--run-timeout-seconds", type=float, default=100.0, help="sandboxed run wall-clock budget in seconds (default 100, below common 120 second client timeouts)")
    parser.add_argument("--timing", action="store_true", help="include observe extract/render/core timing measurements in tool output")
    parser.add_argument("--no-desktop", action="store_true", help="disable the native AX/UIA adapter and expose only web surfaces")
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
    if args.log and not args.start_url:
        parser.error("--log requires --start-url")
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


def install_browser() -> int:
    """Install the Chromium runtime used by Playwright (never Google Chrome)."""
    return subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=False).returncode


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["install-browser"]:
        return install_browser()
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
    adapters = [WebAdapter(
        headless=not args.headed,
        storage_state=args.storage_state or None,
        allowed_schemes=schemes,
        allowed_origins=origins,
        settle_ms=max(0, args.settle_ms),
        safety_policy=safety_policy,
        net_log=args.net_log or None,
    )]
    if not args.no_desktop:
        if sys.platform == "darwin":
            from grounder_tool.server.ax import AXAdapter

            adapters.append(AXAdapter(safety_policy=safety_policy))
        elif sys.platform == "win32":
            try:
                from grounder_tool.server.uia import UIAutomationAdapter

                adapters.append(UIAutomationAdapter(safety_policy=safety_policy))
            except Exception as exc:
                logging.getLogger(__name__).warning("UIA adapter unavailable: %s", exc)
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
    mcp, pool = build_mcp(core, recorder=recorder, default_done_schema=args.answer_schema, compat_v1=args.compat_v1,
                          profile=args.profile, context_enabled=args.goal_context == "on")
    if args.start_url:
        opened = pool.submit(core.open, args.start_url).result()
        if "error" in opened:
            error = opened["error"]
            raise RuntimeError(f"could not open --start-url: {error.get('code')}: {error.get('detail')}")
    if recorder is not None:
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
