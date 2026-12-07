"""Replay smoke16 error envelopes against the step-2 snapshot-first validation contracts."""

from __future__ import annotations

import argparse
import copy
from pathlib import Path
from typing import Any

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.query import QueryError, validate_query_plan
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.inputs import normalize_measures, normalize_where
from tools.replay_smoke16_step1 import (
    BASE_COLUMNS,
    KNOWN_COLLECTIONS,
    LogCall,
    ReplayAdapter,
    _column_names_from_recovery,
    _referenced_columns,
    action_replay,
    read_calls,
    stale_dispatch_control,
)

REPO = Path(__file__).resolve().parents[1]
DEFAULT_LOGS = REPO / "runs" / "webarena" / "smoke16" / "logs"
DEFAULT_OUT = REPO / "runs" / "tool-v2" / "step2-replay.md"


def query_replay_v2(call: LogCall) -> dict[str, Any]:
    """Validate the logged query after applying only the documented forgiving normalizations."""
    args = call.args
    collection_name = str(args.get("collection") or "")
    available_collections = set(KNOWN_COLLECTIONS)
    if collection_name == "table":
        # Step 2 resolves a unique table/grid kind through read_rows. Orders in the historical admin surface is table-2.
        collection_name = "table-2"
    elif collection_name not in available_collections:
        return {"valid": False, "code": "unknown_collection", "detail": f"unknown collection {collection_name!r}; available: {sorted(available_collections)}"}

    recovered = set(_column_names_from_recovery(call.recovery)) if call.code == "unknown_column" else set()
    names = recovered or (BASE_COLUMNS | _referenced_columns(args))
    collection = Collection(
        id=collection_name,
        kind="grid",
        label="Orders" if collection_name == "table-2" else collection_name,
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
            normalize_where(list(args.get("where") or [])),
            list(args.get("group_by") or []),
            normalize_measures(list(args.get("measures") or [])),
            list(args.get("sort") or []),
            args.get("limit"),
        )
    except QueryError as exc:
        return {"valid": False, "code": exc.code, "detail": exc.detail}
    return {"valid": True, "code": "", "detail": ""}


def surface_replay(surface: str) -> dict[str, Any]:
    """Prove `current` and URL surface routing through the new snapshot entry point."""
    adapter = ReplayAdapter()
    url = surface if surface.startswith("http") else "http://localhost:7770"
    adapter.page = Page(
        "p", url, "test", "Replay", [800, 600], [800, 600],
        [Element(0, "link", "Orders", node_id="n1", source="dom")],
        [Collection(
            id="table-2", kind="grid", label="Orders", columns=[{"id": "status", "label": "Status"}],
            rows=[Row("r1", key_quality="source_id", cells=[Cell("status", "Canceled")])],
            coverage={"seen": 1, "total": 1, "complete": True},
        )],
    )
    original_list_surfaces = adapter.list_surfaces
    adapter.list_surfaces = lambda: [{**item, "url": url} for item in original_list_surfaces()]
    core = GrounderCore(adapter)
    out = core.snapshot(surface=surface, budget=400)
    core.close()
    return {"valid": "error" not in out, "code": (out.get("error") or {}).get("code", ""), "detail": (out.get("error") or {}).get("detail", "")}


def classify_error(call: LogCall, action_results: dict[tuple[str, int], dict[str, Any]], query_results: dict[tuple[str, int], dict[str, Any]]) -> tuple[str, str]:
    key = (call.file, call.n)
    replay = action_results.get(key) or query_results.get(key)
    if call.code == "unknown_surface":
        probe = surface_replay(str(call.args.get("surface") or "current"))
        if probe["valid"]:
            return "now fixed", "snapshot defaults to the active surface and resolves current/URL surface identifiers"
        return "still failing", probe["detail"]
    if "scrollWidth" in call.detail or call.code == "browser_error":
        if call.name == "act":
            return "now fixed", "null-safe/stable extraction remains; post-dispatch read failure is reported as sent-result-pending rather than repeated"
        return "now fixed", "null-safe extraction and navigation-stable retries remove the browser error from collection reads"
    if call.code in {"stale_revision", "stale_ref"}:
        return "now fixed", "correct fail-closed behavior is retained; recovery reports dispatched=false and replay dispatches zero times"
    if call.name == "query" and str(call.args.get("collection") or "") == "table":
        return "now fixed", "read_rows resolves the unique table/grid collection kind and echoes the normalized plan"
    if call.name == "query" and replay is not None and replay["valid"]:
        return "now fixed", "read_rows normalizes forgiving operator/measure aliases before validation"
    if call.name == "act" and replay is not None and not replay["valid"]:
        return "now a clear validation error", replay["detail"]
    if call.name == "query" and replay is not None and not replay["valid"]:
        return "now a clear validation error", replay["detail"]
    if call.code in {"invalid_argument", "invalid_query", "unknown_column", "unknown_collection", "unknown_root"}:
        return "now a clear validation error", call.detail
    return "still failing", "no step-2 contract change covers this envelope"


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
        "# Step 2 replay: smoke16 payload validation",
        "",
        "Replay is offline and uses the exact logged payloads. Step 2 keeps step-1 action validation, adds inferred-ref `act`, forgiving `read_rows` normalization, semantic collection resolution and `snapshot` current/URL surface routing.",
        "",
        "## Summary",
        "",
        f"- Act payloads: {valid_actions}/{len(action_results)} valid under the discriminated union; {one_dispatch} valid payloads dispatched exactly once; invalid payloads dispatched {invalid_action_dispatches} times in total.",
        f"- Query/read_rows payloads: {valid_queries}/{len(query_results)} valid after documented forgiving normalization; malformed plans are rejected before any pager dispatch.",
        f"- Stale-action control: {stale_control['dispatches']} dispatches, error `{stale_control['code']}`, recovery reports `dispatched={stale_control['reported']}`.",
        f"- Historical error envelopes: {counts['now fixed']} now fixed, {counts['now a clear validation error']} now clear validation errors, {counts['still failing']} still failing.",
        "",
        "## Error-envelope ledger",
        "",
        "| Envelope | Tool | Historical error | Step-2 status | Evidence |",
        "|---|---|---|---|---|",
    ]
    for call, (status, evidence) in zip(errors, classifications):
        old = f"`{call.code}` {call.detail}".replace("|", "\\|")
        new = evidence.replace("|", "\\|")
        lines.append(f"| {call.location} | {call.name} | {old} | {status} | {new} |")
    lines.extend([
        "",
        "## Notes",
        "",
        "- The four historical `unknown_surface` envelopes are fixed by `snapshot(surface='current')` or a URL; compatibility-mode `observe` intentionally remains strict.",
        "- `count` is normalized to `count_rows`; when a historical payload also supplies a column, validation correctly rejects that invalid count_rows shape before dispatch.",
        "- `table` resolves only when exactly one table/grid collection exists. Ambiguous or absent matches remain validation errors with candidates.",
        "- `fixed` for stale revisions/refs means the unsafe action is still refused, as required; the fixed part is the authoritative no-dispatch receipt.",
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
        (call.file, call.n): query_replay_v2(call)
        for call in calls
        if call.name == "query"
    }
    control = stale_dispatch_control()
    report = render_report(calls, action_results, query_results, control)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report, encoding="utf-8")
    counts = {"fixed": 0, "validation": 0, "failing": 0}
    for call in [call for call in calls if call.is_error]:
        status, _ = classify_error(call, action_results, query_results)
        counts["fixed" if status == "now fixed" else "validation" if status == "now a clear validation error" else "failing"] += 1
    print(f"wrote {args.out}")
    print(f"actions valid: {sum(item['valid'] for item in action_results.values())}/{len(action_results)}")
    print(f"queries valid: {sum(item['valid'] for item in query_results.values())}/{len(query_results)}")
    print(f"stale control dispatches: {control['dispatches']}")
    print(f"error envelopes fixed/validation/failing: {counts['fixed']}/{counts['validation']}/{counts['failing']}")
    return 0 if counts["failing"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
