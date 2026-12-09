"""Capture an allowlisted browser and offline desktop corpus for relevance."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from grounder.records import Page
from tools.relevance_data import USER_AGENT, candidates, read_json, read_lines, write_json
from tools.relevance_sources_v2 import SITES

DESKTOP = {
    "tests/fixtures/ax/list_selected.json": ("train", "ax-fixture"),
    "tests/fixtures/ax/mixed_checkbox.json": ("train", "ax-fixture"),
    "tests/fixtures/ax/outline_collapsed.json": ("train", "ax-fixture"),
    "tests/fixtures/ax/radio_group.json": ("train", "ax-fixture"),
    "tests/fixtures/ax/table_headers.json": ("train", "ax-fixture"),
    "tests/fixtures/desktop/font_book_window.json": ("eval", "font-book"),
    "tests/fixtures/desktop/script_editor_window.json": ("train", "script-editor"),
    "tests/fixtures/uia/explorer_details.json": ("eval", "windows-explorer"),
    "tests/fixtures/uia/settings_toggles.json": ("validation", "windows-settings"),
    "tests/fixtures/uia/tree_view.json": ("train", "uia-tree-fixture"),
}


def manifest():
    pages = {}
    for site in SITES:
        host = urlsplit(site.origin).hostname
        for i, path in enumerate(site.paths):
            url = site.origin + path
            if url in pages:
                raise ValueError("Duplicate source URL.")
            pages[url] = (site.split, host, f"{host}-{i}", site.kind)
    for source, (split, app) in DESKTOP.items():
        pages[source] = (split, app, f"{app}-{Path(source).stem}", "desktop")
    assignments = {(host, split) for split, host, _, _ in pages.values()}
    if len(assignments) != len({host for host, _ in assignments}):
        raise ValueError("A site or app occurs in more than one split.")
    return pages


def inspect_corpus(directory: Path):
    allowlist = manifest()
    captures = []
    seen = set()
    for path in sorted(directory.glob("*.json")):
        record = read_json(path)
        source = record["source"]
        page = record["page"]
        expected = allowlist.get(source)
        if expected != (record["split"], page["site"], page["page_id"], record["kind"]) or source in seen:
            raise ValueError(f"Capture is outside its assigned site or app: {path.name}")
        if record["kind"] == "desktop":
            if urlsplit(page["url"]).hostname != page["site"]:
                raise ValueError(f"Desktop record does not match its app: {path.name}")
        elif page["url"] != source:
            raise ValueError(f"Browser capture does not match its allowlisted URL: {path.name}")
        captures.append(record)
        seen.add(source)
    return captures


def capture_desktop(out: Path):
    from grounder.extract.ax import page_from_dump
    from grounder.extract.uia import page_from_tree

    allowed = manifest()
    for source in DESKTOP:
        split, app, page_id, kind = allowed[source]
        target = out / f"{page_id}.json"
        if not target.exists():
            loader = page_from_tree if "/uia/" in source else page_from_dump
            page = loader(read_json(Path(source)), page_id, app)
            write_json(target, {"source": source, "split": split, "kind": kind, "page": page.to_dict()})


def capture_web(out: Path):
    import httpx
    from playwright.sync_api import Error, sync_playwright

    from grounder.extract.web import extract_page_sync

    allowed = manifest()
    attempts = out / "attempts.jsonl"
    seen = {event["source"] for event in read_lines(attempts)} if attempts.exists() else set()

    def record(event):
        with attempts.open("a", encoding="utf-8") as log:
            log.write(json.dumps(event) + "\n")
        print(json.dumps(event), flush=True)

    with sync_playwright() as playwright, httpx.Client(timeout=12, headers={"User-Agent": USER_AGENT}) as client:
        browser = playwright.chromium.launch()
        for site in SITES:
            pending = [site.origin + path for path in site.paths if site.origin + path not in seen]
            if not pending:
                continue
            policy = RobotFileParser()
            try:
                response = client.get(site.origin + "/robots.txt")
                status = response.status_code
                policy.parse(response.text.splitlines() if status == 200 else [])
            except httpx.HTTPError:
                status = None
            # A redirecting or unavailable robots policy is not permission to collect.
            context = browser.new_context(user_agent=USER_AGENT, service_workers="block",
                                          java_script_enabled=site.kind == "app", viewport={"width": 1280, "height": 800})
            tab = context.new_page()
            delay = max(3, policy.crawl_delay(USER_AGENT) or 0, policy.crawl_delay("*") or 0)
            last_request = time.monotonic()

            def route_request(route):
                nonlocal last_request
                request = route.request
                url = urlsplit(request.url)
                origin = f"{url.scheme}://{url.netloc}"
                kind = request.resource_type
                main = kind == "document" and request.url == current and request.frame.parent_frame is None
                local_asset = site.kind == "app" and kind in {"script", "stylesheet"}
                if (origin != site.origin or request.method != "GET" or not (main or local_asset)
                        or not policy.can_fetch(USER_AGENT, request.url)):
                    route.abort()
                    return
                if main:
                    time.sleep(max(0, delay - (time.monotonic() - last_request)))
                    last_request = time.monotonic()
                try:
                    # Do not fetch a redirect target or contact a second host.
                    fetched = route.fetch(max_redirects=0, max_retries=0, timeout=12_000)
                except Error:
                    with suppress(Error):
                        route.abort()
                    return
                try:
                    if 300 <= fetched.status < 400:
                        route.fulfill(status=409, body="Redirect not collected")
                    else:
                        route.fulfill(response=fetched)
                except Error:
                    with suppress(Error):
                        route.abort()
                finally:
                    with suppress(Error):
                        fetched.dispose()

            context.route("**/*", route_request)
            for current in pending:
                split, host, page_id, kind = allowed[current]
                event = {"source": current, "split": split, "robots": status, "result": "robots-skip"}
                if status not in (200, 404, 410) or not policy.can_fetch(USER_AGENT, current):
                    record(event)
                    continue
                # Log before navigation so a restart cannot silently load a page twice.
                record({**event, "result": "started"})
                try:
                    response = tab.goto(current, wait_until="domcontentloaded", timeout=20_000)
                    event["result"] = response.status
                    if response.ok and tab.url == current:
                        page = extract_page_sync(tab, page_id, host)
                        write_json(out / f"{page_id}.json", {**event, "kind": kind, "page": page.to_dict()})
                except Error as exc:
                    event["result"] = str(exc).splitlines()[0]
                record(event)
            context.unroute_all(behavior="wait")
            context.close()
        browser.close()


def data_card(records):
    pages, entries, sites = Counter(), Counter(), {}
    for record in records:
        split = record["split"]
        page = Page.from_dict(record["page"])
        pages[split] += 1
        entries[split] += len(candidates(page))
        sites.setdefault(split, Counter())[page.site] += 1
    return {"pages": pages, "candidate_entries": entries, "captures_by_site_or_app": sites}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("capture", "summary"))
    parser.add_argument("--work", type=Path, default=Path("runs/relevance-finetune-v2"))
    args = parser.parse_args()
    out = args.work / "captures"
    if args.operation == "capture":
        out.mkdir(parents=True, exist_ok=True)
        capture_desktop(out)
        capture_web(out)
    report = data_card(inspect_corpus(out))
    write_json(args.work / "capture-summary.json", report)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
