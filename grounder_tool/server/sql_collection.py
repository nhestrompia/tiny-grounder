"""Resolve the intended collection for SQL-first read_rows calls."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from grounder.records import Collection, Page
from grounder_tool.query.schema import column_specs
from grounder_tool.server.errors import ServerError
from grounder_tool.server.refs import SurfaceState
from grounder_tool.server.semantic import canonical_label, semantic_collection_names
from grounder_tool.server.sql_lenient import scan_sql, table_references
from grounder_tool.server.sql_rows import sql_name

Resolver = Callable[[str], tuple[str, dict[str, Any]]]


@dataclass(frozen=True)
class SqlCollectionMatch:
    collection_id: str
    match: dict[str, Any]
    notes: list[dict[str, Any]]


def _tokens(text: str) -> set[str]:
    return {token for token in canonical_label(text).split() if token}


def _singular_tokens(tokens: set[str]) -> set[str]:
    return {token[:-1] if len(token) > 3 and token.endswith("s") else token for token in tokens}


def _title_score(table: str, collection: Collection, semantic: str) -> float:
    wanted = canonical_label(table.replace("_", " "))
    if not wanted:
        return 0.0
    names = {canonical_label(value) for value in (semantic, collection.label, collection.id) if canonical_label(value)}
    if wanted in names:
        return 100.0
    wanted_tokens = _tokens(table.replace("_", " "))
    best = 0.0
    for name in names:
        target = set(name.split())
        if not target:
            continue
        if wanted_tokens <= target or target <= wanted_tokens or _singular_tokens(wanted_tokens) <= _singular_tokens(target) or _singular_tokens(target) <= _singular_tokens(wanted_tokens):
            best = max(best, 78.0)
        overlap = wanted_tokens & target
        if overlap:
            best = max(best, 45.0 * len(overlap) / len(wanted_tokens | target))
    return best


def _column_evidence_score(sql: str, collection: Collection) -> float:
    words = {
        token.value.casefold()
        for token in scan_sql(sql)
        if token.kind in {"word", "identifier"}
    }
    score = 0.0
    for spec in column_specs(collection):
        names = {sql_name(spec["id"], fallback="column"), sql_name(spec["label"], fallback="column")}
        if names & words:
            score += 8.0
            continue
        spec_tokens = set(sql_name(spec["label"], fallback="column").split("_"))
        if spec_tokens and spec_tokens <= words:
            score += 6.0
    return min(score, 24.0)


def collection_sql_score(table: str, sql: str, collection: Collection, semantic: str) -> float:
    return _title_score(table, collection, semantic) + _column_evidence_score(sql, collection)


def _candidate_payloads(page: Page, state: SurfaceState | None, sql: str, scope: str | None) -> list[dict[str, Any]]:
    names = semantic_collection_names(page)
    handles = {collection_id: handle for handle, collection_id in (state.handles.items() if state else [])}
    payloads = []
    for collection in page.collections[:8]:
        handle = handles.get(collection.id, collection.id)
        payloads.append({
            "handle": handle,
            "id": collection.id,
            "title": names.get(collection.id, collection.label),
            "kind": collection.kind,
            "read_rows_call": {
                "tool": "read_rows",
                "arguments": {"collection": handle, "sql": sql, "scope": scope or "traverse"},
            },
        })
    return payloads


def unknown_sql_collection_error(requested: str, table: str, sql: str, page: Page, state: SurfaceState | None, scope: str | None) -> ServerError:
    candidates = _candidate_payloads(page, state, sql, scope)
    open_call = {"tool": "open", "arguments": {"destination": table.replace("_", " ")}} if table else None
    detail = f"unknown collection {requested!r}; no visible collection matches SQL table {table!r}"
    return ServerError(
        "unknown_collection",
        detail,
        {
            "available_collections": candidates,
            "suggested_open_call": open_call,
            "corrected_call": open_call or (candidates[0].get("read_rows_call") if candidates else None),
            "candidates": candidates,
            "action": "open the intended collection first, or copy one available collection read_rows_call",
        },
    )


def _copyable_ambiguous_candidates(ambiguous: list[dict[str, Any]], page: Page, state: SurfaceState | None, sql: str, scope: str | None) -> list[dict[str, Any]]:
    handles = {collection_id: handle for handle, collection_id in (state.handles.items() if state else [])}
    out = []
    for item in ambiguous:
        collection_id = str(item.get("id") or "")
        handle = handles.get(collection_id, collection_id)
        out.append({
            **item,
            "handle": handle,
            "read_rows_call": {"tool": "read_rows", "arguments": {"collection": handle, "sql": sql, "scope": scope or "traverse"}},
        })
    return out


def _try_table_names(names: list[str], resolver: Resolver) -> SqlCollectionMatch | None:
    for name in names:
        try:
            collection_id, match = resolver(name)
        except ServerError:
            continue
        return SqlCollectionMatch(collection_id, match, [])
    return None


def _best_scored_collection(table: str, sql: str, page: Page) -> tuple[Collection | None, list[dict[str, Any]]]:
    names = semantic_collection_names(page)
    scored = []
    for collection in page.collections:
        score = collection_sql_score(table, sql, collection, names.get(collection.id, collection.label))
        if score >= 55.0:
            scored.append((score, collection))
    if not scored:
        return None, []
    scored.sort(key=lambda item: item[0], reverse=True)
    best = scored[0][0]
    winners = [collection for score, collection in scored if score == best]
    if len(winners) != 1 or (len(scored) > 1 and best - scored[1][0] < 8.0):
        return None, [
            {"id": collection.id, "title": names.get(collection.id, collection.label), "score": score}
            for score, collection in scored[:4]
        ]
    return winners[0], []


def resolve_sql_collection(
    page: Page,
    state: SurfaceState | None,
    *,
    requested: str,
    sql: str,
    scope: str | None,
    resolver: Resolver,
) -> SqlCollectionMatch:
    """Resolve an invented collection through the SQL FROM/JOIN table and visible schema evidence."""
    refs = table_references(sql)
    names = list(dict.fromkeys(ref.leaf for ref in refs))
    direct = _try_table_names(names, resolver)
    table = names[0] if names else requested
    if direct is not None:
        direct.notes.append({
            "field": "collection",
            "given": requested,
            "interpreted_as": direct.match.get("name") or direct.collection_id,
            "reason": f"resolved from SQL table {table!r}",
        })
        return direct
    if len(names) == 1:
        collection, ambiguous = _best_scored_collection(names[0], sql, page)
        if collection is not None:
            collection_id, match = resolver(collection.id)
            return SqlCollectionMatch(collection_id, match, [{
                "field": "collection",
                "given": requested,
                "interpreted_as": match.get("name") or collection_id,
                "reason": f"best title/column match for SQL table {names[0]!r}",
            }])
        if ambiguous:
            candidates = _copyable_ambiguous_candidates(ambiguous, page, state, sql, scope)
            raise ServerError(
                "ambiguous_collection",
                f"SQL table {names[0]!r} matches multiple visible collections",
                {"candidates": candidates, "corrected_call": candidates[0]["read_rows_call"], "action": "copy one candidate read_rows_call or pass its handle as collection"},
            )
    raise unknown_sql_collection_error(requested, table, sql, page, state, scope)
