"""Collection schema introspection and row-context construction for typed queries."""

from __future__ import annotations


from grounder.records import Cell, Collection, ColumnSpec, Row

from .base import QueryError, RowCtx, clean_text

def cell_for_column(row: Row, column: str) -> Cell | None:
    return next((cell for cell in row.cells if cell.column == column), None)


def column_specs(collection: Collection) -> list[ColumnSpec]:
    specs: dict[str, ColumnSpec] = {}
    for spec in collection.columns:
        ident = spec.get("id", "")
        if ident and ident not in specs:
            specs[ident] = {**spec, "label": spec.get("label", ident)}
    for row in collection.rows:
        for cell in row.cells:
            if cell.column not in specs:
                specs[cell.column] = {"id": cell.column, "label": cell.column}
    return list(specs.values())


def _available_columns(specs: list[ColumnSpec]) -> list[str]:
    return [f"{s['id']} ({s['label']})" if s["label"] and s["label"] != s["id"] else s["id"] for s in specs]


def canonical_column_name(value: str) -> str:
    """Case/punctuation-insensitive column spelling used only for user-facing resolution."""
    import re

    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).split())


def column_matches(name: str, specs: list[dict[str, str]], *, allow_partial: bool = False) -> tuple[list[dict[str, str]], str]:
    """Return unique structured matches and the match class for one user-facing column spelling.

    Resolution is deliberately ordered: exact id/label first, then punctuation-insensitive equality,
    then a unique containment or token-superset match. It never chooses among tied partial matches.
    """
    raw = clean_text(name)
    wanted = raw.casefold()
    exact = [
        s for s in specs
        if s["id"].casefold() == wanted or s["label"].casefold() == wanted
    ]
    if exact:
        return list({s["id"]: s for s in exact}.values()), "exact"
    canonical = canonical_column_name(raw)
    if not canonical:
        return [], "none"
    equal = [
        s for s in specs
        if canonical_column_name(s["id"]) == canonical or canonical_column_name(s["label"]) == canonical
    ]
    if equal:
        return list({s["id"]: s for s in equal}.values()), "canonical_exact"
    if not allow_partial:
        return [], "none"
    wanted_tokens = set(canonical.split())
    partial = []
    for spec in specs:
        texts = {canonical_column_name(spec["id"]), canonical_column_name(spec["label"])}
        token_match = any(
            wanted_tokens and (wanted_tokens <= set(text.split()) or set(text.split()) <= wanted_tokens)
            for text in texts if text
        )
        containment = any(canonical in text or text in canonical for text in texts if text)
        if token_match or containment:
            partial.append(spec)
    return list({s["id"]: s for s in partial}.values()), "partial"


def resolve_column(name: str, specs: list[dict[str, str]]) -> str:
    matches, _match_class = column_matches(name, specs)
    found = {s["id"]: s for s in matches}
    if len(found) == 1:
        return next(iter(found))
    if len(found) > 1:
        raise QueryError(
            "ambiguous_column",
            f"column name {name!r} matches {sorted(found)}; use a column id",
            _available_columns(specs),
        )
    raise QueryError("unknown_column", f"unknown column {name!r}", _available_columns(specs))


def row_contexts(collection: Collection) -> list[RowCtx]:
    contexts = []
    for index, row in enumerate(collection.rows):
        cells: dict[str, Cell] = {}
        for cell in row.cells:
            cells.setdefault(cell.column, cell)
        contexts.append(RowCtx(index=index, row=row, cells=cells))
    return contexts
