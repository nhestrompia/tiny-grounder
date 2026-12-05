"""Read-only SQLite querying over rows extracted from one collection."""

from __future__ import annotations

import re
import sqlite3
import time
from datetime import date, datetime, time as time_of_day
from decimal import Decimal
from typing import Any

from grounder.records import Collection
from grounder_tool.query.schema import column_specs, row_contexts
from grounder_tool.query.values import analyze_columns, decimal_output, typed_value
from grounder_tool.server.errors import ServerError

MAX_SQL_ROWS = 1000
MAX_SQL_STEPS = 200_000
MAX_SQL_SECONDS = 2.0
MAX_SQL_CELL_CHARS = 500
_RESERVED = {
    "abort", "action", "add", "after", "all", "alter", "analyze", "and", "as", "asc", "attach",
    "before", "begin", "between", "by", "cascade", "case", "cast", "check", "collate", "column",
    "commit", "conflict", "constraint", "create", "cross", "current", "database", "default", "delete",
    "desc", "distinct", "drop", "each", "else", "end", "escape", "except", "exists", "filter",
    "following", "for", "foreign", "from", "full", "glob", "group", "having", "if", "ignore",
    "immediate", "in", "index", "inner", "insert", "instead", "intersect", "into", "is", "isnull",
    "join", "key", "left", "like", "limit", "match", "natural", "no", "not", "nothing", "notnull",
    "null", "of", "offset", "on", "or", "order", "outer", "over", "partition", "plan", "pragma",
    "preceding", "primary", "query", "raise", "range", "recursive", "references", "regexp", "reindex",
    "release", "rename", "replace", "restrict", "right", "rollback", "row", "rows", "savepoint",
    "schema", "select", "set", "table", "temp", "temporary", "then", "ties", "to", "transaction",
    "trigger", "unbounded", "union", "unique", "update", "using", "vacuum", "values", "view",
    "virtual", "when", "where", "window", "with", "without",
}


def sql_name(value: Any, *, fallback: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "_", str(value or "").casefold()).strip("_")
    text = re.sub(r"_+", "_", text) or fallback
    if text[0].isdigit():
        text = f"t_{text}"
    if text in _RESERVED:
        text = f"t_{text}"
    return text


def _unique_names(raw: list[str], fallback: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for index, value in enumerate(raw, 1):
        base = sql_name(value, fallback=f"{fallback}_{index}")
        name = base
        suffix = 2
        while name in seen:
            name = f"{base}_{suffix}"
            suffix += 1
        seen.add(name)
        out.append(name)
    return out


def _sqlite_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return decimal_output(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, (date, time_of_day)):
        return value.isoformat()
    if isinstance(value, bool):
        return int(value)
    return value


def _column_mapping(collection: Collection) -> tuple[list[dict[str, Any]], dict[str, str]]:
    specs = column_specs(collection)
    names = _unique_names([spec["id"] for spec in specs], "column")
    mapping = {spec["id"]: name for spec, name in zip(specs, names)}
    columns = [
        {"id": spec["id"], "label": spec["label"], "sql": mapping[spec["id"]]}
        for spec in specs
    ]
    return columns, mapping


def _typed_rows(collection: Collection, mapping: dict[str, str]) -> tuple[list[list[Any]], dict[str, str]]:
    specs = column_specs(collection)
    contexts = row_contexts(collection)
    infos = analyze_columns(contexts, specs)
    rows: list[list[Any]] = []
    ordered = [spec["id"] for spec in specs]
    for ctx in contexts:
        values = []
        for column in ordered:
            typed = typed_value(ctx, infos[column])
            values.append(_sqlite_value(typed.value))
        rows.append(values)
    types = {mapping[column]: infos[column].kind for column in ordered}
    return rows, types


def _table_names(handle: str, title: str) -> tuple[str, str]:
    table = sql_name(handle, fallback="rows")
    alias = sql_name(title, fallback="rows")
    if alias == table:
        alias = f"{alias}_table" if table != "rows" else "collection_rows"
    return table, alias


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _load_connection(collection: Collection, *, handle: str, title: str) -> tuple[sqlite3.Connection, dict[str, Any]]:
    columns, mapping = _column_mapping(collection)
    rows, types = _typed_rows(collection, mapping)
    table, alias = _table_names(handle, title)
    connection = sqlite3.connect(":memory:")
    names = [mapping[spec["id"]] for spec in column_specs(collection)]
    column_sql = ",".join(_quote(name) for name in names)
    connection.execute(f"CREATE TABLE {_quote(table)} ({column_sql})")
    if rows:
        marks = ",".join("?" for _ in names)
        connection.executemany(f"INSERT INTO {_quote(table)} VALUES ({marks})", rows)
    if alias != table:
        connection.execute(f"CREATE VIEW {_quote(alias)} AS SELECT * FROM {_quote(table)}")
    for column in columns:
        column["type"] = types.get(column["sql"], "null")
    schema = {"table": table, "alias": alias, "tables": sorted({table, alias}), "columns": columns}
    return connection, schema


def _read_only_authorizer(action: int, _arg1: Any, arg2: Any, _db: Any, _source: Any) -> int:
    if action == sqlite3.SQLITE_FUNCTION and str(arg2 or "").casefold() == "load_extension":
        return sqlite3.SQLITE_DENY
    allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
    return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY


def _prepare_connection(connection: sqlite3.Connection, started: float) -> None:
    connection.set_authorizer(_read_only_authorizer)
    steps = 0

    def progress() -> int:
        nonlocal steps
        steps += 1
        if steps > MAX_SQL_STEPS or time.monotonic() - started > MAX_SQL_SECONDS:
            return 1
        return 0

    connection.set_progress_handler(progress, 100)


def _validate_sql_text(sql: str) -> str:
    text = sql.strip()
    if not text:
        raise ServerError("invalid_sql", "sql must be one non-empty SELECT statement")
    first = re.match(r"(?:--[^\n]*\n|/\*.*?\*/|\s)*(with|select)\b", text, re.I | re.S)
    if not first:
        raise ServerError("invalid_sql", "only one read-only SELECT statement is allowed")
    return text


def _example(schema: dict[str, Any]) -> str:
    columns = schema["columns"]
    date_col = next((c["sql"] for c in columns if c["type"] in {"date", "datetime"}), "")
    number_col = next((c["sql"] for c in columns if c["type"] in {"number", "rating"}), "")
    table = schema["alias"]
    if date_col and number_col:
        return f"SELECT {date_col}, SUM({number_col}) AS total FROM {table} GROUP BY {date_col} ORDER BY {date_col} LIMIT 20"
    if number_col:
        return f"SELECT SUM({number_col}) AS total FROM {table}"
    return f"SELECT * FROM {table} LIMIT 20"


def _schema_text(schema: dict[str, Any]) -> str:
    cols = ", ".join(f"{c['sql']} ({c['label']}, {c['type']})" for c in schema["columns"])
    tables = " or ".join(schema["tables"])
    return f"table {tables}; columns: {cols}"


def sql_error(exc: Exception, schema: dict[str, Any], sql: str) -> ServerError:
    example = _example(schema)
    reason = exc.detail if isinstance(exc, ServerError) else f"SQLite rejected the query: {exc}"
    detail = f"{reason}. Use {_schema_text(schema)}. Example: {example}"
    return ServerError(
        "invalid_sql",
        detail,
        {
            "sqlite_error": str(exc),
            "table": schema["table"],
            "alias": schema["alias"],
            "columns": schema["columns"],
            "corrected_call": {"tool": "read_rows", "arguments": {"collection": schema.get("collection"), "sql": example}},
        },
    )


def _output_value(value: Any) -> Any:
    if isinstance(value, bytes):
        return value[:64].hex() + ("…" if len(value) > 64 else "")
    if isinstance(value, str) and len(value) > MAX_SQL_CELL_CHARS:
        return value[:MAX_SQL_CELL_CHARS] + "…"
    return value


def execute_sql(collection: Collection, sql: str, *, handle: str, title: str, max_rows: int = MAX_SQL_ROWS) -> dict[str, Any]:
    """Execute one SELECT over an immutable in-memory copy of collection rows."""
    connection, schema = _load_connection(collection, handle=handle, title=title)
    schema["collection"] = collection.id
    try:
        text = _validate_sql_text(sql)
    except ServerError as exc:
        connection.close()
        raise sql_error(exc, schema, sql) from exc
    started = time.monotonic()
    try:
        _prepare_connection(connection, started)
        cursor = connection.execute(text)
        names = [str(item[0]) for item in (cursor.description or [])]
        rows = [[_output_value(value) for value in row] for row in cursor.fetchmany(max_rows + 1)]
    except (sqlite3.Error, sqlite3.Warning) as exc:
        connection.close()
        raise sql_error(exc, schema, text) from exc
    finally:
        try:
            connection.close()
        except sqlite3.Error:
            pass
    truncated = len(rows) > max_rows
    rows = rows[:max_rows]
    return {
        "columns": names,
        "rows": rows,
        "row_count": len(rows),
        "truncated": truncated,
        "sql": {
            "table": schema["table"],
            "alias": schema["alias"],
            "tables": schema["tables"],
            "columns": schema["columns"],
            "row_limit": max_rows,
            "source_rows": len(collection.rows),
        },
    }
