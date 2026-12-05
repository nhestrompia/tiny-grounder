"""Conservative SQL identifier recovery for one-collection row queries.

The tokenizer is small by design: it recognizes enough SQL surface syntax to rewrite identifiers outside
strings and comments. It never parses or evaluates expressions; SQLite remains the authoritative engine.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SqlToken:
    kind: str
    raw: str
    value: str
    start: int
    end: int


def _word_char(ch: str) -> bool:
    return ch.isalnum() or ch in {"_", "$"}


def _scan_quoted(sql: str, index: int) -> tuple[SqlToken, int]:
    opener = sql[index]
    close = "]" if opener == "[" else opener
    cursor = index + 1
    while cursor < len(sql):
        if sql[cursor] == close:
            if close != "]" and sql[cursor + 1 : cursor + 2] == close:
                cursor += 2
                continue
            break
        cursor += 1
    end = min(cursor + 1, len(sql))
    raw = sql[index:end]
    value = raw[1:-1].replace(close * 2, close) if end - index >= 2 else ""
    kind = "string" if opener == "'" else "identifier"
    return SqlToken(kind, raw, value, index, end), end


def _scan_word(sql: str, index: int) -> tuple[SqlToken, int]:
    end = index + 1
    while end < len(sql) and _word_char(sql[end]):
        end += 1
    raw = sql[index:end]
    return SqlToken("word", raw, raw, index, end), end


def _scan_number(sql: str, index: int) -> tuple[SqlToken, int]:
    end = index + 1
    while end < len(sql) and (sql[end].isdigit() or sql[end] == "."):
        end += 1
    raw = sql[index:end]
    return SqlToken("number", raw, raw, index, end), end


def scan_sql(sql: str) -> list[SqlToken]:
    tokens: list[SqlToken] = []
    index = 0
    while index < len(sql):
        ch = sql[index]
        if ch.isspace():
            index += 1
        elif sql.startswith("--", index):
            end = sql.find("\n", index + 2)
            index = len(sql) if end < 0 else end + 1
        elif sql.startswith("/*", index):
            end = sql.find("*/", index + 2)
            index = len(sql) if end < 0 else end + 2
        elif ch in {"'", '"', "`"} or ch == "[":
            token, index = _scan_quoted(sql, index)
            tokens.append(token)
        elif ch.isalpha() or ch == "_":
            token, index = _scan_word(sql, index)
            tokens.append(token)
        elif ch.isdigit():
            token, index = _scan_number(sql, index)
            tokens.append(token)
        else:
            tokens.append(SqlToken("punct", ch, ch, index, index + 1))
            index += 1
    return tokens


@dataclass(frozen=True)
class TableReference:
    name: str
    start: int
    end: int

    @property
    def leaf(self) -> str:
        return self.name.split(".")[-1]


def table_references(sql: str) -> list[TableReference]:
    tokens = scan_sql(sql)
    refs: list[TableReference] = []
    for index, token in enumerate(tokens):
        if token.kind != "word" or token.value.casefold() not in {"from", "join"}:
            continue
        cursor = index + 1
        if cursor >= len(tokens) or tokens[cursor].raw == "(":
            continue
        if tokens[cursor].kind not in {"word", "identifier"}:
            continue
        start = tokens[cursor].start
        end = tokens[cursor].end
        parts = [tokens[cursor].value]
        while cursor + 2 < len(tokens) and tokens[cursor + 1].raw == "." and tokens[cursor + 2].kind in {"word", "identifier"}:
            parts.append(tokens[cursor + 2].value)
            end = tokens[cursor + 2].end
            cursor += 2
        refs.append(TableReference(".".join(parts), start, end))
    return refs


def quote_identifier(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def replace_spans(sql: str, replacements: list[tuple[int, int, str]]) -> str:
    out = sql
    for start, end, replacement in sorted(replacements, reverse=True):
        out = out[:start] + replacement + out[end:]
    return out


def derived_table_names(sql: str) -> set[str]:
    """Names defined by `name AS (subquery)`; they are local tables, not invented collection spellings."""
    tokens = scan_sql(sql)
    names = set()
    for index, token in enumerate(tokens[:-2]):
        if token.kind not in {"word", "identifier"}:
            continue
        if tokens[index + 1].value.casefold() == "as" and tokens[index + 2].raw == "(":
            names.add(token.value.casefold())
            continue
        if tokens[index + 1].raw != "(":
            continue
        depth = 0
        close = index + 1
        while close < len(tokens):
            depth += tokens[close].raw == "("
            depth -= tokens[close].raw == ")"
            if depth == 0:
                break
            close += 1
        if close + 2 < len(tokens) and tokens[close + 1].value.casefold() == "as" and tokens[close + 2].raw == "(":
            names.add(token.value.casefold())
    return names


def rewrite_single_unknown_table(sql: str, schema: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Map one invented table spelling to the one collection table being queried."""
    valid = {str(name).casefold() for name in schema.get("tables") or ()} | derived_table_names(sql)
    refs = table_references(sql)
    unknown: dict[str, list[TableReference]] = {}
    for ref in refs:
        if ref.leaf.casefold() not in valid and ref.name.casefold() not in valid:
            unknown.setdefault(ref.name.casefold(), []).append(ref)
    if len(unknown) != 1:
        return sql, []
    original, occurrences = next(iter(unknown.items()))
    table = str(schema.get("table") or "rows")
    replacements = [(ref.start, ref.end, quote_identifier(table)) for ref in occurrences]
    note = {
        "field": "sql.table",
        "given": occurrences[0].name,
        "interpreted_as": table,
        "reason": "one unknown FROM/JOIN table in a one-collection query",
    }
    return replace_spans(sql, replacements), [note]


def replace_identifier(sql: str, old: str, new: str) -> str:
    """Replace identifier tokens outside strings/comments without touching function names or aliases."""
    tokens = scan_sql(sql)
    wanted = old.casefold()
    replacements: list[tuple[int, int, str]] = []
    for index, token in enumerate(tokens):
        if token.kind not in {"word", "identifier"} or token.value.casefold() != wanted:
            continue
        previous = tokens[index - 1].value.casefold() if index and tokens[index - 1].kind == "word" else ""
        next_raw = tokens[index + 1].raw if index + 1 < len(tokens) else ""
        if previous == "as" or next_raw == "(":
            continue
        replacements.append((token.start, token.end, quote_identifier(new)))
    return replace_spans(sql, replacements)


def _tokens(value: str) -> set[str]:
    words = re.split(r"[_\W]+", value.casefold())
    return {word for word in words if word}


def _singulars(tokens: set[str]) -> set[str]:
    return {token[:-1] if len(token) > 3 and token.endswith("s") else token for token in tokens}


def column_match_score(name: str, column: str, all_columns: list[str]) -> float:
    wanted_raw = name.casefold()
    column_raw = column.casefold()
    if wanted_raw == column_raw:
        return 100.0
    wanted = _tokens(wanted_raw)
    target = _tokens(column_raw)
    if not wanted or not target:
        return 0.0
    score = difflib.SequenceMatcher(None, wanted_raw, column_raw).ratio() * 55.0
    if wanted <= target or _singulars(wanted) <= _singulars(target):
        score = max(score, 90.0)
    elif target <= wanted or _singulars(target) <= _singulars(wanted):
        score = max(score, 72.0)
    overlap = wanted & target
    if overlap:
        token_counts = {token: sum(token in _tokens(item) for item in all_columns) for token in overlap}
        if any(count == 1 for count in token_counts.values()):
            score = max(score, 78.0)
        score = max(score, 35.0 + 30.0 * len(overlap) / len(wanted | target))
    if wanted_raw in column_raw or column_raw in wanted_raw:
        score = max(score, 68.0)
    return score


def ranked_column_matches(name: str, columns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sql_names = [str(column.get("sql") or column.get("id") or "") for column in columns]
    ranked = []
    for column in columns:
        sql_name = str(column.get("sql") or column.get("id") or "")
        score = column_match_score(name, sql_name, sql_names)
        if score > 0:
            ranked.append({**column, "score": round(score, 2)})
    return sorted(ranked, key=lambda item: (-item["score"], str(item.get("sql") or "")))


def clear_column_match(name: str, columns: list[dict[str, Any]]) -> dict[str, Any] | None:
    ranked = ranked_column_matches(name, columns)
    if not ranked or ranked[0]["score"] < 72.0:
        return None
    tied = [item for item in ranked if item["score"] == ranked[0]["score"]]
    if len(tied) != 1:
        return None
    if len(ranked) > 1 and ranked[0]["score"] - ranked[1]["score"] < 8.0 and ranked[0]["score"] < 88.0:
        return None
    return ranked[0]


def missing_column_name(exc: Exception) -> str:
    match = re.search(r"no such column:\s*([^\s]+)", str(exc), re.I)
    if not match:
        return ""
    return str(match.group(1)).strip('"`[]').split(".")[-1]
