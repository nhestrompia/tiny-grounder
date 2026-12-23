"""Offline replay of the web done checks over recorded grounder attempts.

`extract` turns one recorded `*.server.jsonl` into a small fixture: the sequence of pages the session showed
(url, title, page role, the detail pages each listing links to) and the final done call. `replay` rebuilds
minimal pages from a fixture, drives a real GrounderCore through them with `open`, and reports which done
checks fire on the final done. No browser, no network, no live benchmark.

Page roles come from the receipts only: a page is a listing when its URL is a search or a receipt shows a row
collection with a pager-sized population; otherwise it is a detail page (the site root is neither). A listing
links to every recorded detail page whose title starts one of its receipt rows, and to the page an act on it
reached directly.

    uv run python tools/web_done_replay.py extract LOG.server.jsonl OUT.json
    uv run python tools/web_done_replay.py replay FIXTURE.json [...]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urldefrag, urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from grounder.records import Cell, Collection, Page, Row  # noqa: E402
from grounder_tool.server.core import GrounderCore  # noqa: E402
from grounder_tool.server.done_check import _search_like_url  # noqa: E402
from grounder_tool.server.linked_reads import LISTING_MIN_ROWS  # noqa: E402

# The response contract a WebArena-style server sees (task-blind: no per-task type or data shape).
STATUSES = ["SUCCESS", "NOT_FOUND_ERROR", "ACTION_NOT_ALLOWED_ERROR", "PERMISSION_DENIED_ERROR", "DATA_VALIDATION_ERROR", "UNKNOWN_ERROR"]
RESPONSE_SCHEMA = {
    "type": "object",
    "required": ["task_type", "status", "retrieved_data", "error_details"],
    "properties": {
        "task_type": {"type": "string", "enum": ["RETRIEVE", "NAVIGATE", "MUTATE"]},
        "status": {"type": "string", "enum": STATUSES},
        "retrieved_data": {},
        "error_details": {},
    },
    "additionalProperties": False,
}
ROW_KINDS = {"table", "grid", "cards", "list"}
NEW_KINDS = {"not_found_status", "wrong_final_page", "confirm_final_page"}


def _key(url: str) -> str:
    return urldefrag(url)[0]


def _row_titles(collection: dict[str, Any]) -> list[str]:
    titles = []
    for row in collection.get("first_rows") or []:
        cells = row.get("cells") if isinstance(row, dict) else None
        if not isinstance(cells, dict):
            continue
        for name in ("Title", "Name", "Product", "Product Name"):
            cell = cells.get(name)
            text = cell.get("text") if isinstance(cell, dict) else cell
            if isinstance(text, str) and text.strip():
                titles.append(text.strip())
                break
    return titles


def _listing_collection(collection: Any) -> bool:
    if not isinstance(collection, dict) or collection.get("kind") not in ROW_KINDS:
        return False
    known = max(int(collection.get("visible") or 0), int(collection.get("total") or 0))
    return known >= LISTING_MIN_ROWS or collection.get("complete") is False


_JSON_STR = r'"((?:[^"\\]|\\.)*)"'
_TRUNC_PAGE_RES = (
    re.compile(r'"type":"page_replaced","url":' + _JSON_STR + r',"title":' + _JSON_STR),
    re.compile(r'"type":"page_url_changed","before":' + _JSON_STR + r',"after":' + _JSON_STR),
)
_TRUNC_COLLECTION_RE = re.compile(r'"kind":"(table|grid|cards|list)","state":"[a-z_]+","visible":(\d+),"total":(\d+|null),"complete":(true|false)')
_TRUNC_TITLE_RE = re.compile(r'"Title":\{"text":' + _JSON_STR)


def _unescape(text: str) -> str:
    try:
        return json.loads(f'"{text}"')
    except ValueError:
        return text


def _truncated_page_events(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Receipts are cut at a size limit in the log; recover page changes and listing hints from the raw text."""
    raw = str(record.get("result") or "")
    if record.get("name") not in {"act", "open"}:
        return []
    events = []
    for match in _TRUNC_PAGE_RES[0].finditer(raw):
        events.append({"url": _unescape(match.group(1)), "title": _unescape(match.group(2)), "pos": match.start()})
    for match in _TRUNC_PAGE_RES[1].finditer(raw):
        events.append({"url": _unescape(match.group(2)), "title": "", "pos": match.start()})
    events.sort(key=lambda item: item["pos"])
    titles = re.findall(r'"type":"page_title_changed","before":' + _JSON_STR + r',"after":' + _JSON_STR, raw)
    listing_hint = any(
        max(int(visible), int(total) if total != "null" else 0) >= LISTING_MIN_ROWS or complete == "false"
        for _kind, visible, total, complete in _TRUNC_COLLECTION_RE.findall(raw)
    )
    row_titles = [_unescape(text) for text in _TRUNC_TITLE_RE.findall(raw)]
    out = []
    for event in events:
        title = event["title"] or (_unescape(titles[-1][1]) if titles else "")
        url = event["url"]
        if out and _key(out[-1]["url"]) == _key(url):
            out[-1]["title"] = out[-1]["title"] or title
            continue
        out.append({"url": url, "title": title, "listing": _search_like_url(url), "row_titles": [], "via": record.get("name")})
    if out:
        out[-1]["listing"] = out[-1]["listing"] or listing_hint
        out[-1]["row_titles"] = row_titles[:24]
    return out


def _page_events(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Pages a call's receipt shows the session on, in order; empty when the call did not report a page."""
    try:
        envelope = json.loads(record.get("result") or "")
    except (TypeError, ValueError):
        return _truncated_page_events(record)
    data = envelope.get("data") if isinstance(envelope, dict) else None
    if not isinstance(data, dict):
        return []
    name = record.get("name")
    collections: list[Any] = []
    if isinstance(data.get("collection"), dict):
        collections.append(data["collection"])
    if isinstance(data.get("collections"), list):
        collections.extend(data["collections"])
    handles = data.get("handles") if isinstance(data.get("handles"), dict) else {}
    if isinstance(handles.get("collections"), list):
        collections.extend(handles["collections"])
    events: list[dict[str, Any]] = []
    if name == "snapshot" and isinstance(data.get("surface"), dict):
        events.append({"url": data["surface"].get("url"), "title": data["surface"].get("title")})
    elif name in {"open", "act"} and data.get("url"):
        events.append({"url": data.get("url"), "title": data.get("title")})
    elif name == "act":
        for step_diff in [data.get("record_diff")] + [step.get("record_diff") for step in data.get("steps") or [] if isinstance(step, dict)]:
            if not isinstance(step_diff, dict):
                continue
            url = title = None
            for entry in step_diff.get("entries") or []:
                if entry.get("type") == "page_replaced":
                    url, title = entry.get("url"), entry.get("title")
                elif entry.get("type") == "page_url_changed":
                    url = entry.get("after")
                elif entry.get("type") == "page_title_changed":
                    title = entry.get("after")
            if url:
                events.append({"url": url, "title": title})
    out = []
    for event in events:
        if not event.get("url"):
            continue
        listing = any(_listing_collection(item) for item in collections) or _search_like_url(event["url"])
        titles = [title for item in collections if isinstance(item, dict) for title in _row_titles(item)]
        out.append({
            "url": event["url"], "title": event.get("title") or "", "listing": bool(listing), "row_titles": titles[:24],
            "via": name,
        })
    return out


def extract(log_path: Path) -> dict[str, Any]:
    pages: list[dict[str, Any]] = []
    done: dict[str, Any] | None = None
    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if record.get("type") != "call":
            continue
        if record.get("name") == "done":
            args = record.get("args") or {}
            result = args.get("result")
            if result is None and args.get("answer") is not None:
                result = {"answered": args["answer"]}  # legacy answer argument, as the compat done tool wraps it
            done = {"result": result, "check": bool(args.get("check"))}
            continue
        for event in _page_events(record):
            if pages and _key(pages[-1]["url"]) == _key(event["url"]):
                pages[-1]["listing"] = pages[-1]["listing"] or event["listing"]
                pages[-1]["row_titles"] = pages[-1]["row_titles"] or event["row_titles"]
                pages[-1]["title"] = event["title"] or pages[-1]["title"]
                continue
            pages.append(event)
    # Links: a listing links to the detail pages its rows name and to the page an act on it reached directly.
    details = {_key(page["url"]): page["title"] for page in pages if not page["listing"] and urlparse(page["url"]).path not in {"", "/"}}
    for index, page in enumerate(pages):
        if not page["listing"]:
            continue
        links = set()
        for url, title in details.items():
            head = title[:40].casefold()
            if head and any(row.casefold().startswith(head) or title.casefold().startswith(row.rstrip("…").casefold()) for row in page["row_titles"]):
                links.add(url)
        following = pages[index + 1] if index + 1 < len(pages) else None
        if following is not None and following["via"] == "act" and _key(following["url"]) in details:
            links.add(_key(following["url"]))
        page["links"] = sorted(links)
    for page in pages:
        page.pop("row_titles", None)
        page.pop("via", None)
        page.setdefault("links", [])
    return {"source": log_path.name, "pages": pages, "done": done}


class ReplayAdapter:
    name = "web"
    capabilities = {"extract": True, "open_url": True}
    capability_notes: dict[str, Any] = {}
    settled_after_open = True

    def __init__(self, pages: dict[str, Page], current: str) -> None:
        self.pages = pages
        self.current = current

    def list_surfaces(self):
        page = self.pages[self.current]
        return [{"id": "web-1", "kind": "web", "title": page.title, "url": page.url, "active": True}]

    def open(self, url: str, disposition: str = "current"):
        self.current = _key(url)
        return "web-1"

    def extract(self, surface):
        return self.pages[self.current]

    def close(self):
        pass


def _build_page(index: int, spec: dict[str, Any]) -> Page:
    url = spec["url"]
    collections = []
    if spec.get("listing"):
        links = list(spec.get("links") or [])
        rows = [Row(f"r{i}", cells=[Cell("title", f"item {i}", href=links[i] if i < len(links) else "")]) for i in range(max(LISTING_MIN_ROWS, len(links)))]
        collections.append(Collection(
            "products", "cards", "Products", [{"id": "title", "label": "Title"}], rows,
            {"seen": len(rows), "total": len(rows) + 1, "complete": False},
        ))
    else:
        collections.append(Collection(
            "specs", "key_value", "Specs", [{"id": "field", "label": "Field"}], [Row("s1", cells=[Cell("field", "x")])],
            {"seen": 1, "total": 1, "complete": True},
        ))
    return Page(f"p{index}", url, "replay", spec.get("title") or "", [1280, 800], [1280, 800], [], collections=collections)


def replay(fixture: dict[str, Any]) -> dict[str, Any]:
    specs = fixture.get("pages") or []
    done = fixture.get("done") or {}
    if not specs or not done:
        return {"source": fixture.get("source"), "skipped": "no pages or no done"}
    pages: dict[str, Page] = {}
    for index, spec in enumerate(specs):
        pages[_key(spec["url"])] = _build_page(index, spec)  # a revisited URL keeps its latest role
    adapter = ReplayAdapter(pages, _key(specs[0]["url"]))
    core = GrounderCore(adapter)
    try:
        for index, spec in enumerate(specs):
            adapter.pages[_key(spec["url"])] = _build_page(index, spec)
            opened = core.open(spec["url"])
            if "error" in opened:
                return {"source": fixture.get("source"), "skipped": f"open failed: {opened['error']}"}
        out = core.done(done.get("result") or {}, schema=RESPONSE_SCHEMA, check=bool(done.get("check")))
    finally:
        core.close()
    data = out.get("data") or {}
    if "error" in out:
        return {"source": fixture.get("source"), "error": out["error"]}
    issues = (data.get("check") or {}).get("issues") or []
    kinds = [issue.get("kind") for issue in issues]
    return {
        "source": fixture.get("source"),
        "acknowledged": data.get("acknowledged"),
        "kinds": kinds,
        "new_kinds": [kind for kind in kinds if kind in NEW_KINDS] if data.get("acknowledged") is False else [],
        "message": data.get("message", ""),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    ex = sub.add_parser("extract")
    ex.add_argument("log", type=Path)
    ex.add_argument("out", type=Path)
    rp = sub.add_parser("replay")
    rp.add_argument("fixtures", type=Path, nargs="+")
    args = parser.parse_args(argv)
    if args.command == "extract":
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(extract(args.log), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        return 0
    for path in args.fixtures:
        print(json.dumps(replay(json.loads(path.read_text(encoding="utf-8"))), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
