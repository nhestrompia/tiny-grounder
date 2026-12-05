"""Replay smoke16 act/query payloads against the step-1 validation contracts.

The replay is offline and deterministic. Action schema validation uses the exact logged payload; live dispatch
simulation then substitutes only the revisioned ref for a fresh fake-surface ref, because the original browser
nodes no longer exist. Query validation uses the collection columns recoverable from each log entry (or the
successful payload's referenced columns) and checks syntax, operators, measures, sort keys and headers before
any pager movement.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.query import QueryError, validate_query_plan
from grounder_tool.server.actions import normalise_action
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.errors import ServerError
from grounder_tool.server import compat_v1

REPO = Path(__file__).resolve().parents[1]
DEFAULT_LOGS = REPO / "runs" / "webarena" / "smoke16" / "logs"
DEFAULT_OUT = REPO / "runs" / "tool-v2" / "step1-replay.md"

BASE_COLUMNS = {
    "action", "allocated-sources", "author", "bill-to-name", "braintree-transaction-source", "content",
    "date", "email", "grand-total-base", "grand-total-purchased", "id", "name", "options", "phone",
    "price", "product", "purchase-date", "purchase-point", "rating", "ship-to-name", "sku", "status", "title",
}
KNOWN_COLLECTIONS = {"table-1", "table-2", "cards-1", "cards-2"}


@dataclass
class LogCall:
    file: str
    n: int
    name: str
    args: dict[str, Any]
    is_error: bool
    code: str
    detail: str
    recovery: dict[str, Any]

    @property
    def location(self) -> str:
        task = re.search(r"__(wa-\d+)__", self.file)
        agent = "haiku" if self.file.startswith("claude") else "luna"
        return f"{agent} {task.group(1) if task else '?'} call {self.n}"


def _parse_result(raw: Any) -> tuple[str, str, dict[str, Any]]:
    if not isinstance(raw, str):
        return "", "", {}
    try:
        result = json.loads(raw)
        error = result.get("error") or {}
        return str(error.get("code", "")), str(error.get("detail", "")), error.get("recovery") or {}
    except json.JSONDecodeError:
        code = re.search(r'"code"\s*:\s*"([^"]+)"', raw)
        detail = re.search(r'"detail"\s*:\s*"((?:\\.|[^"])*)', raw)
        return (
            code.group(1) if code else "unparseable_result",
            json.loads(f'"{detail.group(1)}"') if detail else "result excerpt was truncated",
            {},
        )


def read_calls(logs: Path) -> list[LogCall]:
    calls: list[LogCall] = []
    for path in sorted(logs.glob("*grounder-mcp*.server.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            raw = json.loads(line)
            code, detail, recovery = _parse_result(raw.get("result"))
            calls.append(LogCall(
                file=path.name,
                n=int(raw.get("n", 0)),
                name=str(raw.get("name", "")),
                args=raw.get("args") or {},
                is_error=bool(raw.get("is_error")),
                code=code,
                detail=detail,
                recovery=recovery,
            ))
    return calls


class ReplayAdapter:
    """Minimal live-enough adapter for dispatch counting; every operation is capability-enabled."""

    name = "replay"
    capabilities: ClassVar[dict[str, bool]] = {
        "extract": True, "click": True, "type": True, "select_option": True, "set_checked": True,
        "select": True, "expand": True, "menu": True, "focus": True, "key": True, "back": True,
        "scroll": True, "click_at": True,
    }
    capability_notes: ClassVar[dict[str, str]] = {}

    def __init__(self) -> None:
        element = Element(0, "button", "Replay target", node_id="n1", source="dom")
        collection = Collection(
            id="table-2", kind="grid", label="Replay", columns=[{"id": "status", "label": "Status"}],
            rows=[Row("r1", key_quality="source_id", cells=[Cell("status", "Canceled")])],
            coverage={"seen": 1, "total": 1, "complete": True},
        )
        self.page = Page("p", "http://replay.test", "test", "Replay", [800, 600], [800, 600], [element], [collection])
        self.dispatch_count = 0

    def list_surfaces(self):
        return [{"id": "s-1", "kind": "test", "title": "Replay", "active": True}]

    def supported_operations(self):
        return sorted(key for key, enabled in self.capabilities.items() if enabled)

    def open(self, target, disposition="current"):
        return "s-1"

    def extract(self, surface):
        return self.page

    def body_text(self, surface):
        return ""

    def screenshot(self, surface):
        return b"png", {"viewport": [800, 600]}

    def resolve(self, surface, node_id):
        return {"enabled": True, "modal_owner": True, "visible": True}

    def dispatch(self, surface, action, node_id=None):
        self.dispatch_count += 1
        return {"before": {}, "after": {}}

    def close(self):
        pass


def action_replay(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate the exact action payload, then count one fake dispatch using a fresh synthetic ref."""
    try:
        canonical = normalise_action(copy.deepcopy(payload))
    except ServerError as exc:
        return {"valid": False, "dispatches": 0, "code": exc.code, "detail": exc.detail, "canonical": None}

    adapter = ReplayAdapter()
    core = GrounderCore(adapter)
    observed = core.observe("s-1")
    revision = int(observed["revision"])
    fresh_ref = f"s-1:r{revision}:n1"
    live = copy.deepcopy(canonical)
    if "ref" in live:
        live["ref"] = fresh_ref
    if live["op"] == "click_at":
        state = core.states["s-1"]
        state.image_revision = revision
        state.image_frame = {"viewport": [800, 600]}
    before = adapter.dispatch_count
    result = compat_v1.act_action(core, "s-1", revision, live)
    dispatches = adapter.dispatch_count - before
    ok = "error" not in result and dispatches == 1
    core.close()
    return {
        "valid": ok,
        "dispatches": dispatches,
        "code": (result.get("error") or {}).get("code", ""),
        "detail": (result.get("error") or {}).get("detail", ""),
        "canonical": canonical,
    }


def stale_dispatch_control() -> dict[str, Any]:
    adapter = ReplayAdapter()
    core = GrounderCore(adapter)
    observed = core.observe("s-1")
    revision = int(observed["revision"])
    result = compat_v1.act_action(core, "s-1", revision + 1, {"click": f"s-1:r{revision}:n1"})
    out = {
        "dispatches": adapter.dispatch_count,
        "code": (result.get("error") or {}).get("code", ""),
        "reported": ((result.get("error") or {}).get("recovery") or {}).get("dispatched"),
    }
    core.close()
    return out


def _column_names_from_recovery(recovery: dict[str, Any]) -> list[str]:
    names = []
    for item in recovery.get("available_columns") or []:
        text = str(item)
        names.append(text.split(" (", 1)[0])
    return names


def _referenced_columns(args: dict[str, Any]) -> set[str]:
    found = {str(item) for item in args.get("columns") or []}
    for item in args.get("where") or []:
        if isinstance(item, dict) and item.get("column"):
            found.add(str(item["column"]))
        elif isinstance(item, (list, tuple)) and item:
            found.add(str(item[0]))
    found.update(str(item) for item in args.get("group_by") or [])
    for item in args.get("measures") or []:
        column = item.get("column") if isinstance(item, dict) else (item[1] if isinstance(item, (list, tuple)) and len(item) == 2 else None)
        if column:
            found.add(str(column))
    for item in args.get("sort") or []:
        column = item.get("column") or item.get("key") if isinstance(item, dict) else (item[0] if isinstance(item, (list, tuple)) and item else None)
        if column:
            found.add(str(column))
    return found


def query_replay(call: LogCall) -> dict[str, Any]:
    args = call.args
    collection_name = str(args.get("collection") or "")
    available_collections = set(KNOWN_COLLECTIONS)
    if call.code == "unknown_collection":
        available = _column_names_from_recovery(call.recovery)
        if available:
            # This recovery field is mislabeled in the old envelope: for unknown_collection it held collection ids.
            available_collections = set(available)
    if collection_name not in available_collections:
        return {"valid": False, "code": "unknown_collection", "detail": f"unknown collection {collection_name!r}; available: {sorted(available_collections)}"}

    recovered = set(_column_names_from_recovery(call.recovery)) if call.code == "unknown_column" else set()
    names = recovered or (BASE_COLUMNS | _referenced_columns(args))
    collection = Collection(
        id=collection_name,
        kind="grid",
        label=collection_name,
        columns=[{"id": name, "label": name} for name in sorted(names)],
        rows=[],
        coverage={"seen": 0, "total": 0, "complete": True, "state": "empty"},
    )
    scope = args.get("scope", "visible")
    if scope not in {"visible", "loaded", "traverse"}:
        return {"valid": False, "code": "invalid_argument", "detail": "scope must be visible, loaded or traverse"}
    max_pages = args.get("max_pages", 20)
    if isinstance(max_pages, bool) or not isinstance(max_pages, int) or not 1 <= max_pages <= 100:
        return {"valid": False, "code": "invalid_argument", "detail": "max_pages must be an integer between 1 and 100"}
    try:
        validate_query_plan(
            collection,
            list(args.get("columns") or []),
            list(args.get("where") or []),
            list(args.get("group_by") or []),
            list(args.get("measures") or []),
            list(args.get("sort") or []),
            args.get("limit"),
        )
    except QueryError as exc:
        return {"valid": False, "code": exc.code, "detail": exc.detail}
    return {"valid": True, "code": "", "detail": ""}


def classify_error(call: LogCall, action_results: dict[tuple[str, int], dict[str, Any]], query_results: dict[tuple[str, int], dict[str, Any]]) -> tuple[str, str]:
    key = (call.file, call.n)
    replay = action_results.get(key) or query_results.get(key)
    if "scrollWidth" in call.detail:
        if call.name == "act":
            return "now fixed", "null-safe extraction; if a post-dispatch read still fails the receipt is 'sent, result pending' and does not invite a repeat"
        return "now fixed", "null-safe extraction removes the scrollWidth browser error from traversal reads"
    if call.code in {"stale_revision", "stale_ref"}:
        return "now fixed", "correct fail-closed behavior is retained; recovery now explicitly reports dispatched=false and replay dispatches zero times"
    if call.code == "unknown_surface":
        return "still failing", "URL/current-surface routing is part of the later snapshot-first surface redesign, not step 1"
    if call.name == "act" and replay is not None and not replay["valid"]:
        return "now a clear validation error", replay["detail"]
    if call.name == "query" and replay is not None and not replay["valid"]:
        return "now a clear validation error", replay["detail"]
    if call.code in {"invalid_argument", "invalid_query", "unknown_column", "unknown_collection", "unknown_root"}:
        return "now a clear validation error", call.detail
    return "still failing", "no step-1 contract change covers this envelope"


def render_report(calls: list[LogCall], action_results: dict[tuple[str, int], dict[str, Any]], query_results: dict[tuple[str, int], dict[str, Any]], stale_control: dict[str, Any]) -> str:
    errors = [call for call in calls if call.is_error]
    classifications = [classify_error(call, action_results, query_results) for call in errors]
    counts = {
        "now fixed": sum(1 for status, _ in classifications if status == "now fixed"),
        "now a clear validation error": sum(1 for status, _ in classifications if status == "now a clear validation error"),
        "still failing": sum(1 for status, _ in classifications if status == "still failing"),
    }
    valid_actions = sum(1 for item in action_results.values() if item["valid"])
    valid_queries = sum(1 for item in query_results.values() if item["valid"])
    invalid_action_dispatches = sum(item["dispatches"] for item in action_results.values() if not item["valid"])
    one_dispatch = sum(1 for item in action_results.values() if item["valid"] and item["dispatches"] == 1)

    lines = [
        "# Step 1 replay: smoke16 payload validation",
        "",
        "Replay is offline and uses the exact logged payloads. For schema-valid ref actions, only the dead historical ref is substituted with a fresh fake-surface ref before counting dispatch; validation itself runs before substitution.",
        "",
        "## Summary",
        "",
        f"- Act payloads: {valid_actions}/{len(action_results)} valid under the discriminated union; {one_dispatch} valid payloads dispatched exactly once; invalid payloads dispatched {invalid_action_dispatches} times in total.",
        f"- Query payloads: {valid_queries}/{len(query_results)} valid under preflight plan validation; malformed plans are rejected before any pager dispatch.",
        f"- Stale-action control: {stale_control['dispatches']} dispatches, error `{stale_control['code']}`, recovery reports `dispatched={stale_control['reported']}`.",
        f"- Historical error envelopes: {counts['now fixed']} now fixed, {counts['now a clear validation error']} now clear validation errors, {counts['still failing']} still failing.",
        "",
        "## Error-envelope ledger",
        "",
        "| Envelope | Tool | Historical error | Step-1 status | Evidence |",
        "|---|---|---|---|---|",
    ]
    for call, (status, evidence) in zip(errors, classifications):
        old = f"`{call.code}` {call.detail}".replace("|", "\\|")
        new = evidence.replace("|", "\\|")
        lines.append(f"| {call.location} | {call.name} | {old} | {status} | {new} |")

    lines.extend(["", "## Payloads now rejected by validation", "", "| Payload | Tool | Validation error |", "|---|---|---|"])
    for key, item in sorted(action_results.items()):
        if not item["valid"]:
            call = next(call for call in calls if (call.file, call.n) == key)
            lines.append(f"| {call.location} | act | {item['detail'].replace('|', '\\|')} |")
    for key, item in sorted(query_results.items()):
        if not item["valid"]:
            call = next(call for call in calls if (call.file, call.n) == key)
            lines.append(f"| {call.location} | query | `{item['code']}` {item['detail'].replace('|', '\\|')} |")

    lines.extend([
        "",
        "## Notes",
        "",
        "- `fixed` for stale revisions/refs means the unsafe action is still refused, as required; the fixed part is the authoritative no-dispatch receipt.",
        "- Query replay cannot reconstruct columns that were never logged. For historically successful queries it treats the payload-referenced columns as present; where the old error carried `available_columns`, replay uses that exact header set.",
        "- `unknown_surface` remains assigned to the later snapshot-first surface-routing redesign.",
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--logs", type=Path, default=DEFAULT_LOGS)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    calls = read_calls(args.logs)
    action_results = {
        (call.file, call.n): action_replay(call.args.get("action") or {})
        for call in calls
        if call.name == "act"
    }
    query_results = {
        (call.file, call.n): query_replay(call)
        for call in calls
        if call.name == "query"
    }
    control = stale_dispatch_control()
    report = render_report(calls, action_results, query_results, control)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report, encoding="utf-8")
    print(f"wrote {args.out}")
    print(f"actions valid: {sum(item['valid'] for item in action_results.values())}/{len(action_results)}")
    print(f"queries valid: {sum(item['valid'] for item in query_results.values())}/{len(query_results)}")
    print(f"stale control dispatches: {control['dispatches']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
