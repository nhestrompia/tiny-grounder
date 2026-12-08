"""Platform-neutral, budgeted rendering of collection rows plus the ordinary page digest.

Token accounting uses the shared approximation `est_tokens(text) = ceil(len(text) / TOKEN_CHARS)`.
It is deliberately character-based rather than model-tokenizer-based so web and native renderings have
identical, deterministic costs.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from math import ceil
from typing import Any, Callable

from grounder.features import content_tokens, query_tokens
from grounder.records import Cell, Collection, Page, Row
from grounder_tool.pager import pager_next

TOKEN_CHARS = 3.5

FREE_TEXT_COLUMNS = {"content", "description", "review", "comment", "message", "details", "summary"}
PROTECTED_COLUMNS = {"key", "rating", "author", "name", "price", "id", "date", "status"}
def est_tokens(text: str) -> int:
    """Approximate tokens as ceil(characters / 3.5), the one estimator used by every view."""
    return ceil(len(text) / 3.5)


@dataclass
class View:
    text: str
    tokens: int
    shown: dict[str, list[str]] = field(default_factory=dict)
    omitted: dict[str, int] = field(default_factory=dict)


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + ("…" if limit else "")


def _cell_text(cell: Cell) -> str:
    if "percent" in cell.state and "of" in cell.state:
        try:
            percent = float(cell.state["percent"])
            total = float(cell.state["of"])
            if total:
                return f"{percent * total / 100:g}/{total:g}"
        except (TypeError, ValueError):
            pass
    if cell.text:
        return " ".join(cell.text.split())
    if cell.value is not None:
        return f"{cell.value:g}"
    if "checked_of" in cell.state:
        try:
            checked, total = cell.state["checked_of"]
            return f"{checked}/{total}"
        except (TypeError, ValueError):
            pass
    if "checked" in cell.state:
        return "checked" if cell.state["checked"] else "unchecked"
    return ""


def _goal_words(goal: str) -> frozenset[str]:
    return query_tokens(goal)


def _column_goal_match(label: str, goal: str) -> bool:
    words = content_tokens(label)
    return bool(words & _goal_words(goal))


def _free_column(column: dict[str, str]) -> bool:
    ident = column.get("id", "").casefold()
    label = column.get("label", "").casefold()
    return ident in FREE_TEXT_COLUMNS or label in FREE_TEXT_COLUMNS


def _protected_column(column: dict[str, str], goal: str) -> bool:
    ident = column.get("id", "").casefold()
    label = column.get("label", "")
    return ident in PROTECTED_COLUMNS or _column_goal_match(label or ident, goal)


def _choose_columns(collection: Collection, goal: str) -> tuple[list[str], list[str]]:
    """All columns, then free-text columns longest first when reduction is needed.

    The key is not a collection column, so it can never be dropped. Goal-matching and semantically
    identifying columns are protected. The returned second list is the deterministic drop order.
    """
    columns = [c.get("id", "") for c in collection.columns]
    if not columns and collection.rows:
        columns = list(dict.fromkeys(cell.column for row in collection.rows for cell in row.cells))
    by_id = {c.get("id", ""): c for c in collection.columns}
    droppable = []
    for column in columns:
        spec = by_id.get(column, {"id": column, "label": column})
        if not _free_column(spec) or _protected_column(spec, goal):
            continue
        widest = max((len(_cell_text(next((c for c in row.cells if c.column == column), Cell(column))))
                      for row in collection.rows), default=len(spec.get("label", column)))
        droppable.append((widest, len(spec.get("label", column)), column))
    order = [column for *_sizes, column in sorted(droppable, reverse=True)]
    return columns, order


def _column_widths(collection: Collection, columns: list[str]) -> dict[str, int]:
    widths: dict[str, int] = {}
    specs = {c.get("id", ""): c for c in collection.columns}
    for column in columns:
        longest = max((len(_cell_text(cell)) for row in collection.rows for cell in row.cells
                       if cell.column == column), default=0)
        spec = specs.get(column, {"id": column, "label": column})
        if _free_column(spec):
            # A free-text column earns its place by preserving a useful snippet, not one or two characters.
            widths[column] = min(max(longest, 1), 60)
        elif not _protected_column(spec, ""):
            # Titles and similar semi-structured text are truncatable, so reserve a bounded snippet.
            widths[column] = min(longest, 36)
        else:
            widths[column] = longest
    return widths


def _fit_columns(collection: Collection, columns: list[str], drop_order: list[str], row_width: int,
                 rows: list[Row]) -> tuple[list[str], list[str]]:
    """Drop free-text columns, widest first, when their useful minimum width cannot fit the row width."""
    kept = list(columns)
    dropped: list[str] = []
    key_width = max((len(row.key) for row in rows), default=8)
    for column in drop_order:
        widths = _column_widths(collection, kept)
        required = key_width + sum(widths.values()) + len(kept)  # one separator per field after the key
        if required <= row_width or column not in kept:
            break
        kept.remove(column)
        dropped.append(column)
    return kept, dropped


def _row_cells(row: Row, columns: list[str]) -> dict[str, str]:
    by_column: dict[str, str] = {}
    for cell in row.cells:
        if cell.column in columns and cell.column not in by_column:
            by_column[cell.column] = _cell_text(cell)
    return {column: by_column.get(column, "") for column in columns}


def _row_text(row: Row) -> str:
    return " ".join(_cell_text(c) for c in row.cells)


def _selector_score(selector: Any, collection: Collection, row: Row | None = None) -> float:
    if row is None:
        if hasattr(selector, "score_collection"):
            return float(selector.score_collection(collection))
        try:
            return float(selector(collection, None))
        except TypeError:
            return float(selector(collection))
    if hasattr(selector, "score_row"):
        return float(selector.score_row(collection, row))
    try:
        return float(selector(collection, row))
    except TypeError:
        return float(selector(row))


def _lexical_collection_match(collection: Collection, goal: str) -> bool:
    q = _goal_words(goal)
    if not q:
        return False
    own = content_tokens(" ".join([collection.label, *(c.get("label", "") for c in collection.columns)]))
    if own & q:
        return True
    return any(content_tokens(_row_text(row)) & q for row in collection.rows[:20])


def _unclipped_row_line(row: Row, columns: list[str]) -> str:
    values = _row_cells(row, columns)
    return "|".join([row.key, *(values[c] for c in columns)])


def _make_row_line(row: Row, columns: list[str], width: int) -> str:
    values = _row_cells(row, columns)
    line = _unclipped_row_line(row, columns)
    if len(line) <= width:
        return line
    free_ids = [c for c in columns if c in FREE_TEXT_COLUMNS and values.get(c)]
    if not free_ids:
        # Free text is inferred from column labels elsewhere too; as a final fallback trim only the longest
        # non-protected-looking trailing value. Protected values are never cut before free text.
        free_ids = [c for c in reversed(columns)
                    if c not in PROTECTED_COLUMNS and values.get(c)]
    overflow = len(line) - width
    for column in sorted(free_ids, key=lambda c: -len(values[c])):
        if overflow <= 0:
            break
        current = values[column]
        keep = max(0, len(current) - overflow - 1)
        replacement = _clip(current, keep)
        overflow -= len(current) - len(replacement)
        values[column] = replacement
    line = "|".join([row.key, *(values[c] for c in columns)])
    if len(line) > width:
        # One oversize row remains atomic but must still respect the budget. Trim free-text columns harder,
        # then as an unavoidable last resort cut the complete line at the boundary. This branch is only for
        # rows whose mandatory cells alone exceed the available width.
        for column in sorted(free_ids, key=lambda c: -len(values[c])):
            values[column] = _clip(values[column], max(8, width // max(1, len(columns))))
        line = "|".join([row.key, *(values[c] for c in columns)])
    return line if len(line) <= width else _clip(line, width)


def _coverage_text(collection: Collection, start: int, end: int) -> str:
    state = collection.coverage.get("state")
    if state == "loading":
        return "loading"
    if state == "empty" or (not collection.rows and collection.coverage.get("total") == 0):
        return "empty | complete"
    total = collection.coverage.get("total")
    total_text = str(total) if total is not None else "?"
    text = f"rows {start}-{end} of {total_text}"
    if collection.coverage.get("complete", True) and end >= len(collection.rows):
        return f"{text} | complete"
    next_ref = pager_next(collection) or ""
    return f"{text} | next={next_ref}" if next_ref != "" else text


def _collection_render(
    collection: Collection,
    handle: str,
    rows: list[Row],
    columns: list[str],
    dropped: list[str],
    width: int,
    positions: list[int] | None = None,
) -> tuple[list[str], int]:
    """Render selected rows as atomically as `width` permits; returns lines and character cost."""
    labels = {c.get("id", ""): c.get("label", c.get("id", "")) for c in collection.columns}
    head_bits = [handle]
    if collection.label:
        head_bits.append(collection.label)
    if positions is None:
        positions = list(range(1, len(rows) + 1))
    start = min(positions, default=0)
    end = max(positions, default=0)
    head_bits.extend([collection.kind, _coverage_text(collection, start, end)])
    if dropped:
        head_bits.append("cols dropped: " + ", ".join(labels.get(c, c) for c in dropped))
    if any(len(_unclipped_row_line(row, columns)) > width for row in rows):
        head_bits.append(f"cells clipped: use read_rows {handle}")
    header = "[" + " | ".join(head_bits) + "]"
    schema = "#key|" + "|".join(labels.get(c, c) for c in columns)
    lines = [header, schema]
    for row in rows:
        lines.append(_make_row_line(row, columns, width))
    return lines, sum(len(line) + 1 for line in lines)


def _digest_without(page: Page, goal: str, char_budget: int, excluded_ids: set[int]) -> str:
    if char_budget < 40:
        return ""
    from grounder_tool.digest import observe
    from grounder_tool.rankers import ExactRanker

    filtered = replace(page, elements=[e for e in page.elements if e.id not in excluded_ids])
    # observe() accounts in ceil(chars/4). Convert this renderer's character budget into that unit so both
    # budgets mean the same number of characters even though views reports tokens with ceil(chars/3.5).
    digest_budget = int(char_budget // 4)
    if digest_budget <= 0:
        return ""
    text = observe(filtered, goal, ExactRanker(), budget=digest_budget)
    text = text.replace(
        "call find(query) for others or inspect(id) for detail",
        "call find(query) for others or observe(view=full, root=<ref>) for detail",
    )
    digest_lines = text.splitlines()
    while digest_lines and (digest_lines[0].startswith("url: ") or digest_lines[0].startswith("title: ")):
        digest_lines.pop(0)
    return "\n".join(digest_lines)


def _header_lines(page: Page, char_budget: int) -> list[str]:
    """URL/title (or app/window) lines, clipped when a tiny budget cannot hold the full locator."""
    if page.url.startswith("ax://"):
        line = f"app: {page.site} | window: {page.title}"
        return [_clip(line, char_budget)]
    url_cap = max(12, min(len(page.url), int(char_budget * 0.55) - 5))
    url = _clip(page.url, url_cap)
    title_cap = max(0, char_budget - len(f"url: {url}") - len("title: ") - 2)
    title = _clip(page.title, min(len(page.title), title_cap))
    lines = [f"url: {url}", f"title: {title}"]
    while sum(len(line) + 1 for line in lines) > char_budget and len(lines) == 2:
        if len(title) > 8:
            title = _clip(title, max(8, len(title) - 12))
            lines[1] = f"title: {title}"
        elif len(url) > 8:
            url = _clip(url, max(8, len(url) - 12))
            lines[0] = f"url: {url}"
        else:
            return [_clip(f"url: {page.url} title: {page.title}", char_budget)]
    return lines


def render(page: Page, goal: str, budget_tokens: int, selector: Callable | Any | None = None) -> View:
    """Render `page` within `budget_tokens`, keeping every shown collection row on one atomic line.

    `selector` may be a callable `(collection, row) -> score` or an object with `score_collection` and
    `score_row`; row scores select rows while preserving their original page order.
    """
    char_budget = max(0, int(budget_tokens * 3.5))
    lines: list[str] = _header_lines(page, char_budget)
    used = sum(len(line) + 1 for line in lines)
    shown: dict[str, list[str]] = {}
    omitted: dict[str, int] = {}
    excluded: set[int] = set()

    indexed = list(enumerate(page.collections))
    if selector is not None:
        indexed.sort(key=lambda pair: (-_selector_score(selector, pair[1], None), pair[0]))
    else:
        indexed.sort(key=lambda pair: (not _lexical_collection_match(pair[1], goal), pair[0]))
    collections = [collection for _pos, collection in indexed]

    for index, collection in enumerate(collections, 1):
        rows = list(collection.rows)
        if not rows and collection.coverage.get("state") not in {"loading", "empty"}:
            continue
        ranked_positions = list(range(len(rows)))
        if selector is not None:
            scored = sorted(((-_selector_score(selector, collection, row), pos)
                             for pos, row in enumerate(rows)), key=lambda x: (x[0], x[1]))
            # Selection follows score order; output is restored to page order below so skipped rows
            # remain visible in the key sequence and the omission count.
            ranked_positions = [pos for _score, pos in scored]

        all_columns, drop_order = _choose_columns(collection, goal)
        columns = list(all_columns)
        handle = f"C{index}"
        # Rows are compact but not starved by an attempt to show every row: long free text is clipped to
        # a per-row width first. Columns are dropped when they cannot keep a useful minimum snippet.
        row_width = max(160, min(240, char_budget // 4 if char_budget else 160))
        columns, dropped = _fit_columns(collection, columns, drop_order, row_width, rows)
        original_positions = {id(row): pos for pos, row in enumerate(collection.rows, 1)}

        def render_rows(candidate: list[Row], cols: list[str], dropped_cols: list[str]) -> tuple[list[str], int]:
            positions = [original_positions.get(id(row), 0) for row in candidate]
            return _collection_render(collection, handle, candidate, cols, dropped_cols, row_width, positions)

        # Long page locators consume real budget. Before dropping a content column, narrow rows so at
        # least the first row plus its omission handle can fit in what the header leaves behind.
        _empty_body, initial_base = render_rows([], columns, dropped)
        available_width = char_budget - used - initial_base - 46
        row_width = max(80, min(row_width, available_width))
        columns = list(all_columns)
        columns, dropped = _fit_columns(collection, columns, drop_order, row_width, rows)

        def admit(cols: list[str], dropped_cols: list[str]) -> tuple[list[int], int, int]:
            """Greedily admit row positions in ranked order; returns positions, row cost and base cost."""
            _empty_body, base = render_rows([], cols, dropped_cols)
            costs = {pos: len(_make_row_line(row, cols, row_width)) + 1 for pos, row in enumerate(rows)}
            chosen: list[int] = []
            row_cost = 0
            for pos in ranked_positions:
                projected = len(chosen) + 1
                reserve = 45 if len(rows) > projected else 8
                if used + base + row_cost + costs[pos] + reserve <= char_budget:
                    chosen.append(pos)
                    row_cost += costs[pos]
                elif selector is None:
                    break
            return chosen, row_cost, base

        chosen_positions, _row_cost, _base_cost = admit(columns, dropped)

        # If not even one row fits, drop any remaining free-text columns in deterministic order and retry.
        # Ordinary content columns are clipped before this point; this is for genuinely wide grids.
        while not chosen_positions and len(dropped) < len(drop_order):
            dropped = drop_order[: len(dropped) + 1]
            columns = [c for c in all_columns if c not in dropped]
            chosen_positions, _row_cost, _base_cost = admit(columns, dropped)

        chosen_rows = [rows[pos] for pos in sorted(chosen_positions)]
        body, cost = render_rows(chosen_rows, columns, dropped)
        if not chosen_rows or used + cost > char_budget:
            omitted[collection.id] = len(rows)
            continue
        lines.extend(body)
        used += cost
        keys = [row.key for row in chosen_rows]
        shown[collection.id] = keys
        omitted_count = len(collection.rows) - len(chosen_rows)
        if omitted_count:
            handle_note = f"expand {handle}"
            next_ref = pager_next(collection) or ""
            if next_ref != "":
                handle_note += f" / next={next_ref}"
            line = f"(+{omitted_count} rows omitted: {handle_note})"
            if used + len(line) + 1 <= char_budget:
                lines.append(line)
                used += len(line) + 1
        omitted[collection.id] = omitted_count
        for row in chosen_rows:
            excluded.update(cell.ref for cell in row.cells if cell.ref is not None)
            excluded.update(row.actions)
        if used >= char_budget:
            break

    remaining = char_budget - used
    digest = _digest_without(page, goal, remaining, excluded)
    digest_cost = len(digest) + len("--- other controls ---") + 2 if digest else 0
    if digest and digest_cost <= remaining:
        lines.extend(["--- other controls ---", digest])
    text = "\n".join(lines)
    return View(text=text, tokens=est_tokens(text), shown=shown, omitted=omitted)
