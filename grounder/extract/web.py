"""Web extractor: runs dom.js in a Playwright page and returns a validated records.Page."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from grounder.records import Collection, Page, validate_element

DOM_JS = (Path(__file__).with_name("dom.js")).read_text(encoding="utf-8")
DOM_JSON_JS = "() => JSON.stringify((" + DOM_JS + ")())"
EXTRACTOR_INIT_JS = "window.__grounderExtractV1 = (" + DOM_JS + ");"
EXTRACTOR_JSON_JS = (
    "() => {"
    "const extracted = typeof window.__grounderExtractV1 === 'function' ? window.__grounderExtractV1() : null;"
    "if (extracted) {"
    "const state = window.__grounderMutationState || {};"
    "extracted.networkCount = state.inputNetworkCount || 0;"
    "extracted.mutationCount = state.count || 0;"
    "extracted.viewPosition = [scrollX, scrollY, innerWidth, innerHeight];"
    "}"
    "return extracted ? JSON.stringify(extracted) : null;"
    "}"
)
EXTRACTOR_BOOTSTRAP_JSON_JS = (
    "() => {\n"
    "  if (typeof window.__grounderExtractV1 !== 'function') window.__grounderExtractV1 = (" + DOM_JS + ");\n"
    "  const extracted = window.__grounderExtractV1();\n"
    "  const state = window.__grounderMutationState || {};\n"
    "  extracted.networkCount = state.inputNetworkCount || 0;\n"
    "  extracted.mutationCount = state.count || 0;\n"
    "  extracted.viewPosition = [scrollX, scrollY, innerWidth, innerHeight];\n"
    "  return JSON.stringify(extracted);\n"
    "}"
)


def extract_json_sync(page) -> str:
    """Evaluate the cached in-page extractor, installing it once for pages outside WebAdapter."""
    raw = page.evaluate(EXTRACTOR_JSON_JS)
    if raw is not None:
        return raw
    return page.evaluate(EXTRACTOR_BOOTSTRAP_JSON_JS)


async def extract_json_async(page) -> str:
    """Async counterpart to extract_json_sync."""
    raw = await page.evaluate(EXTRACTOR_JSON_JS)
    if raw is not None:
        return raw
    return await page.evaluate(EXTRACTOR_BOOTSTRAP_JSON_JS)


def page_from_raw(raw: dict[str, Any], url: str, page_id: str, site: str) -> Page:
    """Validate the raw dict returned by dom.js into a records.Page."""
    page = Page(
        page_id=page_id,
        url=url,
        site=site,
        title=raw.get("title", ""),
        lang=raw.get("lang", ""),
        viewport=[int(v) for v in raw["viewport"]],
        doc_size=[int(v) for v in raw["doc_size"]],
        elements=[validate_element(e) for e in raw["elements"]],
        detail_summary=str(raw.get("detail_summary") or ""),
        collections=[Collection.from_dict(c) for c in raw.get("collections", [])],
    )
    if raw.get("hidden_navigation"):
        page.hidden_navigation = list(raw["hidden_navigation"])
    if raw.get("form_controls"):
        page.form_controls = list(raw["form_controls"])
    return page


def _identity(url: str, page_id: str | None, site: str | None) -> tuple[str, str]:
    host = urlparse(url).hostname or ""
    return page_id or url, site if site is not None else host


async def extract_page(page, page_id: str | None = None, site: str | None = None) -> Page:
    """Extract the current state of an async Playwright page."""
    raw = json.loads(await extract_json_async(page))
    pid, site_name = _identity(page.url, page_id, site)
    return page_from_raw(raw, page.url, pid, site_name)


def extract_page_sync(page, page_id: str | None = None, site: str | None = None, metadata: dict[str, Any] | None = None) -> Page:
    """Extract the current state of a sync Playwright page."""
    raw = json.loads(extract_json_sync(page))
    if metadata is not None:
        metadata["network_generation"] = int(raw.get("networkCount") or 0)
        metadata["mutation_count"] = int(raw.get("mutationCount") or 0)
        metadata["view_position"] = list(raw.get("viewPosition") or [])
        metadata["tracker_present"] = bool(raw.get("tracker_present"))
        metadata["unobserved_roots"] = int(raw.get("unobserved_roots") or 0)
        metadata["form_state"] = str(raw.get("form_state") or "")
    pid, site_name = _identity(page.url, page_id, site)
    return page_from_raw(raw, page.url, pid, site_name)


def format_table(page: Page) -> str:
    rows = [f"{page.url}  title={page.title!r}  viewport={page.viewport}  doc={page.doc_size}  "
            f"elements={len(page.elements)}"]
    for e in page.elements:
        box = " ".join(f"{v:.2f}" for v in e.box)
        flags = ("" if e.in_viewport else " below") + ("" if e.enabled else " disabled")
        rows.append(f"{e.id:4d} {e.role:<9} {e.text[:40]!r:<44} {e.context[:60]!r:<64} [{box}]{flags}")
    return "\n".join(rows)


async def _run(target: str, out: str | None, screenshot: str | None) -> Page:
    from playwright.async_api import async_playwright

    url = target if "://" in target else Path(target).resolve().as_uri()
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page(viewport={"width": 1280, "height": 800})
        await page.goto(url, wait_until="load", timeout=30000)
        await page.wait_for_timeout(500)
        result = await extract_page(page)
        if screenshot:
            await page.screenshot(path=screenshot, full_page=True)
        await browser.close()
    if out:
        Path(out).write_text(json.dumps(result.to_dict(), indent=1), encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract UI elements from a page and print them.")
    parser.add_argument("target", help="URL or local HTML file")
    parser.add_argument("--out", help="write the Page JSON here")
    parser.add_argument("--screenshot", help="write a full-page PNG here")
    args = parser.parse_args(argv)
    print(format_table(asyncio.run(_run(args.target, args.out, args.screenshot))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
