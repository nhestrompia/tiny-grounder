"""Bounded same-origin reads behind row links for read_rows."""

from __future__ import annotations

import math
import re
import statistics
import time
from typing import Any
from urllib.parse import urldefrag, urljoin, urlparse

from grounder.records import Collection, Page
from grounder_tool.server.errors import ServerError
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.semantic import canonical_label, navigation_collection, semantic_collection_names

LINKED_MAX_TEXT_CHARS = 100
LINKED_TIME_BUDGET_SECONDS = 18.0
LINKED_CONCURRENCY = 5
LINKED_MAX_SNIPPETS = 2

_ACTION_VERBS = frozenset(
    "logout logoff signout delete remove destroy cancel checkout approve reject accept decline unsubscribe subscribe buy "
    "purchase submit confirm transfer send pay refund void reorder add cart basket wishlist archive reset clear flush "
    "enable disable activate deactivate toggle execute run vote hold unhold email notify".split()
)
_ACTION_PHRASE_RE = re.compile(r"\b(?:log|sign)\s+(?:out|off)\b|\bplace\s+order\b", re.I)
# A segment such as `delete` or `add-to-cart` names an action; a long slug that merely contains "remove" is an item name.
_ACTION_MAX_WORDS = 3


def validate_linked_input(linked: Any, *, sql: Any = None, group_by: Any = None, measures: Any = None) -> str | None:
    """Validate the optional linked-page literal text probe."""
    if linked is None:
        return None
    if not isinstance(linked, str):
        raise ServerError("invalid_argument", "linked must be a string of literal text to find on linked pages")
    text = " ".join(linked.split())
    if not text:
        raise ServerError("invalid_argument", "linked must not be empty")
    if re.fullmatch(r"<[^<>]{1,30}>", text):
        raise ServerError("invalid_argument", f"replace the {text} placeholder with the literal text to find on linked pages")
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


def row_link_candidates(
    row: Any,
    columns: list[dict[str, Any]],
    *,
    page: Page | None = None,
    page_url: str = "",
    safety_policy: SafetyPolicy | None = None,
    resolve_elements: bool = True,
) -> list[dict[str, Any]]:
    """All link targets in one row, in document order, with per-link action classification.

    Row cells expose only their first href. Live rows additionally retain every row element ref, and
    static rows retain a small per-cell ``state.links`` list. Considering all candidates lets a safe
    detail link win even when an unsafe action link occurs first in the same cell.
    """
    if row is None:
        return []
    base_url = page_url or (getattr(page, "url", "") if page is not None else "")
    cells = list(getattr(row, "cells", []) or [])
    cell_by_ref = {getattr(cell, "ref", None): cell for cell in cells if getattr(cell, "ref", None) is not None}
    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(raw_href: Any, label: Any = "", *, cell: Any = None, element: Any = None) -> None:
        href_text = str(raw_href or "").strip()
        if not href_text:
            return
        absolute = urljoin(base_url, href_text) if base_url else href_text
        if (absolute, href_text) in seen:
            return
        seen.add((absolute, href_text))
        text = str(label or "").strip()
        if not text and cell is not None:
            text = str(getattr(cell, "text", "") or "").strip()
        column = str(getattr(cell, "column", "") or "") if cell is not None else ""
        candidates.append({
            "href": absolute,
            "label": text,
            "cell": cell,
            "column": column,
            "element": element,
            "action": action_like_link(absolute, text, safety_policy),
            "position": len(candidates),
        })

    if page is not None and resolve_elements:
        elements = {element.id: element for element in getattr(page, "elements", []) or []}
        for ref in getattr(row, "actions", []) or []:
            element = elements.get(ref)
            if element is not None and getattr(element, "href", ""):
                add(element.href, element.text, cell=cell_by_ref.get(ref), element=element)

    for cell in cells:
        state = getattr(cell, "state", None)
        if isinstance(state, dict) and isinstance(state.get("links"), list):
            cell_href = str(getattr(cell, "href", "") or "")
            state_links = [item for item in state["links"] if isinstance(item, dict)]
            state_links.sort(key=lambda item: 0 if cell_href and str(item.get("href") or "") == cell_href else 1)
            for item in state_links:
                add(item.get("href"), item.get("text") or item.get("label"), cell=cell)
        if getattr(cell, "href", ""):
            add(cell.href, getattr(cell, "text", ""), cell=cell)
    return candidates


def select_row_link(
    row: Any,
    columns: list[dict[str, Any]],
    *,
    page: Page | None = None,
    page_url: str = "",
    safety_policy: SafetyPolicy | None = None,
    resolve_elements: bool = True,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Choose the safest, most detail-like row link; return it plus every candidate for diagnostics."""
    candidates = row_link_candidates(
        row, columns, page=page, page_url=page_url, safety_policy=safety_policy, resolve_elements=resolve_elements,
    )
    safe = [candidate for candidate in candidates if not candidate["action"]]
    if not safe:
        return None, candidates

    labels = {
        str(column.get("id") or ""): canonical_label(str(column.get("label") or column.get("id") or ""))
        for column in columns
    }

    def is_action_column(candidate: dict[str, Any]) -> bool:
        label = labels.get(candidate.get("column") or "", "")
        return "action" in label or "operations" in label

    def is_detail_label(candidate: dict[str, Any]) -> bool:
        words = canonical_label(candidate.get("label") or "").split()
        return bool({"view", "detail", "details"}.intersection(words))

    for candidate in safe:
        if is_detail_label(candidate):
            return candidate, candidates
    for candidate in safe:
        if candidate.get("column") == "title":
            return candidate, candidates
    for candidate in safe:
        if candidate.get("column") and not is_action_column(candidate):
            return candidate, candidates
    return safe[0], candidates


LISTING_MIN_ROWS = 8


def primary_listing_collection(page: Page) -> Collection | None:
    """The main row collection when the page reads as a listing rather than a detail/specification page."""
    candidates = []
    for collection in page.collections:
        if collection.kind not in {"table", "grid", "cards", "list"} or navigation_collection(collection):
            continue
        total = (collection.coverage or {}).get("total")
        known = max(len(collection.rows), total if isinstance(total, int) and not isinstance(total, bool) else 0)
        pager = collection.pager or {}
        if pager.get("next_ref") is not None or pager.get("prev_ref") is not None or known >= LISTING_MIN_ROWS:
            candidates.append(collection)
    return max(candidates, key=lambda collection: len(collection.rows), default=None)


def paginated_or_long_listing(collection: Collection) -> bool:
    coverage = collection.coverage or {}
    pager = collection.pager or {}
    rows = len(collection.rows)
    seen = coverage.get("seen", rows)
    total = coverage.get("total")
    if pager.get("next_ref") is not None or pager.get("prev_ref") is not None:
        return True
    if coverage.get("complete") is False:
        return True
    if isinstance(total, int) and not isinstance(total, bool) and isinstance(seen, int) and total > seen:
        return True
    pages_expected = coverage.get("pages_expected")
    if isinstance(pages_expected, int) and pages_expected > 1:
        return True
    return rows >= LISTING_MIN_ROWS


def _same_origin_safe_detail_link(page: Page, collection: Collection, safety_policy: SafetyPolicy | None) -> bool:
    for row in collection.rows[:20]:
        choice, _candidates = select_row_link(row, collection.columns, page=page, safety_policy=safety_policy)
        if choice is not None and _origin(str(choice.get("href") or "")) == _origin(page.url):
            return True
    return False


def collection_linked_read_hint(
    page: Page,
    collection: Collection,
    collection_name: str,
    *,
    safety_policy: SafetyPolicy | None = None,
) -> dict[str, Any] | None:
    """A copyable linked-read template for long listings whose rows expose safe detail pages."""
    if not paginated_or_long_listing(collection):
        return None
    if not _same_origin_safe_detail_link(page, collection, safety_policy):
        return None
    return {
        "tool": "read_rows",
        "arguments": {"collection": collection_name or collection.label or collection.id, "scope": "traverse", "linked": "<text>"},
    }


def page_linked_read_hint(page: Page, *, safety_policy: SafetyPolicy | None = None) -> dict[str, Any] | None:
    collection = primary_listing_collection(page)
    if collection is None:
        return None
    names = semantic_collection_names(page)
    return collection_linked_read_hint(
        page, collection, names.get(collection.id) or collection.label or collection.id, safety_policy=safety_policy,
    )


def _names_action(text: str) -> bool:
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    words = canonical_label(re.sub(r"[-_.+%]", " ", spaced)).split()
    if not 0 < len(words) <= _ACTION_MAX_WORDS:
        return False
    return bool(_ACTION_VERBS.intersection(words) or _ACTION_PHRASE_RE.search(" ".join(words)))


def action_like_link(href: str, label: str, safety_policy: SafetyPolicy | None = None) -> bool:
    """Whether a row link looks like it performs an action, so a background GET could change something."""
    parsed = urlparse(href)
    pieces = [*parsed.path.split("/"), *re.split(r"[&=;]", parsed.query)]
    label_is_action = _names_action(label)
    if label_is_action or any(_names_action(piece) for piece in pieces):
        return True
    extra = safety_policy.additional_rules if safety_policy is not None else ()
    return any("web" in rule.surfaces and rule.matches(f"{label} {href}") for rule in extra)

def _error_text(item: dict[str, Any]) -> str:
    status = item.get("status")
    error = str(item.get("error") or "fetch failed")
    if status and not error.startswith(f"HTTP {status}"):
        return f"HTTP {status}: {error}"
    return error[:160]


def _retriable_error_outcome(outcome: dict[str, Any]) -> bool:
    error = str(outcome.get("error") or "").casefold()
    return "timed out" in error or "timeout" in error


def _transient_fetch_item(item: dict[str, Any]) -> bool:
    if item.get("timeout") or item.get("transient"):
        return True
    return _retriable_error_outcome(item)


def _timing_slope(times: list[float]) -> float:
    mean_x = (len(times) - 1) / 2
    mean_y = sum(times) / len(times)
    variance = sum((index - mean_x) ** 2 for index in range(len(times)))
    if not variance or not mean_y:
        return 0.0
    return sum((index - mean_x) * (value - mean_y) for index, value in enumerate(times)) / variance


def _sorted_elapsed_times(items: list[dict[str, Any]]) -> list[float]:
    times: list[float] = []
    for item in items:
        if not isinstance(item, dict) or item.get("ok") is False or item.get("error") or item.get("timeout") or item.get("transient"):
            return []
        value = item.get("elapsed_seconds")
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value <= 0:
            return []
        times.append(float(value))
    return sorted(times)


def _serialized_session_timing(items: list[dict[str, Any]]) -> bool:
    """Whether per-request completion times grow like a server-side session lock."""
    times = _sorted_elapsed_times(items)
    if len(times) < 2 or times[-1] < max(times[0] * 1.5, times[0] + 0.1):
        return False
    if len(times) < 4:
        mean_y = sum(times) / len(times)
        return bool(mean_y and _timing_slope(times) / mean_y >= 0.4)
    # In a long queue even perfectly serial completions can have a small
    # slope relative to the batch mean. Apply the same spread threshold to
    # typical spacing instead, so one slow outlier cannot qualify a batch.
    gaps = [b - a for a, b in zip(times, times[1:])]
    interval = statistics.median(gaps)
    if interval * len(gaps) < max(times[0] * 0.5, 0.1):
        return False
    return sum(0.5 * interval <= gap <= 1.5 * interval for gap in gaps) >= len(gaps) - 1


def _serialized_session_interval(items: list[dict[str, Any]]) -> float:
    times = _sorted_elapsed_times(items)
    if len(times) >= 4:
        return statistics.median(b - a for a, b in zip(times, times[1:]))
    return _timing_slope(times) if len(times) >= 2 else 0.0


def _serialized_session_first_latency(items: list[dict[str, Any]]) -> float:
    times = _sorted_elapsed_times(items)
    return times[0] if times else 0.0


def _serialized_launch_count(
    remaining_seconds: float,
    *,
    first_latency_seconds: float,
    interval_seconds: float,
    max_concurrency: int = LINKED_CONCURRENCY,
) -> int:
    """How many queued serialized requests can reasonably finish inside the remaining budget."""
    if first_latency_seconds <= 0 or interval_seconds <= 0:
        return 0
    count = 0
    for position in range(1, max(1, int(max_concurrency)) + 1):
        expected = first_latency_seconds + (position - 1) * interval_seconds
        if expected * 1.03 + 0.005 <= remaining_seconds:
            count = position
        else:
            break
    return count


def _single_key(item: Any) -> str:
    if isinstance(item, list) or item is None:
        return ""
    return str(item)


def _outcome_key(key: str, page_url: str) -> str:
    """Canonical cursor key for href-keyed rows across live relative and static absolute extraction."""
    if key.startswith(("/", "./", "../")) or re.match(r"^[a-z][a-z0-9+.-]*://", key, re.I):
        return urljoin(page_url, key)
    return key


def _position_ranges(positions: list[int], *, max_chars: int = 140) -> str:
    if not positions:
        return ""
    ranges: list[str] = []
    start = end = positions[0]
    for position in positions[1:]:
        if position == end + 1:
            end = position
            continue
        ranges.append(str(start) if start == end else f"{start}-{end}")
        start = end = position
    ranges.append(str(start) if start == end else f"{start}-{end}")
    text = ", ".join(ranges)
    return text if len(text) <= max_chars else text[:max_chars - 1].rstrip(", ") + "…"


def _linked_coverage(aligned: list[dict[str, Any] | None], row_count: int) -> dict[str, Any]:
    verified = matched = skipped = errors = 0
    for item in aligned[:row_count]:
        if item is None or "unchecked" in item:
            continue
        if "matches" in item:
            verified += 1
            matched += bool(item.get("matches"))
        elif "skipped" in item:
            skipped += 1
        elif "error" in item:
            errors += 1
    unchecked = max(0, row_count - verified - skipped - errors)
    return {
        "returned": row_count,
        "verified": verified,
        "matched": matched,
        "skipped": skipped,
        "errors": errors,
        "unchecked": unchecked,
        "scan_complete": unchecked == 0 and verified == row_count,
    }


def _remembered_outcome(outcome: dict[str, Any], rows: list[Any], index: int) -> dict[str, Any]:
    out = dict(outcome)
    if out.get("matches") and index < len(rows):
        out["values"] = rows[index]
    return out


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
    max_rows: int | None = None,
    time_budget_seconds: float = LINKED_TIME_BUDGET_SECONDS,
    prior_outcomes: dict[str, dict[str, Any]] | None = None,
    return_state: bool = False,
    resolve_elements: bool = True,
) -> tuple[list[dict[str, Any]], str] | tuple[list[dict[str, Any]], str, dict[str, Any], dict[str, dict[str, Any]]]:
    """Return one explicit result per projected row, plus a note when rows were unchecked."""
    started = time.monotonic()
    row_count = len(rows)
    aligned: list[dict[str, Any] | None] = [None] * row_count
    rows_by_key = {str(row.key): row for row in merged.rows}
    remembered = dict(prior_outcomes or {})
    outcomes: dict[str, dict[str, Any]] = dict(remembered)
    pending: list[int] = []

    for index in range(row_count):
        key = _single_key(row_keys[index] if index < len(row_keys) else None)
        scan_key = _outcome_key(key, page.url) if key else ""
        remembered_outcome = remembered.get(scan_key) or (remembered.get(key) if key else None)
        if scan_key and remembered_outcome:
            if _retriable_error_outcome(remembered_outcome):
                outcomes.pop(scan_key, None)
                outcomes.pop(key, None)
                pending.append(index)
            else:
                aligned[index] = _remembered_outcome(remembered_outcome, rows, index)
        else:
            pending.append(index)

    limited = max_rows is not None
    selected = set(pending[:max_rows] if limited else pending)
    unchecked_beyond_limit = max(0, len(pending) - len(selected))
    unchecked_time = 0
    unchecked_fetch = 0
    candidates: list[dict[str, Any]] = []

    for index in sorted(selected):
        if time.monotonic() - started >= time_budget_seconds:
            unchecked_time += 1
            aligned[index] = {"unchecked": "linked-page time budget was exhausted"}
            continue
        key = _single_key(row_keys[index] if index < len(row_keys) else None)
        scan_key = _outcome_key(key, page.url) if key else ""
        if not key:
            outcome = {"skipped": "row has no single linked page"}
            aligned[index] = outcome
            continue
        row = rows_by_key.get(key)
        choice, row_candidates = select_row_link(
            row,
            merged.columns or [],
            page=page,
            page_url=page.url,
            safety_policy=safety_policy,
            resolve_elements=resolve_elements,
        ) if row is not None else (None, [])
        fallback = links.get(key)
        if fallback:
            fallback_absolute = urljoin(page.url, fallback)
            if not any(candidate["href"] == fallback_absolute for candidate in row_candidates):
                fallback_candidate = {
                    "href": fallback_absolute,
                    "label": "",
                    "cell": None,
                    "column": "",
                    "element": None,
                    "action": action_like_link(fallback_absolute, "", safety_policy),
                    "position": len(row_candidates),
                }
                row_candidates.append(fallback_candidate)
                if choice is None and not fallback_candidate["action"]:
                    choice = fallback_candidate
        if row is None or not row_candidates:
            outcome = {"skipped": "row has no linked page"}
            aligned[index] = outcome
            outcomes[scan_key] = {k: v for k, v in outcome.items() if k != "values"}
            continue
        if choice is None:
            outcome = {"skipped": "action-like link not fetched"}
            aligned[index] = outcome
            outcomes[scan_key] = {k: v for k, v in outcome.items() if k != "values"}
            continue
        absolute = choice["href"]
        if _origin(absolute) != _origin(page.url):
            outcome = {"skipped": "cross-origin link not fetched"}
            aligned[index] = outcome
            outcomes[scan_key] = {k: v for k, v in outcome.items() if k != "values"}
            continue
        if choice.get("action") or action_like_link(absolute, str(choice.get("label") or ""), safety_policy):
            outcome = {"skipped": "action-like link not fetched"}
            aligned[index] = outcome
            outcomes[scan_key] = {k: v for k, v in outcome.items() if k != "values"}
            continue
        fetch_url = urldefrag(absolute)[0]
        candidates.append({"row": index, "url": fetch_url, "key": scan_key})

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
        adaptive = bool(getattr(adapter, "linked_fetch_reports_timing", False))
        probing = adaptive
        serialized = False
        serialized_first_latency = 0.0
        serialized_interval = 0.0
        while position < len(unique_urls):
            remaining = time_budget_seconds - (time.monotonic() - started)
            if remaining <= 0.2:
                break
            if serialized:
                batch_size = _serialized_launch_count(
                    remaining,
                    first_latency_seconds=serialized_first_latency,
                    interval_seconds=serialized_interval,
                    max_concurrency=LINKED_CONCURRENCY,
                )
                if batch_size <= 0:
                    break
            else:
                batch_size = min(2 if probing else LINKED_CONCURRENCY, LINKED_CONCURRENCY)
            batch = unique_urls[position:position + batch_size]
            if not batch:
                break
            attempted_urls.update(batch)
            try:
                fetched = adapter.fetch_linked_text(
                    surface,
                    batch,
                    linked_terms(linked_text),
                    concurrency=len(batch),
                    timeout_seconds=max(0.05, remaining * 0.98),
                )
                fetched = list(fetched)
                for url, item in zip(batch, fetched):
                    fetched_by_url[url] = item
                if adaptive and len(fetched) == len(batch) and _serialized_session_timing(fetched):
                    serialized = True
                    serialized_first_latency = max(serialized_first_latency, _serialized_session_first_latency(fetched))
                    serialized_interval = max(serialized_interval, _serialized_session_interval(fetched))
                probing = False
            except Exception as exc:  # an adapter/transport failure is retryable cursor state, not row evidence
                fetch_error = str(exc)[:160]
                probing = False
                serialized = False
            position += len(batch)

    for url in unique_urls:
        item = fetched_by_url.get(url)
        if item is None:
            if url not in attempted_urls:
                outcome = {"unchecked": "linked-page time budget was exhausted"}
            elif fetch_error == "linked page fetching is unavailable on this surface":
                outcome = {"error": fetch_error}
            else:
                outcome = {"unchecked": (fetch_error or "linked page fetch did not complete")[:160]}
        elif item.get("ok"):
            outcome = {"matches": [str(part)[:160] for part in (item.get("matches") or [])[:LINKED_MAX_SNIPPETS]]}
        elif _transient_fetch_item(item):
            outcome = {"unchecked": _error_text(item)}
        else:
            outcome = {"error": _error_text(item)}
        for row_index in rows_by_url.get(url, []):
            outcomes_by_row[row_index] = outcome

    for candidate in candidates:
        row_index = candidate["row"]
        base = outcomes_by_row.get(row_index, {"unchecked": "linked-page time budget was exhausted"})
        outcome = _remembered_outcome(base, rows, row_index)
        aligned[row_index] = outcome
        if outcome.get("unchecked"):
            if outcome.get("unchecked") == "linked-page time budget was exhausted":
                unchecked_time += 1
            else:
                unchecked_fetch += 1
        else:
            outcomes[candidate["key"]] = {k: v for k, v in outcome.items() if k != "values"}

    coverage = _linked_coverage(aligned, row_count)
    touched = [index for index, item in enumerate(aligned) if item is not None]
    last_touched = max(touched, default=-1)
    out = [item or {"unchecked": "linked page was not checked"} for item in aligned[:last_touched + 1]]
    notes = []
    if unchecked_beyond_limit:
        notes.append(f"{unchecked_beyond_limit} returned rows were not checked because only {max_rows} unchecked rows are scanned per read; continue the cursor")
    if unchecked_time:
        notes.append(f"{unchecked_time} returned rows were not checked because the linked-page time budget was exhausted")
    if unchecked_fetch:
        notes.append(f"{unchecked_fetch} returned rows were not checked because linked-page fetches timed out or did not complete")
    unverified = [index + 1 for index, item in enumerate(aligned[:row_count]) if item is None or "matches" not in item]
    if len(unverified) == 1:
        notes.append(f"row {unverified[0]} was not verified")
    elif unverified:
        notes.append(f"rows {_position_ranges(unverified)} were not verified")
    note = "; ".join(notes)
    if return_state:
        return out, note, coverage, outcomes
    return out, note


# Superlatives that select one item by an attribute. Time words map to a date probe; the rest name their attribute
# in the next word ("largest capacity", "most storage").
_TIME_CUE_RE = re.compile(r"\b(?:most\s+recent(?:ly)?|newest|latest|oldest|earliest|first\s+released|last\s+released|released|release\s+date)\b", re.I)
_RANK_CUE_RE = re.compile(
    r"\b(?:most|least|highest|lowest|largest|biggest|smallest|fewest|longest|shortest|heaviest|lightest|best|maximum|minimum|max|min)\s+([a-z][a-z-]{2,})",
    re.I,
)
_RANK_ALIASES = {"rated": "rating", "reviewed": "review", "expensive": "price", "priced": "price", "costly": "price", "sold": "quantity"}
_RANK_SKIP_WORDS = frozenset("of the a an one item items product products thing things for in on".split())


def _label_stems(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", canonical_label(text))
    return {word[:-1] if len(word) > 3 and word.endswith("s") else word for word in words}


def rank_attribute_term(intent: str, fields: list[str]) -> str | None:
    """The attribute a ranking intent selects by, when none of the listing's fields shows it; else None."""
    text = " ".join(str(intent or "").split())
    if not text:
        return None
    shown = set().union(*(_label_stems(field) for field in fields)) if fields else set()
    if _TIME_CUE_RE.search(text):
        if not shown.intersection({"date", "year", "released", "release", "time", "added", "created", "updated"}):
            return "date"
        return None
    match = _RANK_CUE_RE.search(text)
    if match is None:
        return None
    word = match.group(1).casefold()
    if word in _RANK_SKIP_WORDS:
        return None
    stem = word[:-1] if len(word) > 3 and word.endswith("s") else word
    stem = _RANK_ALIASES.get(stem, stem)
    if stem in shown:
        return None
    return word


def rank_linked_hint(
    page: Page, collection: Collection, collection_name: str, intent: str, *, safety_policy: SafetyPolicy | None = None,
) -> dict[str, Any] | None:
    """A linked read over the shown candidates when the request ranks by an attribute the listing does not show."""
    fields = [str(column.get("label") or column.get("id") or "") for column in collection.columns or []]
    term = rank_attribute_term(intent, fields)
    if term is None or not collection.rows or not _same_origin_safe_detail_link(page, collection, safety_policy):
        return None
    return {
        "note": f"the listing does not show '{term}'; read it from each candidate's own page, then open the chosen item",
        "call": {"tool": "read_rows", "arguments": {"collection": collection_name or collection.label or collection.id, "linked": term}},
    }
