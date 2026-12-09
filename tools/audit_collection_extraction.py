"""Compare two DOM extractors on one Playwright Chromium visit per audit target."""

from __future__ import annotations

import argparse
import json
import subprocess
import time
import unicodedata
from collections import Counter
from urllib.parse import urlparse

from playwright.sync_api import Error, sync_playwright

from grounder.extract.web import DOM_JS, page_from_raw
from grounder.records import Collection, Page
from grounder_tool.server.core import GrounderCore
from grounder_tool.views import est_tokens


WIKI = "https://en.wikipedia.org/wiki/"
PYTHON = "https://docs.python.org/3.13/"
MDN = "https://developer.mozilla.org/en-US/docs/Web/"
PUBLIC = [
    ("Solar System objects", WIKI + "List_of_gravitationally_rounded_objects_of_the_Solar_System", "wiki_first"),
    ("Natural satellites", WIKI + "List_of_natural_satellites", "wiki_first"),
    ("Chemical elements", WIKI + "List_of_chemical_elements", "wiki_largest"),
    ("Islands by area", WIKI + "List_of_islands_by_area", "wiki_first"),
    ("Python built-in types", PYTHON + "library/stdtypes.html", "first_table"),
    ("Python OS", PYTHON + "library/os.html", "no_target"),
    ("Python argparse", PYTHON + "library/argparse.html", "no_target"),
    ("Python module index", PYTHON + "py-modindex.html", "modules"),
    ("SQLite datatypes", "https://sqlite.org/datatype3.html", "affinity"),
    ("SQLite date functions", "https://sqlite.org/lang_datefunc.html", "first_table"),
    ("MDN ARIA roles", MDN + "Accessibility/ARIA/Reference/Roles", "definitions"),
    ("MDN CSS reference", MDN + "CSS/Reference", "links"),
    ("Population by country", WIKI + "List_of_countries_and_dependencies_by_population", "wiki_largest"),
    ("Messier objects", WIKI + "List_of_Messier_objects", "wiki_largest"),
    ("SQLite result codes", "https://sqlite.org/rescode.html", "no_target"),
]
SHOPPING = [
    (path, f"http://localhost:7770/{path}", "products")
    for category in ("home-kitchen/furniture/accent-furniture.html", "clothing-shoes-jewelry/men/clothing.html")
    for path in (category, f"{category}?p=2")
]

SOURCE_TARGET = r"""kind => {
  const visible = node => !!node.getClientRects().length && getComputedStyle(node).visibility === "visible";
  const text = node => node.innerText.replace(/\s+/g, " ").trim();
  const tables = [...document.querySelectorAll('table,[role="table"],[role="grid"],[role="treegrid"]')];
  const wiki = tables.filter(node => node.matches("table.wikitable") && visible(node));
  const ownRows = table => [...table.rows].filter(row => row.closest("table") === table && visible(row));
  const main = document.querySelector('main,[role="main"]');
  const inContent = selector => [...(main?.querySelectorAll(selector) ?? [])]
    .filter(node => visible(node) && !node.closest('nav,aside,header,footer,[role="navigation"]'));
  if (kind === "definitions") {
    const lists = inContent("dl").map(list => [...list.querySelectorAll("dt")]
      .filter(dt => dt.closest("dl") === list && visible(dt)).map(dt => [text(dt)]));
    return {rows: lists.sort((a, b) => b.length - a.length)[0] ?? [], id: null};
  }
  if (kind === "links") {
    const list = inContent("ul,ol").map(node => [...node.children].filter(li => li.matches("li") && visible(li)))
      .find(items => items.length > 1 && items.every(li => {
        const anchors = [...li.querySelectorAll("a[href]")].filter(visible);
        return anchors.length === 1 && text(anchors[0]) === text(li);
      }));
    return {rows: list?.map(li => [text(li)]) ?? [], id: null};
  }
  if (kind === "products") {
    return {
      rows: [...document.querySelectorAll(".product-item-link")].filter(visible).map(link => [text(link)]),
      id: null,
    };
  }
  const htmlTables = tables.filter(node => node.tagName === "TABLE" && visible(node));
  const table = ({
    wiki_first: () => wiki[0],
    wiki_largest: () => wiki.sort((a, b) => b.rows.length - a.rows.length)[0],
    first_table: () => htmlTables[0],
    modules: () => htmlTables.find(t => t.querySelector('a[href*="#module-"]')),
    affinity: () => htmlTables.find(t => t.rows.length > 1 && /\baffinity\b/i.test(text(t))),
  })[kind]?.();
  if (!table) return {rows: [], id: null};
  const rows = ownRows(table).flatMap(row => {
    if (kind === "modules") {
      const link = row.querySelector('a[href*="#module-"]');
      return link ? [[text(link)]] : [];
    }
    if (row.closest("thead,tfoot") || ![...row.cells].some(cell => cell.tagName === "TD")) return [];
    if (row.cells.length === 1 && row.cells[0].colSpan > 1) return [];
    const cells = [...row.cells].filter(visible).map(text).filter(Boolean);
    return cells.length ? [cells] : [];
  });
  return {rows, id: `table-${tables.indexOf(table) + 1}`};
}"""


class CapturedPage:
    name = "web"
    capabilities = {}
    capability_notes = {}

    def __init__(self, page: Page) -> None:
        self.page = page

    def list_surfaces(self) -> list[dict]:
        return [{"id": "audit", "kind": "web", "url": self.page.url, "title": self.page.title, "active": True}]

    def extract(self, surface: str) -> Page:
        return self.page

    def close(self) -> None:
        pass


def tokens(payload: object) -> int:
    return est_tokens(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join("".join(ch for ch in text if unicodedata.category(ch) != "Cf").split())


def aligned_count(source: list[set[str]], collection: Collection) -> int:
    extracted = [{normalize(cell.text) for cell in row.cells if cell.text} for row in collection.rows]
    source_counts = Counter(value for row in source for value in row)
    extracted_rows: dict[str, set[int]] = {}
    for index, row in enumerate(extracted):
        for value in row:
            extracted_rows.setdefault(value, set()).add(index)
    matched = set()
    for row in source:
        unique = {value for value in row if source_counts[value] == 1}
        exact = set().union(*(extracted_rows[value] for value in unique if len(extracted_rows.get(value, ())) == 1))
        if len(exact) == 1:
            matched.update(exact)
        elif not exact:
            phrases = {f" {v} " for v in unique if len(v) >= 3}
            candidates = {i for i, cells in enumerate(extracted)
                          if any(phrase in f" {cell} " for cell in cells for phrase in phrases)}
            if len(candidates) == 1:
                matched.update(candidates)
    return len(matched)


def measure(page: Page, target: dict, kind: str) -> dict:
    record = page.to_dict()
    result = {"dom_tokens": tokens([record["elements"], record["collections"]])}
    source = [{value for text in row if (value := normalize(text))} for row in target["rows"]]
    if not source:
        return result
    collection = None
    aligned = 0
    for candidate in page.collections:
        if target["id"] and candidate.id != target["id"]:
            continue
        if kind in {"definitions", "links"} and candidate.kind != "list":
            continue
        if kind == "products" and candidate.kind != "cards":
            continue
        count = aligned_count(source, candidate)
        if count > aligned:
            collection, aligned = candidate, count
    result["aligned"] = aligned
    if collection is None:
        return result
    core = GrounderCore(CapturedPage(page))
    try:
        reply = core.read_rows(collection=collection.id, scope="visible")
    finally:
        core.close()
    if "error" in reply:
        return {**result, "read_rows_error": reply["error"]["code"]}
    return {
        **result,
        "returned": len(reply["data"]["rows"]),
        "read_rows_tokens": tokens(reply),
        "columns": collection.columns,
        "row_count": len(collection.rows),
        "pager": {key: value is not None for key, value in (collection.pager or {}).items()},
    }


def compare(page, baseline: str, label: str, url: str, kind: str) -> dict:
    result = {"target": label}
    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=40_000)
        result["http"] = response.status if response else None
        if not response or not response.ok:
            return result
        page.wait_for_timeout(500)
        target = page.evaluate(SOURCE_TARGET, kind)
        result["rendered"] = len(target["rows"]) or None
        product_cards = []
        for variant, script in (("before", baseline), ("after", DOM_JS)):
            raw = json.loads(page.evaluate(f"() => JSON.stringify(({script})())"))
            capture = page_from_raw(raw, page.url, label, urlparse(page.url).netloc)
            result[variant] = measure(capture, target, kind)
            if kind == "products":
                product_cards.append([
                    entry for entry in raw["collections"]
                    if entry["kind"] == "cards" and any(column["id"] == "price" for column in entry["columns"])
                ])
        if kind == "products":
            result["product_cards_unchanged"] = bool(product_cards[0]) and product_cards[0] == product_cards[1]
        return result
    except Error as error:
        return {**result, "error": str(error).splitlines()[0]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", default="fb5e78b", help="Git revision for the original DOM extractor")
    parser.add_argument("--shopping", action="store_true", help="Check local Magento listings instead of public pages")
    args = parser.parse_args()
    baseline = subprocess.check_output(["git", "show", f"{args.baseline}:grounder/extract/dom.js"], text=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800}, service_workers="block")
        page.route("**/*", lambda route: route.abort() if route.request.resource_type in {"image", "media", "font"}
                   or route.request.method not in {"GET", "HEAD"} else route.continue_())
        for target in SHOPPING if args.shopping else PUBLIC:
            print(json.dumps(compare(page, baseline, *target), ensure_ascii=False), flush=True)
            time.sleep(3)
        browser.close()


if __name__ == "__main__":
    main()
