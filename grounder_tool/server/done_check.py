"""Optional self-checks for terminal done calls.

The checks are deliberately conservative: they use only compact data already returned by the session,
never task gold data, and block at most once per core instance (enforced by the caller).
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urldefrag, urljoin, urlparse

from grounder.records import Collection, Page
from grounder_tool.server.linked_reads import page_linked_read_hint, primary_listing_collection
from grounder_tool.server.refs import SurfaceState
from grounder_tool.server.semantic import active_view_state, canonical_navigation_hint, infer_breadcrumb, navigation_collection, navigation_edges, observable_navigation_edges, view_control_state

MAX_EVIDENCE_KEYS = 4096
MAX_ENTRIES_PER_KEY = 3
MAX_ATOMS = 32
MAX_ISSUES = 4
MAX_KEY_CHARS = 160
MAX_SCALAR_CHARS = 320
MAX_DUPLICATE_RECEIPTS = 4
MAX_DUPLICATE_VALUES_PER_RECEIPT = 128
MAX_DETAIL_ORIGINS = 8
MAX_DETAIL_PAGES = 8
MAX_VISITED_PAGES = 256
MAX_MENU_SUGGESTIONS = 6

_NUMBER_TEXT_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_WORD_RE = re.compile(r"[a-z0-9]+")
_SPACE_RE = re.compile(r"\s+")
_CURRENCY_OR_PERCENT_RE = re.compile(r"(?:^[^\w\s+-]{0,3}\s*|\s*[%€£¥]\s*$)")
_NUMERIC_TOKEN_RE = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)")
_SORT_CLAIM_RE = re.compile(
    r"\b(?:sorted|ordered)\s+by\s+(?:"
    r"(?P<field_dir>[a-z][a-z0-9_-]*(?:\s+[a-z][a-z0-9_-]*){0,3}?)"
    r"\s+(?P<direction>ascending|descending|asc|desc)\b|"
    r"(?P<field>[a-z][a-z0-9_-]*(?:\s+[a-z][a-z0-9_-]*){0,3}?)(?=$|[,.;:!?)\]])"
    r")",
    re.IGNORECASE,
)
_FILTER_CLAIM_RE = re.compile(
    r"\b(?:filtered\s+by|filter(?:ed)?\s+(?:to|by)|with\s+filters?)\s+"
    r"(?P<filter>[a-z0-9][a-z0-9 _$.:/-]{0,50}?)(?=$|[,.;:!?)\]])",
    re.IGNORECASE,
)
_DESTINATION_CLAIM_RE = re.compile(
    r"\b(?:on|at)\s+the\s+(?P<dest>[a-z0-9][a-z0-9 &'_-]{0,45}?)\s+page\b|"
    r"\b(?:opened|reached|navigated\s+to|went\s+to)\s+(?:the\s+)?"
    r"(?P<dest2>[a-z0-9][a-z0-9 &'_-]{0,45}?)(?:\s+page)?(?=$|[,.;:!?)\]])",
    re.IGNORECASE,
)
_LIST_SPLIT_RE = re.compile(r"\s*[;\n]\s*|(?<!\d),(?!\d{3}\b)\s*")

_SKIP_KEYS = {
    "act_call", "arguments", "budget", "call", "continuation", "continuation_action",
    "coverage_guidance", "corrected_call", "image", "image_base64", "interpreted_as",
    "next", "next_call", "link_hint", "recovery", "retry", "view",
}
_STOP_TOKENS = {"a", "an", "and", "by", "for", "from", "in", "of", "on", "the", "to", "with"}
_GENERIC_DESTINATION_TOKENS = {"page", "site", "website"}
_EVIDENCE_KINDS = {"act", "find", "observe", "open", "query", "read_rows", "run", "snapshot", "wait_for"}


@dataclass
class EvidenceEntry:
    display: str
    source: str
    incomplete: bool = False
    coverage: dict[str, Any] | None = None
    collection: str = ""
    next_call: dict[str, Any] | None = None
    derived: bool = False
    ranked_partial: bool = False


def _fold_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value)).casefold()
    text = _SPACE_RE.sub(" ", text).strip()
    return text.strip("\"'`“”‘’()[]{}<>.;:!?")


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return Decimal(str(value))
    if not isinstance(value, str):
        return None
    text = _fold_text(value).replace(",", "").strip()
    if len(text) > 2 and text[0] in "+-" and not (text[1].isdigit() or text[1] == "."):
        text = text[0] + _CURRENCY_OR_PERCENT_RE.sub("", text[1:]).strip()
    else:
        text = _CURRENCY_OR_PERCENT_RE.sub("", text).strip()
    text = re.sub(r"^(?:usd|eur|gbp|jpy|aud|cad|chf|cny)\s+", "", text)
    text = re.sub(r"\s+(?:usd|eur|gbp|jpy|aud|cad|chf|cny)$", "", text)
    if not _NUMBER_TEXT_RE.fullmatch(text):
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _number_key(value: Any) -> str:
    number = _decimal(value)
    if number is None:
        return ""
    if not number:
        return "n:0"
    canonical = format(number.normalize(), "f")
    if "." in canonical:
        canonical = canonical.rstrip("0").rstrip(".")
    return "n:" + canonical


def _text_key(value: Any) -> str:
    text = _fold_text(value)
    if not text:
        return ""
    return "t:" + text[:MAX_KEY_CHARS]


def _value_keys(value: Any) -> list[str]:
    number = _number_key(value)
    if number:
        return [number]
    if isinstance(value, str) or (isinstance(value, (int, float)) and not isinstance(value, bool)):
        text = _text_key(value)
        if text:
            return [text]
    return []


def _display(value: Any) -> str:
    if isinstance(value, str):
        text = _SPACE_RE.sub(" ", value).strip()
    else:
        text = str(value)
    return text[:100]


def _compact_coverage(coverage: dict[str, Any] | None) -> dict[str, Any]:
    if not coverage:
        return {}
    return {
        key: coverage[key]
        for key in ("seen", "total", "matched", "complete", "query_sufficient", "best_first_definitive", "definitive_for", "population_scope")
        if coverage.get(key) is not None
    }


def _copy_call(call: Any) -> dict[str, Any] | None:
    if not isinstance(call, dict) or not isinstance(call.get("tool"), str):
        return None
    arguments = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
    return {"tool": call["tool"], "arguments": dict(arguments)}


class EvidenceIndex:
    """Bounded normalized scalar evidence observed in successful tool envelopes."""

    def __init__(self, max_keys: int = MAX_EVIDENCE_KEYS) -> None:
        self.max_keys = max_keys
        self.values: OrderedDict[str, list[EvidenceEntry]] = OrderedDict()
        self.duplicate_receipts: list[dict[str, str]] = []

    def add(
        self,
        value: Any,
        *,
        source: str,
        incomplete: bool = False,
        coverage: dict[str, Any] | None = None,
        collection: str = "",
        next_call: dict[str, Any] | None = None,
        derived: bool = False,
        ranked_partial: bool = False,
    ) -> None:
        if isinstance(value, str) and len(value) > MAX_SCALAR_CHARS:
            return
        keys = _value_keys(value)
        if not keys:
            return
        entry = EvidenceEntry(
            display=_display(value), source=source, incomplete=incomplete,
            coverage=_compact_coverage(coverage), collection=collection,
            next_call=_copy_call(next_call), derived=derived, ranked_partial=ranked_partial,
        )
        for key in keys:
            bucket = self.values.get(key)
            if bucket is None:
                self.values[key] = [entry]
            else:
                if not any(item.display == entry.display and item.source == entry.source for item in bucket):
                    bucket.append(entry)
                    del bucket[:-MAX_ENTRIES_PER_KEY]
                self.values.move_to_end(key)
        while len(self.values) > self.max_keys:
            self.values.popitem(last=False)

    def _exact(self, atom: Any) -> list[EvidenceEntry]:
        entries: list[EvidenceEntry] = []
        for key in _value_keys(atom):
            entries.extend(self.values.get(key) or [])
        return entries

    @staticmethod
    def _phrase_inside(needle: str, haystack: str) -> bool:
        if len(needle) < 3 or len(haystack) < 3 or needle == haystack:
            return False
        pattern = r"(?<![\w])" + re.escape(needle) + r"(?![\w])"
        return re.search(pattern, haystack, re.IGNORECASE) is not None

    def match(self, atom: Any) -> list[EvidenceEntry]:
        entries = self._exact(atom)
        if entries or _decimal(atom) is not None or not isinstance(atom, str):
            return _dedupe_entries(entries)
        for token in _NUMERIC_TOKEN_RE.finditer(atom.replace(",", "")):
            entries.extend(self.values.get(_number_key(token.group(0))) or [])
        if entries:
            return _dedupe_entries(entries)
        atom_text = _text_key(atom)[2:]
        if len(atom_text) < 3:
            return []
        for key, bucket in self.values.items():
            if not key.startswith("t:"):
                continue
            evidence_text = key[2:]
            if self._phrase_inside(atom_text, evidence_text) or self._phrase_inside(evidence_text, atom_text):
                entries.extend(bucket)
        return _dedupe_entries(entries)

    def examples(self, limit: int = 3) -> list[str]:
        out: list[str] = []
        for bucket in reversed(list(self.values.values())):
            for entry in reversed(bucket):
                if entry.display and entry.display not in out:
                    out.append(entry.display)
                if len(out) >= limit:
                    return out
        return out

    def add_envelope(self, kind: str, data: Any) -> None:
        """Index one compact returned envelope without treating suggestions as observations."""
        if kind not in _EVIDENCE_KINDS or not isinstance(data, dict):
            return
        coverage = data.get("coverage") if isinstance(data.get("coverage"), dict) else {}
        is_read = kind in {"query", "read_rows"} or bool(coverage and isinstance(data.get("rows"), list))
        ranked_partial = bool(is_read and not coverage.get("complete", True) and not coverage.get("query_sufficient") and coverage.get("best_first_definitive"))
        incomplete = bool(is_read and not coverage.get("complete", True) and not coverage.get("query_sufficient") and not ranked_partial)
        collection = str(
            data.get("collection")
            or (data.get("source_collection") or {}).get("id")
            or (data.get("scope") or {}).get("collection")
            or ""
        )
        guidance = data.get("coverage_guidance") if isinstance(data.get("coverage_guidance"), dict) else {}
        continuation = data.get("continuation") if isinstance(data.get("continuation"), dict) else {}
        next_call = guidance.get("next_call") or continuation.get("next_call")
        context = {
            "source": kind or "tool", "incomplete": incomplete, "coverage": coverage,
            "collection": collection, "next_call": next_call, "ranked_partial": ranked_partial,
        }
        self._walk(data, context)
        self._derived_row_values(data, context)
        if kind in {"query", "read_rows"} and isinstance(data.get("rows"), list):
            self._remember_duplicate_receipt(data)

    def _remember_duplicate_receipt(self, data: dict[str, Any]) -> None:
        """Remember duplicated row values from a small window of recent row reads."""
        rows = data.get("rows")
        groups = data.get("duplicate_rows")
        receipt: dict[str, str] = {}
        if isinstance(rows, list) and isinstance(groups, list):
            for group in groups[:8]:
                if not isinstance(group, list) or len(group) < 2:
                    continue
                index = next((item for item in group if isinstance(item, int) and not isinstance(item, bool) and 0 <= item < len(rows)), None)
                if index is None:
                    continue
                for atom in _row_scalar_atoms(rows[index]):
                    if len(receipt) >= MAX_DUPLICATE_VALUES_PER_RECEIPT:
                        break
                    key = _atom_identity(atom)
                    if key and key not in receipt:
                        receipt[key] = _display(atom)
        self.duplicate_receipts.append(receipt)
        del self.duplicate_receipts[:-MAX_DUPLICATE_RECEIPTS]

    def duplicate_display(self, atom: Any) -> str | None:
        key = _atom_identity(atom)
        if not key:
            return None
        for receipt in reversed(self.duplicate_receipts):
            if key in receipt:
                return receipt[key]
        return None

    def _walk(self, value: Any, context: dict[str, Any], depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(value, dict):
            for key, item in value.items():
                if str(key).casefold() in _SKIP_KEYS:
                    continue
                self._walk(item, context, depth + 1)
            return
        if isinstance(value, (list, tuple)):
            for item in value[:250]:
                self._walk(item, context, depth + 1)
            return
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            self.add(value, **context)

    @staticmethod
    def _numeric_cell(value: Any) -> Decimal | None:
        number = _decimal(value)
        if number is not None:
            return number
        if isinstance(value, dict):
            for key in ("value", "text"):
                number = _decimal(value.get(key))
                if number is not None:
                    return number
        return None

    def _add_derived_number(self, number: Decimal, label: str, context: dict[str, Any]) -> None:
        value: int | float = int(number) if number == number.to_integral_value() else float(number)
        self.add(value, **{**context, "source": f"{context['source']} derived {label}", "derived": True})

    def _derived_row_values(self, data: dict[str, Any], context: dict[str, Any]) -> None:
        rows = data.get("rows")
        if isinstance(rows, list) and rows and all(isinstance(row, list) for row in rows):
            self._add_derived_number(Decimal(len(rows)), "row count", context)
            headers = data.get("headers") if isinstance(data.get("headers"), list) else data.get("columns")
            headers = headers if isinstance(headers, list) else []
            width = max((len(row) for row in rows), default=0)
            for column in range(min(width, 12)):
                values = [self._numeric_cell(row[column]) for row in rows[:250] if column < len(row)]
                numbers = [value for value in values if value is not None]
                if len(numbers) >= 2:
                    label = str(headers[column]) if column < len(headers) else f"column {column + 1}"
                    self._add_derived_number(sum(numbers, Decimal(0)), f"sum of {label}", context)
        for first_rows in _first_rows_lists(data):
            row_dicts = [row for row in first_rows if isinstance(row, dict)]
            if not row_dicts:
                continue
            self._add_derived_number(Decimal(len(row_dicts)), "preview row count", context)
            columns: dict[str, list[Decimal]] = {}
            for row in row_dicts[:20]:
                cells = row.get("cells")
                if not isinstance(cells, dict):
                    continue
                for column, value in list(cells.items())[:12]:
                    number = self._numeric_cell(value)
                    if number is not None:
                        columns.setdefault(str(column), []).append(number)
            for column, numbers in columns.items():
                if len(numbers) >= 2:
                    self._add_derived_number(sum(numbers, Decimal(0)), f"sum of {column}", context)


def _first_rows_lists(value: Any, depth: int = 0) -> list[list[Any]]:
    if depth > 6:
        return []
    if isinstance(value, dict):
        out: list[list[Any]] = []
        for key, item in value.items():
            if key == "first_rows" and isinstance(item, list):
                out.append(item)
            else:
                out.extend(_first_rows_lists(item, depth + 1))
        return out
    if isinstance(value, list):
        out = []
        for item in value[:30]:
            out.extend(_first_rows_lists(item, depth + 1))
        return out
    return []


def _dedupe_entries(entries: list[EvidenceEntry]) -> list[EvidenceEntry]:
    out: list[EvidenceEntry] = []
    seen: set[tuple[str, str, bool]] = set()
    for entry in entries:
        key = (entry.display, entry.source, entry.incomplete)
        if key not in seen:
            seen.add(key)
            out.append(entry)
    return out


def _primary_row_collection(page: Page) -> Collection | None:
    return primary_listing_collection(page)


def _has_primary_row_collection(page: Page) -> bool:
    """Whether a page reads as a listing. Detail pages also carry small spec tables and related-item strips,
    so a listing needs a pager, a larger known population, or a full set of rows."""
    return _primary_row_collection(page) is not None


class DetailNavigationTracker:
    """Bounded session memory of detail pages reached through open/act."""

    def __init__(self, max_origins: int = MAX_DETAIL_ORIGINS, max_details: int = MAX_DETAIL_PAGES) -> None:
        self.max_origins = max_origins
        self.max_details = max_details
        self.trails: OrderedDict[str, dict[str, Any]] = OrderedDict()
        # Detail pages reached through a listing's own row links, per origin. Unlike a trail's ``details`` this
        # survives later listings, so a return to a listing after opening one of its items stays visible.
        self.listed_details: OrderedDict[str, OrderedDict[str, dict[str, Any]]] = OrderedDict()
        # Every page URL shown through open/act, bounded, so a done check can tell opened menu targets apart.
        self.visited: OrderedDict[str, None] = OrderedDict()

    @staticmethod
    def _origin(url: str) -> str:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return ""
        return f"{parsed.scheme}://{parsed.netloc}"

    @staticmethod
    def _key(url: str) -> str:
        return urldefrag(url)[0]

    def _bound(self) -> None:
        while len(self.trails) > self.max_origins:
            self.trails.popitem(last=False)
        while len(self.listed_details) > self.max_origins:
            self.listed_details.popitem(last=False)

    def observe_collection(self, page: Page | None) -> None:
        if page is not None and _has_primary_row_collection(page):
            self.observe(page)

    @staticmethod
    def _listing_links(page: Page, collection: Collection, *, limit: int = 1000) -> set[str]:
        links: set[str] = set()
        elements = {element.id: element for element in page.elements or []}

        def add(raw_href: Any) -> None:
            href = str(raw_href or "").strip()
            if href and len(links) < limit:
                links.add(urldefrag(urljoin(page.url, href))[0])

        for row in collection.rows or []:
            for cell in row.cells or []:
                add(getattr(cell, "href", ""))
                state = getattr(cell, "state", None)
                if isinstance(state, dict) and isinstance(state.get("links"), list):
                    for item in state["links"]:
                        if isinstance(item, dict):
                            add(item.get("href"))
            for ref in row.actions or []:
                element = elements.get(ref)
                if element is not None:
                    add(getattr(element, "href", ""))
        return links

    def visited_key(self, url: str) -> bool:
        return self._key(url) in self.visited

    def _remember_visit(self, url: str) -> None:
        key = self._key(url)
        self.visited.pop(key, None)
        self.visited[key] = None
        while len(self.visited) > MAX_VISITED_PAGES:
            self.visited.popitem(last=False)

    def observe(self, page: Page | None) -> None:
        if page is None or not page.url:
            return
        self._remember_visit(page.url)
        origin = self._origin(page.url)
        if not origin:
            return
        collection = _primary_row_collection(page)
        if collection is not None:
            source = {
                "name": collection.label or collection.id,
                "id": collection.id,
                "columns": tuple(str(column.get("id") or "") for column in collection.columns or []),
                "links": self._listing_links(page, collection),
            }
            trail = self.trails.get(origin)
            same_source = bool(
                trail
                and isinstance(trail.get("collection"), dict)
                and trail["collection"].get("name") == source["name"]
                and tuple(trail["collection"].get("columns") or ()) == source["columns"]
            )
            if same_source:
                prior_links = set((trail.get("collection") or {}).get("links") or set())
                source["links"] = set(source["links"]) | prior_links
                if len(source["links"]) > 1000:
                    source["links"] = set(sorted(source["links"])[:1000])
                trail["collection"] = source
                # ``details`` remains the linear final-page heuristic and restarts whenever the agent
                # returns to the listing. ``scan_details`` is separate session evidence for the linked-read hint.
                trail["details"] = OrderedDict()
                trail["returned"] = False
                trail["current"] = ""
                trail.setdefault("scan_details", OrderedDict())
            else:
                trail = {
                    "details": OrderedDict(),
                    "scan_details": OrderedDict(),
                    "returned": False,
                    "current": "",
                    "collection": source,
                }
                self.trails[origin] = trail
            self.trails.move_to_end(origin)
            self._bound()
            return
        trail = self.trails.get(origin)
        if trail is None:
            return
        key = self._key(page.url)
        details: OrderedDict[str, dict[str, str]] = trail["details"]
        if key in details:
            if trail.get("current") and trail.get("current") != key:
                trail["returned"] = True
        else:
            while len(details) >= self.max_details:
                details.popitem(last=False)
        details[key] = {"title": page.title or "", "path": urlparse(page.url).path or "/"}
        scan_details: OrderedDict[str, dict[str, str]] = trail.setdefault("scan_details", OrderedDict())
        collection_links = set((trail.get("collection") or {}).get("links") or set())
        if key in collection_links:
            if key not in scan_details:
                while len(scan_details) >= self.max_details:
                    scan_details.popitem(last=False)
            scan_details[key] = details[key]
            listed = self.listed_details.setdefault(origin, OrderedDict())
            listed.pop(key, None)
            while len(listed) >= self.max_details:
                listed.popitem(last=False)
            collection = trail.get("collection") or {}
            listed[key] = {
                **details[key],
                "source": (collection.get("name"), tuple(collection.get("columns") or ())),
            }
            self.listed_details.move_to_end(origin)
        trail["current"] = key
        self.trails.move_to_end(origin)
        self._bound()

    def repeated_detail_source(self, page: Page | None) -> dict[str, str] | None:
        if page is None or not page.url:
            return None
        origin = self._origin(page.url)
        trail = self.trails.get(origin) if origin else None
        if not trail:
            return None
        scan_details = trail.get("scan_details") if "scan_details" in trail else trail.get("details") or {}
        hinted = trail.get("scan_hinted") or set()
        if len([key for key in scan_details if key not in hinted]) < 2:
            return None
        collection = trail.get("collection") if isinstance(trail.get("collection"), dict) else {}
        name = str(collection.get("name") or "")
        return {"collection": name} if name else None

    def consume_scan_hint(self, page: Page | None) -> None:
        if page is None or not page.url:
            return
        origin = self._origin(page.url)
        trail = self.trails.get(origin) if origin else None
        if trail is not None:
            scan_keys = set((trail.get("scan_details") or {}).keys())
            hinted = trail.setdefault("scan_hinted", set())
            hinted.intersection_update(scan_keys)
            hinted.update(scan_keys)

    def final_detail_mismatch(self, page: Page | None) -> dict[str, Any] | None:
        if page is None or not page.url:
            return None
        origin = self._origin(page.url)
        trail = self.trails.get(origin) if origin else None
        if not trail or trail.get("returned"):
            return None
        details: OrderedDict[str, dict[str, str]] = trail["details"]
        if len(details) < 3:
            return None
        key = self._key(page.url)
        newest = next(reversed(details))
        if key != newest:
            return None
        return {**details[newest], "count": len(details)}


    def listing_after_listed_detail(self, page: Page | None) -> dict[str, Any] | None:
        """The last detail page opened from a listing, when the page now shown is a listing that leads back to it.

        "Leads back" means the shown listing links to that detail page, or is the same listing source (name and
        columns) the detail page was opened from. The detail page itself, or any page that is not a listing, never
        matches."""
        if page is None or not page.url:
            return None
        origin = self._origin(page.url)
        listed = self.listed_details.get(origin) if origin else None
        if not listed:
            return None
        collection = _primary_row_collection(page)
        if collection is None:
            return None
        key = self._key(page.url)
        links = self._listing_links(page, collection)
        source = (collection.label or collection.id, tuple(str(column.get("id") or "") for column in collection.columns or []))
        for detail_key in reversed(listed):
            if detail_key == key:
                return None
            detail = listed[detail_key]
            if detail_key in links or detail.get("source") == source:
                return {"title": detail.get("title") or "", "path": detail.get("path") or "/"}
        return None


def _tokens(text: Any) -> set[str]:
    return {token for token in _WORD_RE.findall(_fold_text(text)) if token not in _STOP_TOKENS}


def _stem(token: str) -> str:
    return token[:-1] if len(token) > 3 and token.endswith("s") else token


def _stemmed(text: Any) -> set[str]:
    return {_stem(token) for token in _tokens(text)}


def _negated(text: str, start: int) -> bool:
    prefix = text[max(0, start - 24):start].casefold()
    return bool(re.search(r"\b(?:not|never|without|unable\s+to|couldn't|cannot)\W*$", prefix))


def _direction(text: str) -> str:
    match = re.search(r"\b(descending|desc|ascending|asc)\b", text, re.IGNORECASE)
    if not match:
        return ""
    return "desc" if match.group(1).casefold().startswith("desc") else "asc"


def _sort_matches(active: list[str], field: str, direction: str) -> bool:
    if not active:
        return False
    wanted = _stemmed(field)
    wanted_direction = "desc" if direction.casefold().startswith("desc") else "asc" if direction else ""
    for item in active:
        tokens = _stemmed(item)
        if wanted and not wanted <= tokens:
            continue
        if wanted_direction and _direction(item) != wanted_direction:
            continue
        return True
    return False


def _number_strings(text: str) -> set[str]:
    out = set()
    for match in _NUMERIC_TOKEN_RE.finditer(text.replace(",", "")):
        key = _number_key(match.group(0))
        if key:
            out.add(key)
    return out


def _filter_matches(active: list[str], claim: str) -> bool:
    if not active:
        return False
    claim_words = {token for token in _stemmed(claim) if not _NUMBER_TEXT_RE.fullmatch(token)}
    claim_numbers = _number_strings(claim)
    for item in active:
        active_words = {token for token in _stemmed(item) if not _NUMBER_TEXT_RE.fullmatch(token)}
        if claim_words and not (claim_words & active_words):
            continue
        active_numbers = _number_strings(item)
        if claim_numbers and active_numbers and not (claim_numbers & active_numbers):
            continue
        return True
    return False


def _heading_texts(page: Page) -> list[str]:
    headings: list[str] = []
    for element in page.elements:
        if element.tag.casefold() in {"h1", "h2", "h3"} or element.role == "heading":
            if element.text and element.text not in headings:
                headings.append(element.text)
    return headings[:4]


def _destination_matches(page: Page, state: SurfaceState | None, claim: str) -> bool:
    wanted = _stemmed(claim) - _GENERIC_DESTINATION_TOKENS
    if not wanted:
        return True
    edges = navigation_edges(page, state)
    candidates = [page.title, *_heading_texts(page), *infer_breadcrumb(page, edges)]
    candidates.extend(edge.label for edge in edges if edge.selected is True)
    path = urlparse(page.url).path.replace("-", " ").replace("_", " ").replace("/", " ")
    candidates.append(path)
    for candidate in candidates:
        if wanted & _stemmed(candidate):
            return True
    return False


def _issue(kind: str, severity: str, detail: str, evidence: str, next_call: dict[str, Any] | None, **extra: Any) -> dict[str, Any]:
    detail_limit = int(extra.pop("detail_limit", 140))
    out = {
        "kind": kind,
        "severity": severity,
        "detail": detail[:detail_limit],
        "evidence": evidence[:140],
    }
    if next_call is not None:
        out["next_call"] = next_call
    for key, value in extra.items():
        if value not in (None, [], ""):
            out[key] = value
    return out


def _snapshot_call() -> dict[str, Any]:
    return {"tool": "snapshot", "arguments": {"budget": 180}}


def _search_like_url(url: str) -> bool:
    parsed = urlparse(url)
    path = _fold_text(parsed.path)
    query = parsed.query.casefold()
    return "search" in set(_WORD_RE.findall(path)) or bool(re.search(r"(?:^|&)(?:q|query|search|searchterm|keyword)=", query))


def _view_state_texts(page: Page, state: SurfaceState | None) -> tuple[list[str], list[str]]:
    if state is None:
        return [], []
    try:
        view = view_control_state(page, state)
    except Exception:
        return [], []
    filters: list[str] = []
    sorts: list[str] = []
    sort = view.get("sort") if isinstance(view.get("sort"), dict) else None
    if sort and sort.get("field"):
        sorts.append(" ".join(str(part) for part in (sort.get("field"), sort.get("direction")) if part))
    for item in view.get("filters") or []:
        if not isinstance(item, dict) or not item.get("active"):
            continue
        text = " ".join(str(part) for part in (item.get("field"), item.get("label"), item.get("value")) if part)
        if text:
            filters.append(text)
    return filters, sorts


def navigation_issues(texts: list[str], page: Page | None, state: SurfaceState | None) -> list[dict[str, Any]]:
    if page is None:
        return []
    active_filters, active_sort = active_view_state(page)
    active_filters = [str(item) for item in active_filters]
    active_sort = [str(item) for item in active_sort]
    view_filters, view_sorts = _view_state_texts(page, state)
    active_filters.extend(item for item in view_filters if item not in active_filters)
    active_sort.extend(item for item in view_sorts if item not in active_sort)
    issues: list[dict[str, Any]] = []
    canonical = canonical_navigation_hint(page, state)
    if canonical and _search_like_url(page.url):
        destination = str(canonical.get("openable") or canonical.get("label") or canonical.get("href") or "")
        detail = "current page was reached through a non-canonical route while a matching navigation link exists"
        evidence = f"current url: {urlparse(page.url).path}; canonical: {canonical.get('label')} -> {canonical.get('href')}"
        issues.append(_issue(
            "canonical_navigation",
            "block",
            detail,
            evidence,
            {"tool": "open", "arguments": {"destination": destination}},
        ))
    seen: set[tuple[str, str]] = set()
    for text in texts:
        for match in _SORT_CLAIM_RE.finditer(text):
            if _negated(text, match.start()):
                continue
            field = " ".join((match.group("field") or match.group("field_dir") or "").split())
            direction = match.group("direction") or ""
            key = ("sort", _fold_text(field + " " + direction))
            if key in seen or len(field) < 2:
                continue
            seen.add(key)
            if not _sort_matches(active_sort, field, direction):
                detail = f"claimed sort '{field}{' ' + direction if direction else ''}' is not active"
                evidence = "active sort: " + (", ".join(active_sort[:3]) if active_sort else "none observed")
                issues.append(_issue("navigation_state", "block", detail, evidence, _snapshot_call()))
        for match in _FILTER_CLAIM_RE.finditer(text):
            if _negated(text, match.start()):
                continue
            claim = " ".join(match.group("filter").split())
            key = ("filter", _fold_text(claim))
            if key in seen or len(claim) < 2:
                continue
            seen.add(key)
            if not _filter_matches(active_filters, claim):
                detail = f"claimed filter '{claim}' is not active"
                evidence = "active filters: " + (", ".join(active_filters[:3]) if active_filters else "none observed")
                issues.append(_issue("navigation_state", "block", detail, evidence, _snapshot_call()))
        for match in _DESTINATION_CLAIM_RE.finditer(text):
            if _negated(text, match.start()):
                continue
            claim = " ".join((match.group("dest") or match.group("dest2") or "").split())
            if text.startswith("://", match.end()):  # a URL, not a page name
                continue
            key = ("destination", _fold_text(claim))
            if key in seen or len(claim) < 2:
                continue
            seen.add(key)
            if not _destination_matches(page, state, claim):
                current = page.title or urlparse(page.url).path or "unknown"
                detail = f"claimed destination '{claim}' is not the current view"
                evidence = f"current title/url: {current} / {urlparse(page.url).path}"
                issues.append(_issue("navigation_state", "block", detail, evidence, _snapshot_call()))
    return issues[:MAX_ISSUES]


def _split_answer_string(value: str) -> list[str]:
    parts = [part.strip() for part in _LIST_SPLIT_RE.split(value) if part.strip()]
    if len(parts) <= 1:
        return [value]
    if any(len(part) > 100 or len(part.split()) > 8 for part in parts):
        return [value]
    return parts


def answer_atoms(value: Any, *, _depth: int = 0) -> list[Any]:
    if _depth > 8:
        return []
    if isinstance(value, dict):
        out: list[Any] = []
        for item in value.values():
            out.extend(answer_atoms(item, _depth=_depth + 1))
            if len(out) >= MAX_ATOMS:
                return out[:MAX_ATOMS]
        return out
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            out.extend(answer_atoms(item, _depth=_depth + 1))
            if len(out) >= MAX_ATOMS:
                return out[:MAX_ATOMS]
        return out
    if isinstance(value, str):
        parts = _split_answer_string(value)
        if len(parts) > 1:
            out = []
            for part in parts:
                out.extend(answer_atoms(part, _depth=_depth + 1))
            return out[:MAX_ATOMS]
        return [value] if value.strip() else []
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return [value]
    return []


def _atom_identity(atom: Any) -> str:
    return _number_key(atom) or _text_key(atom) or repr(atom)


def _short_values(values: list[Any], limit: int = 4) -> list[str]:
    return [_display(value)[:60] for value in values[:limit]]


def _coverage_evidence(entry: EvidenceEntry) -> str:
    coverage = entry.coverage or {}
    bits = [f"{key}={coverage[key]}" for key in ("seen", "total", "complete", "query_sufficient", "best_first_definitive", "definitive_for") if key in coverage]
    source = entry.collection or entry.source
    return f"{source} coverage " + (", ".join(bits) if bits else "is incomplete")


def _coverage_call(entry: EvidenceEntry) -> dict[str, Any]:
    if entry.next_call is not None:
        return entry.next_call
    if entry.collection:
        return {"tool": "read_rows", "arguments": {"collection": entry.collection, "scope": "traverse"}}
    return _snapshot_call()


def _is_small_count(atom: Any) -> bool:
    number = _decimal(atom)
    return number is not None and number == int(number) and abs(number) < 100


def grounding_issues(value: Any, evidence: EvidenceIndex) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    atoms = answer_atoms(value)
    if not atoms:
        return [], []
    unique: list[Any] = []
    seen: set[str] = set()
    for atom in atoms:
        key = _atom_identity(atom)
        if key not in seen:
            seen.add(key)
            unique.append(atom)
    ungrounded: list[Any] = []
    incomplete_entries: dict[tuple[str, str], EvidenceEntry] = {}
    incomplete_atoms: dict[tuple[str, str], list[Any]] = {}
    ranked_entries: dict[tuple[str, str], EvidenceEntry] = {}
    ranked_atoms: dict[tuple[str, str], list[Any]] = {}
    matched = [(atom, evidence.match(atom)) for atom in unique]
    # A bare small count ("2") appears in almost any read, so once the answer also carries a specific grounded value
    # it says nothing about which read the answer came from.
    has_specific = any(matches and not _is_small_count(atom) for atom, matches in matched)
    for atom, matches in matched:
        if not matches:
            ungrounded.append(atom)
            continue
        if has_specific and _is_small_count(atom):
            continue
        read_matches = [entry for entry in matches if entry.source.startswith(("read_rows", "query"))]
        deficient = [entry for entry in read_matches if entry.incomplete]
        ranked = [entry for entry in read_matches if entry.ranked_partial]
        definitive = [entry for entry in read_matches if not entry.incomplete and not entry.ranked_partial]
        if deficient and not definitive:
            for entry in deficient:
                key = (entry.source, entry.collection)
                incomplete_entries.setdefault(key, entry)
                incomplete_atoms.setdefault(key, []).append(atom)
        elif ranked and not definitive:
            for entry in ranked:
                key = (entry.source, entry.collection)
                ranked_entries.setdefault(key, entry)
                ranked_atoms.setdefault(key, []).append(atom)
    blocks: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    if ungrounded:
        examples = evidence.examples()
        evidence_text = "no match in returned evidence"
        if examples:
            evidence_text += "; examples: " + ", ".join(examples)
        detail_values = _short_values(ungrounded)
        detail = "answer value not present in returned evidence"
        if len(ungrounded) > 1:
            detail = "answer values not present in returned evidence"
        # Advisory only: prose, response-envelope labels and derived values are legitimately absent from
        # tool output, so refusing the answer would lose correct work.
        warnings.append(_issue(
            "ungrounded_answer",
            "warn",
            detail,
            evidence_text,
            {"tool": "find", "arguments": {"text": str(ungrounded[0])[:80], "k": 5}},
            values=detail_values,
        ))
    for key, entry in incomplete_entries.items():
        atoms_for_entry = incomplete_atoms.get(key) or []
        blocks.append(_issue(
            "incomplete_coverage",
            "block",
            "answer relies on rows with incomplete, non-definitive coverage",
            _coverage_evidence(entry),
            _coverage_call(entry),
            values=_short_values(atoms_for_entry),
        ))
    for key, entry in ranked_entries.items():
        atoms_for_entry = ranked_atoms.get(key) or []
        warnings.append(_issue(
            "incomplete_coverage",
            "warn",
            "answer relies on a ranked best-first prefix, not complete population coverage",
            _coverage_evidence(entry),
            _coverage_call(entry),
            values=_short_values(atoms_for_entry),
        ))
    return blocks[:MAX_ISSUES], warnings[:2]


def _scalar_value(item: Any) -> bool:
    return isinstance(item, (str, int, float)) and not isinstance(item, bool)


def repeated_list_scalars(value: Any, *, _depth: int = 0) -> list[Any]:
    """First scalar repeated within one answer list, using the normal atom identity."""
    if _depth > 8:
        return []
    repeated: list[Any] = []

    def walk(node: Any, depth: int) -> None:
        if depth > 8 or len(repeated) >= 8:
            return
        if isinstance(node, dict):
            for item in node.values():
                walk(item, depth + 1)
            return
        if not isinstance(node, (list, tuple)):
            return
        counts: dict[str, int] = {}
        representatives: dict[str, Any] = {}
        for item in node:
            if _scalar_value(item):
                key = _atom_identity(item)
                if key:
                    counts[key] = counts.get(key, 0) + 1
                    representatives.setdefault(key, item)
            else:
                walk(item, depth + 1)
        for key, count in counts.items():
            if count > 1 and len(repeated) < 8:
                repeated.append(representatives[key])

    walk(value, _depth)
    return repeated


def duplicate_answer_issue(validated: dict[str, Any], evidence: EvidenceIndex) -> dict[str, Any] | None:
    if validated.get("type") != "answered":
        return None
    for atom in repeated_list_scalars(validated.get("value")):
        duplicate_display = evidence.duplicate_display(atom)
        if duplicate_display is None:
            continue
        value = _display(atom)[:60]
        message = (
            f"Your list repeats '{value}'. The source showed duplicate rows for it. "
            "If the request asks for distinct values, list it once; if it asks for every row, call done again unchanged."
        )
        return _issue(
            "duplicate_answer_items",
            "block",
            message,
            f"repeated answer value matches duplicate rows returned by read_rows: {duplicate_display}",
            None,
            detail_limit=240,
            values=[value],
        )
    return None


def _displayed_page_is_outcome(validated: dict[str, Any]) -> bool:
    """A completed result, or a typed answer object that explicitly leaves every data field empty."""
    if validated.get("type") == "completed":
        return True
    value = validated.get("value")
    if validated.get("type") != "answered" or not isinstance(value, dict):
        return False
    fields = list(value.values())
    has_empty = any(item is None or item == [] for item in fields)
    labels_only = all(item is None or item == [] or (isinstance(item, str) and len(item.split()) == 1) for item in fields)
    return has_empty and labels_only


def wrong_final_page_issue(validated: dict[str, Any], page: Page | None, tracker: DetailNavigationTracker | None) -> dict[str, Any] | None:
    if page is None or tracker is None or not _displayed_page_is_outcome(validated):
        return None
    mismatch = tracker.final_detail_mismatch(page)
    if mismatch is None:
        return None
    title = _display(mismatch.get("title") or page.title or "untitled")[:48]
    path = str(mismatch.get("path") or urlparse(page.url).path or "/")[:70]
    message = (
        f"You opened several pages; the one on screen now is '{title}' ({path}). "
        "If this is the page requested, call done again; if not, open the right one first."
    )
    return _issue(
        "wrong_final_page",
        "block",
        message,
        f"{mismatch['count']} distinct same-origin detail pages since the last collection page",
        None,
        detail_limit=300,
    )


def _page_location(page: Page) -> tuple[str, str]:
    """A shown page's title and path (with its query, which names a search or a view) for an issue message."""
    parsed = urlparse(page.url or "")
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return _display(page.title or "untitled")[:60], path[:90]


def listing_return_issue(validated: dict[str, Any], page: Page | None, tracker: DetailNavigationTracker | None) -> dict[str, Any] | None:
    """A navigation outcome that ends on a listing after one of its items was opened and then left."""
    if page is None or tracker is None or not _displayed_page_is_outcome(validated):
        return None
    detail = tracker.listing_after_listed_detail(page)
    if detail is None:
        return None
    title, path = _page_location(page)
    detail_title = _display(detail.get("title") or "untitled")[:60]
    detail_path = str(detail.get("path") or "/")[:90]
    message = (
        f"You are finishing on the listing '{title}' ({path}). Earlier you opened '{detail_title}' ({detail_path}) "
        "from a listing and then left it. Which page does the task mean? If it is that item's page, open it again "
        "before done; if it is this listing, call done again unchanged."
    )
    return _issue(
        "wrong_final_page",
        "block",
        message,
        "the final page is a listing; a detail page opened from a listing earlier in the session was left",
        None,
        detail_limit=420,
        final_page={"title": title, "path": path},
        detail_page={"title": detail_title, "path": detail_path},
    )


def final_page_confirm_issue(validated: dict[str, Any], page: Page | None) -> dict[str, Any] | None:
    """For a checked navigation outcome that ends on a listing, show that page once before accepting it.
    Detail and report pages are accepted directly: re-confirming them costs a call and invites second-guessing."""
    if page is None or not page.url or not _displayed_page_is_outcome(validated):
        return None
    if _primary_row_collection(page) is None:
        return None
    title, path = _page_location(page)
    message = (
        f"The page on screen now is '{title}' ({path}); a navigation outcome is judged by this page. "
        "If it is the page the task asks for, call done again unchanged; if not, open the right page first."
    )
    linked = page_linked_read_hint(page)
    if linked is not None:
        collection = str((linked.get("arguments") or {}).get("collection") or "")
        message += (
            " If the task picks one item by a property this listing does not show (a date, a size, a spec), read it "
            f"from the items' own pages with read_rows(collection='{collection[:40]}', linked='<property>') and open "
            "the chosen item."
        )
    return _issue(
        "confirm_final_page",
        "confirm",
        message,
        "checked navigation outcome: final page shown once before it is accepted",
        None,
        detail_limit=560,
        final_page={"title": title, "path": path},
    )


_STATUS_SPLIT_RE = re.compile(r"[\s_-]+")
_NOT_FOUND_LABEL_RE = re.compile(r"\bnot ?found\b")
_SUCCESS_LABEL_RE = re.compile(r"^(?:success|successful|succeeded|ok|found|complete|completed|done)$")
# Short English statements that the requested data does not exist. Error/issue/problem nouns are excluded so that
# "no errors" filler never reads as absence of data.
_ABSENCE_NOUN = r"(?!(?:longer|more|doubt|problems?|issues?|errors?|exceptions?)\b)[a-z]{2,}"
_ABSENCE_RES = (
    re.compile(r"^(?:there\s+(?:are|is|were|was)\s+)?no\s+" + _ABSENCE_NOUN),
    re.compile(
        r"\b(?:has|have|had|contains?|shows?|lists?|returned|returns|found|with|there\s+(?:are|is|were|was))\s+"
        r"(?:currently\s+|yet\s+)?no\s+" + _ABSENCE_NOUN
    ),
    re.compile(r"^(?:none|nothing)\b(?:\s+(?:was\s+|were\s+)?(?:found|available|listed|matched|exists?|yet))?\s*[.!]?$"),
    re.compile(
        r"\b(?:could\s*n[o']?t|can\s*n[o']?t|cannot|unable\s+to|did\s*n[o']?t|does\s*n[o']?t|do\s*n[o']?t)\s+"
        r"(?:find|locate|have\s+any|contain\s+any|show\s+any|list\s+any|exist)\b"
    ),
    re.compile(r"\b(?:not|never)\s+(?:been\s+)?(?:found|located)\b"),
    re.compile(r"\b(?:0|zero)\s+(?:results|matches|records|entries)\b"),
)
_SENTENCE_END_RE = re.compile(r"(?<=[a-z0-9)'\"])[.!?;](?:\s|$)")
MAX_ABSENCE_CHARS = 400


def _status_label(value: Any) -> str:
    return _STATUS_SPLIT_RE.sub(" ", str(value or "")).strip().casefold()


def _answer_status_contract(schema: dict[str, Any] | None) -> tuple[str, Any, Any] | None:
    """(status field, success member, not-found member) of an answer schema's status enum, if it has both."""
    properties = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(properties, dict):
        return None
    for field, spec in properties.items():
        members = spec.get("enum") if isinstance(spec, dict) else None
        if not isinstance(members, list):
            continue
        not_found = next((item for item in members if isinstance(item, str) and _NOT_FOUND_LABEL_RE.search(_status_label(item))), None)
        success = next((item for item in members if isinstance(item, str) and _SUCCESS_LABEL_RE.match(_status_label(item))), None)
        if not_found is not None and success is not None:
            return str(field), success, not_found
    return None


def states_absence(text: Any) -> bool:
    """Whether a short string only says that the requested thing does not exist ("no reviews", "none found")."""
    if not isinstance(text, str):
        return False
    raw = text.strip()
    if not raw or len(raw) > MAX_ABSENCE_CHARS:
        return False
    words = re.findall(r"[^\W\d_][\w'-]*", raw)
    if len(words) >= 2 and all(word[0].isupper() for word in words):
        return False  # Title Case reads as a name ("No Fear Poster"), not a sentence
    folded = _SPACE_RE.sub(" ", _fold_text(raw))
    first = _SENTENCE_END_RE.split(folded, maxsplit=1)[0].strip()
    return any(pattern.search(first) for pattern in _ABSENCE_RES)


def not_found_status_issue(validated: dict[str, Any], schema: dict[str, Any] | None) -> dict[str, Any] | None:
    """A SUCCESS answer whose only data is an empty list, or a list that only states absence, when the caller's
    answer contract has a not-found status for exactly that case. Null data is a navigation/action outcome and
    is never flagged; so is any answer whose contract has no not-found status."""
    if validated.get("type") != "answered":
        return None
    value = validated.get("value")
    contract = _answer_status_contract(schema)
    if contract is None or not isinstance(value, dict):
        return None
    status_field, success, not_found = contract
    if _status_label(value.get(status_field)) != _status_label(success):
        return None
    properties = schema.get("properties") if isinstance(schema, dict) else {}
    flagged: list[tuple[str, str]] = []
    for field, item in value.items():
        spec = properties.get(field) if isinstance(properties, dict) else None
        if field == status_field or (isinstance(spec, dict) and isinstance(spec.get("enum"), list)):
            continue
        if item is None or isinstance(item, str) or item == {}:
            continue
        if not isinstance(item, list):
            return None
        if not item:
            flagged.append((str(field), "empty"))
        elif len(item) <= 3 and all(states_absence(part) for part in item):
            flagged.append((str(field), _display(item[0])[:80]))
        else:
            return None
    if not flagged:
        return None
    field, shown = flagged[0]
    said = "is empty" if shown == "empty" else f"only says '{shown}'"
    message = (
        f"Your answer has {status_field}={_display(success)} but '{field}' {said}. The answer contract has "
        f"{status_field}={_display(not_found)} for this: if the requested data truly does not exist, use that "
        "status with the data left null; if it exists, answer with the data itself. To keep this answer, call done again unchanged."
    )
    return _issue(
        "not_found_status",
        "block",
        message,
        "success with empty or absence-only data while the schema's status enum has a not-found member",
        None,
        detail_limit=420,
        status_field=status_field,
        not_found_status=not_found,
    )


_NAVIGATE_LABEL_RE = re.compile(r"^navigat(?:e|ion|ing)$")
# Prose words that say nothing about which page is meant.
_MENU_STOP_WORDS = {
    "page", "pages", "site", "website", "browser", "screen", "link", "links", "menu", "option", "options", "exist",
    "exists", "existing", "found", "find", "locate", "located", "dedicated", "specific", "only", "also", "left", "made",
    "change", "changes", "no", "not", "any", "there", "here", "this", "that", "these", "those", "it", "its", "is",
    "are", "was", "were", "be", "been", "as", "at", "or", "but", "so", "all", "inside", "into", "appear", "appears",
    "selectable", "available", "error", "nothing", "none", "which", "where", "while", "without",
}


def _navigation_not_found(value: Any) -> bool:
    """A typed answer that declares a navigation task and a not-found status (by its own labels)."""
    if not isinstance(value, dict):
        return False
    labels = [_status_label(item) for item in value.values() if isinstance(item, str) and len(item.split()) == 1]
    return any(_NAVIGATE_LABEL_RE.match(label) for label in labels) and any(_NOT_FOUND_LABEL_RE.search(label) for label in labels)


def _menu_words(texts: list[str]) -> dict[str, float]:
    weights: dict[str, float] = {}
    for index, text in enumerate(texts):
        weight = 2.0 if index == 0 else 1.0
        for token in _tokens(text):
            if len(token) < 3 or token in _MENU_STOP_WORDS or token.isdigit():
                continue
            stem = _stem(token)
            weights[stem] = max(weights.get(stem, 0.0), weight)
    return weights


def navigation_not_found_issue(
    validated: dict[str, Any], page: Page | None, state: SurfaceState | None, tracker: DetailNavigationTracker | None,
    goal: str = "",
) -> dict[str, Any] | None:
    """Before a navigation task is answered as not found, list unopened menu entries that share a word with the
    goal (or, without a goal, with the answer's own explanation). Nothing is listed when no entry shares a word."""
    if validated.get("type") != "answered" or page is None or not page.url:
        return None
    value = validated.get("value")
    if not _navigation_not_found(value):
        return None
    prose = [item for item in result_texts(validated) if len(item.split()) > 1]
    weights = _menu_words([goal, *prose] if goal else ["", *prose])
    if not weights:
        return None
    current = urldefrag(page.url)[0]
    origin = urlparse(page.url)
    scored: list[tuple[float, int, str, str]] = []
    seen: set[str] = set()
    for edge in observable_navigation_edges(page, state):
        href = str(edge.href or "").strip()
        if not href or href.startswith(("#", "javascript:")):
            continue
        target = urldefrag(urljoin(page.url, href))[0]
        parsed = urlparse(target)
        if (parsed.scheme, parsed.netloc) != (origin.scheme, origin.netloc) or target == current:
            continue
        if tracker is not None and tracker.visited_key(target):
            continue
        leaf = sum(weights.get(stem, 0.0) for stem in _stemmed(edge.label))
        if leaf <= 0:
            continue
        parents = sum(weights.get(stem, 0.0) for part in edge.parent_path for stem in _stemmed(part))
        path = " > ".join([*edge.parent_path, edge.label]) if edge.parent_path else edge.label
        if target in seen:
            continue
        seen.add(target)
        scored.append((leaf + 0.5 * parents, len(scored), path[:100], urlparse(target).path[:80]))
    if not scored:
        return None
    scored.sort(key=lambda item: (-item[0], item[1]))
    entries = [{"path": path, "url_path": url_path} for _score, _order, path, url_path in scored[:MAX_MENU_SUGGESTIONS]]
    listing = "; ".join(f"{item['path']} ({item['url_path']})" for item in entries)
    message = (
        f"Before answering not found: these menu entries share a word with the request and were not opened: {listing}. "
        "If one of them is the page asked for, open it and finish there; if none is, call done again unchanged."
    )
    return _issue(
        "navigation_not_found",
        "block",
        message,
        "navigation outcome answered not found while unopened same-site menu entries share a word with the request",
        {"tool": "open", "arguments": {"destination": entries[0]["path"]}},
        detail_limit=700,
        menu_entries=entries,
    )


PAGE_TRANSCRIPTION_MESSAGE = "All these values are on the page now displayed. If the request was to show/open that page, finish as a navigation outcome without data; if it asked for these values, call done again unchanged."


def _response_data_list(value: Any) -> list[Any] | None:
    """The data list inside a direct or one-level nested response object."""
    if not isinstance(value, dict):
        return None
    direct = value.get("data")
    if isinstance(direct, list):
        return direct
    for key in ("response", "result", "output", "answer"):
        nested = value.get(key)
        if isinstance(nested, dict) and isinstance(nested.get("data"), list):
            return nested["data"]
    return None


def _row_scalar_atoms(value: Any, depth: int = 0) -> list[Any]:
    if depth > 5:
        return []
    if isinstance(value, dict):
        return [atom for item in value.values() for atom in _row_scalar_atoms(item, depth + 1)]
    if isinstance(value, (list, tuple)):
        return [atom for item in value for atom in _row_scalar_atoms(item, depth + 1)]
    if isinstance(value, str) and value.strip():
        return [value]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return [value]
    return []


def _unique_atom_keys(values: list[Any]) -> set[str]:
    return {key for key in (_atom_identity(value) for value in values) if key}


def _visible_row_keysets(page: Page) -> list[set[str]] | None:
    row_collections = [
        collection for collection in page.collections
        if collection.kind in {"table", "grid", "cards", "list"} and collection.rows
    ]
    if len(row_collections) != 1:
        return None
    collection = row_collections[0]
    rows = collection.rows
    coverage = collection.coverage or {}
    known_count = max(
        len(rows),
        int(coverage.get("seen") or 0),
        int(coverage.get("total") or 0),
    )
    if not rows or known_count > 25:
        return None
    keysets = []
    for row in rows:
        values = []
        for cell in row.cells:
            if cell.text:
                values.append(cell.text)
            if cell.value is not None:
                values.append(cell.value)
        keys = _unique_atom_keys(values)
        if keys:
            keysets.append(keys)
    return keysets or None


def _page_transcription_matches(data: list[Any], row_keysets: list[set[str]]) -> bool:
    if not data or len(data) > 32:
        return False
    candidates: list[list[int]] = []
    for item in data:
        keys = _unique_atom_keys(_row_scalar_atoms(item))
        if not keys:
            return False
        matches = []
        for row_index, row_keys in enumerate(row_keysets):
            overlap = len(keys & row_keys) / len(keys)
            if overlap >= 0.8:
                matches.append(row_index)
        candidates.append(matches)

    # Small bipartite matching: one answer item must not reuse the row another item already matched.
    assignment: dict[int, int] = {}

    def augment(item_index: int, seen: set[int]) -> bool:
        for row_index in candidates[item_index]:
            if row_index in seen:
                continue
            seen.add(row_index)
            if row_index not in assignment or augment(assignment[row_index], seen):
                assignment[row_index] = item_index
                return True
        return False

    matched_items = 0
    for item_index in range(len(candidates)):
        if augment(item_index, set()):
            matched_items += 1
    matched_rows = len(assignment)
    return matched_items > 0 and matched_items / len(candidates) >= 0.8 and matched_rows / len(row_keysets) >= 0.8


def page_transcription_issue(validated: dict[str, Any], page: Page | None) -> dict[str, Any] | None:
    if validated.get("type") != "answered" or page is None:
        return None
    data = _response_data_list(validated.get("value"))
    if data is None:
        return None
    row_keysets = _visible_row_keysets(page)
    if row_keysets is None or (len(data) < 2 and len(row_keysets) > 1):
        return None
    if not _page_transcription_matches(data, row_keysets):
        return None
    return _issue(
        "page_transcription",
        "block",
        PAGE_TRANSCRIPTION_MESSAGE,
        "the data list matches nearly all visible rows in the current page's single main collection",
        None,
        detail_limit=len(PAGE_TRANSCRIPTION_MESSAGE),
    )


def result_texts(validated: dict[str, Any]) -> list[str]:
    value = validated.get("value") if validated.get("type") == "answered" else validated.get("reason")
    texts: list[str] = []

    def walk(item: Any, depth: int = 0) -> None:
        if depth > 6 or len(texts) >= 12:
            return
        if isinstance(item, str):
            if item.strip():
                texts.append(item)
        elif isinstance(item, dict):
            for part in item.values():
                walk(part, depth + 1)
        elif isinstance(item, (list, tuple)):
            for part in item:
                walk(part, depth + 1)

    walk(value)
    return texts


def done_check_payload(
    validated: dict[str, Any], page: Page | None, state: SurfaceState | None, evidence: EvidenceIndex,
    detail_navigation: DetailNavigationTracker | None = None, *, answer_schema: dict[str, Any] | None = None,
    web: bool = False, confirm_final_page: bool = False, goal: str = "",
) -> dict[str, Any]:
    """``web`` enables the web-only checks (contract not-found status, listing return).
    ``confirm_final_page`` (off by default) adds a one-time "is this the page?" confirm for checked navigation
    outcomes on a listing. Live runs showed callers always re-submitted unchanged, so it only cost a round trip."""
    blocks = navigation_issues(result_texts(validated), page, state)
    duplicate = duplicate_answer_issue(validated, evidence)
    if duplicate is not None:
        blocks.append(duplicate)
    if web:
        not_found = not_found_status_issue(validated, answer_schema)
        if not_found is not None:
            blocks.append(not_found)
    if web:
        nav_not_found = navigation_not_found_issue(validated, page, state, detail_navigation, goal)
        if nav_not_found is not None:
            blocks.append(nav_not_found)
    wrong_final = wrong_final_page_issue(validated, page, detail_navigation)
    if wrong_final is None and web:
        wrong_final = listing_return_issue(validated, page, detail_navigation)
    if wrong_final is not None:
        blocks.append(wrong_final)
    transcription = page_transcription_issue(validated, page)
    if transcription is not None:
        blocks.append(transcription)
    grounding_blocks: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    if validated.get("type") == "answered" and not _displayed_page_is_outcome(validated):
        # A label-only navigation outcome (type/status labels, empty data) has no values to ground; the warning
        # only taught callers to ignore check output.
        grounding_blocks, warnings = grounding_issues(validated.get("value"), evidence)
    blocks.extend(grounding_blocks)
    if web and confirm_final_page and not blocks:
        confirm = final_page_confirm_issue(validated, page)
        if confirm is not None:
            blocks.append(confirm)
    blocks = blocks[:MAX_ISSUES]
    if blocks:
        out: dict[str, Any] = {"ok": False, "issues": blocks}
        if warnings:
            out["warnings"] = warnings
        return out
    if warnings:
        return {"ok": True, "warnings": warnings}
    return {"ok": True}


__all__ = [
    "DetailNavigationTracker", "EvidenceIndex", "PAGE_TRANSCRIPTION_MESSAGE", "answer_atoms", "done_check_payload",
    "duplicate_answer_issue", "final_page_confirm_issue", "grounding_issues", "listing_return_issue", "navigation_issues", "navigation_not_found_issue",
    "not_found_status_issue", "repeated_list_scalars", "states_absence", "wrong_final_page_issue",
]
