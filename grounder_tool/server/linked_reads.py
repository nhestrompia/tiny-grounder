"""Bounded same-origin reads behind row links for read_rows."""

from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import urldefrag, urljoin, urlparse

from grounder.records import Collection, Page
from grounder_tool.server.errors import ServerError
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.semantic import canonical_label

LINKED_MAX_ROWS = 20
LINKED_MAX_TEXT_CHARS = 100
LINKED_TIME_BUDGET_SECONDS = 12.0
LINKED_FETCH_TIMEOUT_SECONDS = 1.5
LINKED_MAX_SNIPPETS = 2

_ACTION_LINK_RE = re.compile(
    r"(?:\b(?:log\s*out|sign\s*out|delete|remove|cancel|checkout|approve|unsubscribe|buy|purchase|place\s+order|submit|confirm|transfer|send)\b)"
    r"|(?:\b(?:add|save)\b[^\n]{0,24}\b(?:cart|basket|wishlist)\b)"
    r"|(?:\b(?:cart|basket|wishlist)\b[^\n]{0,24}\b(?:add|save)\b)",
    re.I,
)


def validate_linked_input(linked: Any, *, sql: Any = None, group_by: Any = None, measures: Any = None) -> str | None:
    """Validate the optional linked-page literal text probe."""
    if linked is None:
        return None
    if not isinstance(linked, str):
        raise ServerError("invalid_argument", "linked must be a string of literal text to find on linked pages")
    text = " ".join(linked.split())
    if not text:
        raise ServerError("invalid_argument", "linked must not be empty")
    if len(text) > LINKED_MAX_TEXT_CHARS:
        raise ServerError("invalid_argument", f"linked must be at most {LINKED_MAX_TEXT_CHARS} characters")
    if sql not in (None, ""):
        raise ServerError("invalid_argument", "linked cannot be combined with sql reads")
    if group_by not in (None, "", []):
        raise ServerError("invalid_argument", "linked cannot be combined with group_by reads")
    if measures not in (None, "", []):
        raise ServerError("invalid_argument", "linked cannot be combined with aggregate reads")
    if not [part for part in text.split("|") if part.strip()]:
        raise ServerError("invalid_argument", "linked must contain non-empty literal text")
    return text


def linked_terms(text: str) -> list[str]:
    terms: list[str] = []
    for part in str(text or "").split("|"):
        term = " ".join(part.split())
        if term and term not in terms:
            terms.append(term)
    return terms


def _origin(url: str) -> tuple[str, str, int | None]:
    parsed = urlparse(url)
    return parsed.scheme, parsed.hostname or "", parsed.port


def _primary_link_cell(row: Any, columns: list[dict[str, Any]]) -> Any:
    linked = [cell for cell in row.cells if cell.href]
    if not linked:
        return None
    labels = {column.get("id"): canonical_label(str(column.get("label") or column.get("id") or "")) for column in columns}
    action = next((cell for cell in linked if "action" in labels.get(cell.column, "") or "operations" in labels.get(cell.column, "")), None)
    if action is not None:
        return action
    title = next((cell for cell in linked if cell.column == "title"), None)
    return title or linked[0]


def action_like_link(href: str, label: str, safety_policy: SafetyPolicy | None = None) -> bool:
    """Conservative side-effect guard for GET-able row links."""
    parsed = urlparse(href)
    path_text = f"{parsed.path} {parsed.query}"
    label_text = canonical_label(label)
    target_text = canonical_label(path_text)
    if _ACTION_LINK_RE.search(label_text) or _ACTION_LINK_RE.search(target_text):
        return True
    if safety_policy is not None:
        # Reuse the deployment-configured action vocabulary, but only for exact whole-word/phrase rules.
        return safety_policy.match(f"{label_text} {target_text}", surface_kind="web") is not None
    return False


def _error_text(item: dict[str, Any]) -> str:
    status = item.get("status")
    error = str(item.get("error") or "fetch failed")
    if status and not error.startswith(f"HTTP {status}"):
        return f"HTTP {status}: {error}"
    return error[:160]


def attach_linked_results(
    adapter: Any,
    surface: str,
    page: Page,
    merged: Collection,
    rows: list[Any],
    row_keys: list[Any],
    links: dict[str, str],
    linked_text: str,
    *,
    safety_policy: SafetyPolicy | None = None,
    max_rows: int = LINKED_MAX_ROWS,
    time_budget_seconds: float = LINKED_TIME_BUDGET_SECONDS,
) -> tuple[list[dict[str, Any]], str]:
    """Return one explicit result per projected row, plus a note when rows were unchecked."""
    started = time.monotonic()
    row_count = len(rows)
    aligned: list[dict[str, Any] | None] = [None] * row_count
    rows_by_key = {str(row.key): row for row in merged.rows}
    candidates: list[dict[str, Any]] = []
    unchecked_beyond_limit = max(0, row_count - max_rows)
    unchecked_time = 0

    for index in range(row_count):
        key_item = row_keys[index] if index < len(row_keys) else None
        if index >= max_rows:
            aligned[index] = {"unchecked": f"only the first {max_rows} returned rows are checked"}
            continue
        if time.monotonic() - started >= time_budget_seconds:
            unchecked_time += 1
            aligned[index] = {"unchecked": "linked-page time budget was exhausted"}
            continue
        if isinstance(key_item, list) or key_item is None:
            aligned[index] = {"skipped": "row has no single linked page"}
            continue
        key = str(key_item)
        href = links.get(key)
        row = rows_by_key.get(key)
        if not href or row is None:
            aligned[index] = {"skipped": "row has no linked page"}
            continue
        absolute = urljoin(page.url, href)
        if _origin(absolute) != _origin(page.url):
            aligned[index] = {"skipped": "cross-origin link not fetched"}
            continue
        cell = _primary_link_cell(row, merged.columns or [])
        label = str(getattr(cell, "text", "") or "")
        if action_like_link(absolute, label, safety_policy):
            aligned[index] = {"skipped": "action-like link not fetched"}
            continue
        fetch_url = urldefrag(absolute)[0]
        candidates.append({"row": index, "url": fetch_url})

    outcomes_by_row: dict[int, dict[str, Any]] = {}
    unique_urls: list[str] = []
    rows_by_url: dict[str, list[int]] = {}
    for candidate in candidates:
        rows_by_url.setdefault(candidate["url"], []).append(candidate["row"])
        if candidate["url"] not in unique_urls:
            unique_urls.append(candidate["url"])

    fetch_error: str | None = None
    fetched_by_url: dict[str, dict[str, Any]] = {}
    attempted_urls: set[str] = set()
    if unique_urls and not hasattr(adapter, "fetch_linked_text"):
        fetch_error = "linked page fetching is unavailable on this surface"
        attempted_urls.update(unique_urls)
    elif unique_urls:
        position = 0
        while position < len(unique_urls):
            remaining = time_budget_seconds - (time.monotonic() - started)
            if remaining <= 0.2:
                break
            batch = unique_urls[position:position + 8]
            attempted_urls.update(batch)
            try:
                fetched = adapter.fetch_linked_text(
                    surface,
                    batch,
                    linked_terms(linked_text),
                    concurrency=len(batch),
                    timeout_seconds=min(LINKED_FETCH_TIMEOUT_SECONDS, max(0.25, remaining)),
                )
                for url, item in zip(batch, fetched):
                    fetched_by_url[url] = item
            except Exception as exc:  # transport failure is per-row evidence, never a silent no-match
                fetch_error = str(exc)[:160]
            position += len(batch)

    for url in unique_urls:
        item = fetched_by_url.get(url)
        if item is None:
            if url not in attempted_urls:
                outcome = {"unchecked": "linked-page time budget was exhausted"}
            else:
                outcome = {"error": fetch_error or "linked page fetch did not complete"}
        elif item.get("ok"):
            outcome = {"matches": [str(part)[:160] for part in (item.get("matches") or [])[:LINKED_MAX_SNIPPETS]]}
        else:
            outcome = {"error": _error_text(item)}
        for row_index in rows_by_url.get(url, []):
            outcomes_by_row[row_index] = outcome

    for candidate in candidates:
        aligned[candidate["row"]] = outcomes_by_row.get(candidate["row"], {"unchecked": "linked-page time budget was exhausted"})
        if aligned[candidate["row"]].get("unchecked"):
            unchecked_time += 1

    out = [item or {"unchecked": "linked page was not checked"} for item in aligned]
    notes = []
    if unchecked_beyond_limit:
        notes.append(f"{unchecked_beyond_limit} returned rows were not checked because at most {max_rows} linked pages are checked")
    if unchecked_time:
        notes.append(f"{unchecked_time} returned rows were not checked because the {int(time_budget_seconds)} second linked-page time budget was exhausted")
    return out, "; ".join(notes)
