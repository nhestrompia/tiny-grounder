"""Build canary relevance annotations and check them against read-only UI captures."""

from __future__ import annotations

import argparse
import json
import re
import tempfile
from contextlib import AbstractContextManager, contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit

from grounder.extract.web import extract_page_sync
from grounder.records import Page
from grounder_tool.relevance import normalized_label
from grounder_tool.server.refs import SurfaceState
from grounder_tool.server.relevance_oracle import RelevanceOracle, TargetMatcher
from grounder_tool.server.semantic import navigation_edges
from tools.canary import REPO, Prepared, Task, Unavailable, task_set
from tools.canary_desktop import CALC_OPERANDS, SETTINGS_PANE, mac_page, prepare_desktop
from tools.canary_web import prepare_web, route, visit


ORDERS = r"^/admin/sales/order(?:/index)?(?:/key/[^/?#]+)?/?(?:[?#]|$)"
SEARCH_TERMS = r"^/admin/search/term/index(?:/|$)"
ADMIN = r"^/admin/"
AX = r"^ax:"
VIDEO = "/video-games.html"
PS4 = "/video-games/playstation-4.html"
ACCESSORIES = "/video-games/playstation-4/accessories.html"


def target(id: str, role: str, label: str = "", **fields) -> TargetMatcher:
    return TargetMatcher(id, role, label, **fields)


def native_targets(task_id: str, filename: str = "grounder-canary-example.txt") -> tuple[TargetMatcher, ...]:
    def native(id: str, role: str, label: str = "", **fields) -> TargetMatcher:
        return target(id, role, label, location=AX, **fields)

    if task_id == "mac-fixture":
        window = r"^GrounderFixture$"
        return (
            native("enable", "checkbox", "Enable fixture mode", title=window),
            native("menu", "menuitem", "Fixture", title=window),
            native("mark-ready", "menuitem", "Mark Ready", context="Fixture", title=window),
            native("status", "text", label_pattern=r"status(?: .+)?", title=window),
        )
    if task_id == "mac-document":
        basename = re.escape(Path(filename).stem)
        finder = rf"^{basename}$"
        editor = rf"^{basename}(?:\.txt)?$"
        file_label = re.escape(normalized_label(Path(filename).stem))
        return (
            native("scratch-file", "row|text|textbox|link|button|other", title=finder,
                   label_pattern=rf"{file_label}(?: txt)?(?: .+)?"),
            native("document-body", "textbox", title=editor),
            native("save", "menuitem", "Save", context="File", title=editor),
        )
    if task_id == "mac-settings":
        window = r"^(?:General|System Settings|Language & Region)$"
        return (
            native("general", "button|text|link|row|other", "General", title=window),
            native("language-region", "button|link", SETTINGS_PANE, title=window),
            native("pane-marker", "text|button|combobox", "Number format", title=rf"^{re.escape(SETTINGS_PANE)}$"),
        )
    if task_id == "mac-calculator":
        digits = dict.fromkeys("".join(map(str, CALC_OPERANDS)))
        return (
            *(native(f"digit-{digit}", "button", digit, title=r"^Calculator$") for digit in digits),
            native("multiply", "button", "Multiply", title=r"^Calculator$"),
            native("equals", "button", "Equals", title=r"^Calculator$"),
            native("display", "text|textbox", label_pattern=r"\d+(?: \d+)*", title=r"^Calculator$"),
        )
    raise ValueError("No desktop relevance annotations for this task.")


NATIVE_TASKS = {"mac-fixture", "mac-document", "mac-settings", "mac-calculator"}
ORACLE_WEB_IDS = {25, 43, 204, 238, 269}
ANNOTATED_TASKS = NATIVE_TASKS | {f"wa-{id}" for id in ORACLE_WEB_IDS}


@dataclass(frozen=True)
class LatestOrder:
    list_url: str
    href: str
    key: str


def local_url(base: str, address: str) -> str:
    url = urljoin(base, address)
    if (urlsplit(url).scheme, urlsplit(url).netloc) != (urlsplit(base).scheme, urlsplit(base).netloc):
        raise Unavailable("The annotation check expected a same-origin destination.")
    return url


def local_visit(page, address: str) -> None:
    visit(page, local_url(page.url, address))


def admin_link(page, label: str) -> str:
    href = page.locator("#nav a").filter(has_text=re.compile(rf"^\s*{re.escape(label)}\s*$")).first.get_attribute(
        "href", timeout=10_000,
    )
    if not href:
        raise Unavailable("The annotation check did not find the admin menu destination.")
    return local_url(page.url, href)


def latest_order(page) -> LatestOrder:
    list_url = admin_link(page, "Orders")
    tab = page.context.new_page()
    try:
        visit(tab, list_url)
        tab.locator(".data-row").first.wait_for(state="visible", timeout=15_000)
        grid = next((c for c in extract_page_sync(tab).collections if c.label == "Orders"), None)
        if grid is None or normalized_label(grid.sort) != "purchase date descend":
            raise Unavailable("The Orders grid is not sorted by newest purchase date.")
        for row in grid.rows:
            if row.key_quality == "position" or not any(
                cell.column == "status" and normalized_label(cell.text) == "complete" for cell in row.cells
            ):
                continue
            href = next((cell.href for cell in row.cells if "/order_id/" in cell.href), "")
            if href:
                return LatestOrder(list_url, local_url(tab.url, href), row.key)
            break
        raise Unavailable("No stable completed order is visible on the first Orders page.")
    finally:
        tab.close()


def path_pattern(address: str) -> str:
    path = urlsplit(address).path.split("/key/", 1)[0].rstrip("/")
    admin_key = r"(?:/key/[^/?#]+)?" if path.startswith("/admin/") else ""
    return rf"^{re.escape(path)}{admin_key}/?(?:[?#]|$)"


def category(id: str, label: str, path: str, parent: str, query: str = "") -> TargetMatcher:
    direct = re.escape(path)
    facet = rf"{re.escape(parent)}\?cat=\d+"
    return target(
        id, "link|menuitem", label_pattern=rf"{re.escape(normalized_label(label))}(?: \d+ items?)?",
        href=rf"^(?:{direct}(?:[?#]|$)|{facet}(?:&|$))", location=path_pattern(parent), query=query,
    )


def web_targets(config: dict, order: LatestOrder | None = None) -> tuple[TargetMatcher, ...]:
    tid = config["task_id"]
    expected = config["eval"][0]["expected"]["retrieved_data"]
    if tid == 25:
        product = path_pattern(config["start_urls"][0].removeprefix("__SHOPPING__"))
        review = r"^/review/product/listAjax/"
        return (
            target("reviews-tab", "link|tab", label_pattern=r"(?:\d+ reviews?|reviews?(?: \d+)?)",
                   location=product, query="customer reviews"),
            target("review-list", "collection", "Customer Reviews", columns=("Rating", "Author", "Content")),
            target("next-review-page", "link|button", "Page Next", href=review),
            *(target(f"review-row-{i}", "row", context="Customer Reviews", cells={"author": name},
                     query="print quality") for i, name in enumerate(expected, 1)),
        )
    if tid == 43:
        return (
            target("marketing", "link|menuitem", "Marketing", location=ADMIN, query="search terms"),
            target("search-terms", "link|menuitem", "Search Terms", href=SEARCH_TERMS, location=ADMIN),
            target("search-terms-grid", "collection", "Search Terms", columns=("Search Query", "Uses"),
                   location=SEARCH_TERMS),
            target("uses-sort", "other|button|columnheader", "Uses", context="Search Query", location=SEARCH_TERMS),
            *(target(f"search-row-{i}", "row", context="Search Terms", cells={"search-query": term},
                     location=SEARCH_TERMS, query="top search terms") for i, term in enumerate(expected, 1)),
        )
    if tid == 204:
        if order is None:
            raise ValueError("The completed-order annotation needs a stable row key.")
        detail = path_pattern(order.href)
        return (
            target("sales", "link|menuitem", "Sales", location=ADMIN, query="orders"),
            target("orders", "link|menuitem", "Orders", href=r"^/admin/sales/order/", location=ADMIN),
            target("orders-grid", "collection", "Orders", columns=("Purchase Date", "Status"), location=ORDERS),
            target("date-sort", "other|button|columnheader", "Purchase Date", location=ORDERS),
            target("status", "other|button|columnheader", "Status", location=ORDERS),
            target("filters", "button", "Filters", context="Orders", location=ORDERS),
            target("completed-order", "row", context="Orders", row_key=order.key, location=ORDERS, query="completed order"),
            target("order-view", "link", "View", href=detail, location=ORDERS, query="completed order"),
            target("order-items", "collection", columns=("Product", "Price"), location=detail),
            *(target(f"order-item-{i}", "row", label_pattern=rf".*\b{re.escape(normalized_label(item['name']))}\b.*",
                     location=detail, query="product name") for i, item in enumerate(expected, 1)),
        )
    destination = route(config["eval"][1])
    if tid == 269:
        path = urlsplit(destination).path
        parent, _, leaf = path.removesuffix(".html").rpartition("/")
        root, _, _ = parent.rpartition("/")
        return (
            category("clothing", "Clothing, Shoes & Jewelry", root + ".html", "/", "women shoes"),
            category("women", "Women", parent + ".html", root + ".html", "women shoes"),
            category("shoes", leaf, path, parent + ".html", "women shoes"),
            target("price-facets", "collection", "Price", columns=("Price",), location=path_pattern(path)),
            target("requested-price", "link|button|row", href=rf"^{re.escape(path)}\?{re.escape(urlsplit(destination).query)}$",
                   location=path_pattern(path)),
        )
    if tid == 238:
        return (
            category("video-games", "Video Games", VIDEO, "/", "PS4 accessories"),
            category("playstation", "PlayStation 4", PS4, VIDEO, "PS4 accessories"),
            category("accessories", "Accessories", ACCESSORIES, PS4, "PS4 accessories"),
            target("sort-field", "combobox", "Sort By", context="Price", location=path_pattern(ACCESSORIES)),
            target("sort-direction", "link|button", "Set Descending Direction", context="Sort By",
                   location=path_pattern(ACCESSORIES)),
            target("product-list", "collection", "Accessories", columns=("Title", "Price"),
                   location=path_pattern(ACCESSORIES)),
            target("target-product", "link|row", href=path_pattern(destination), location=path_pattern(ACCESSORIES),
                   query="most expensive"),
        )
    raise ValueError("No web relevance annotations for this task.")


def write_annotations(directory: Path, targets: tuple[TargetMatcher, ...]) -> Path:
    path = directory / "relevance-oracle.json"
    with path.open("x", encoding="utf-8") as stream:
        json.dump([asdict(matcher) for matcher in targets], stream)
    return path


def write_web_annotations(directory: Path, config: dict, page) -> Path:
    order = latest_order(page) if config["task_id"] == 204 else None
    return write_annotations(directory, web_targets(config, order))


def prepared_native_targets(task: Task, ready: Prepared) -> tuple[TargetMatcher, ...]:
    filename = next((window.title for window in ready.targets if window.app == "TextEdit"), "")
    return native_targets(task.id, filename) if filename else native_targets(task.id)


@contextmanager
def prepare_native_oracle(task: Task, setup: AbstractContextManager[Prepared]):
    with setup as ready, tempfile.TemporaryDirectory(prefix="canary-oracle-") as temp:
        yield replace(ready, relevance_oracle=write_annotations(Path(temp), prepared_native_targets(task, ready)))


def match_capture(oracle: RelevanceOracle, page: Page, adapter: str) -> set[str]:
    state = SurfaceState("coverage", adapter, "surface")
    return oracle.matched_ids(page, navigation_edges(page, state))


def check_web(config: dict, page, oracle: RelevanceOracle, order: LatestOrder | None,
              start: set[str], later: set[str]) -> None:
    tid = config["task_id"]

    def observe(into: set[str]) -> None:
        into.update(match_capture(oracle, extract_page_sync(page), "web"))

    observe(start)
    if tid == 25:
        page.locator("#tab-label-reviews-title").click(timeout=10_000)
        reviews = page.locator(".review-item").first
        reviews.wait_for(state="attached", timeout=10_000)
        if not reviews.is_visible():
            page.locator("#tab-label-reviews-title").click(timeout=10_000)
        seen = set()
        for _ in range(10):
            observe(later)
            next_page = page.locator("#product-review-container .pages-next, #product-review-container .action.next")
            if not next_page.count():
                break
            href = next_page.first.get_attribute("href")
            if not href or href in seen:
                break
            seen.add(href)
            local_visit(page, href)
    elif tid in {43, 204}:
        menu = "marketing" if tid == 43 else "sales"
        link = "Search Terms" if order is None else "Orders"
        page.locator(f"#nav li.item-{menu} > a").first.click(timeout=10_000)
        page.locator("#nav a:visible").filter(
            has_text=re.compile(rf"^\s*{link}\s*$"),
        ).first.click(trial=True, timeout=10_000)
        observe(later)
        local_visit(page, admin_link(page, link) if order is None else order.list_url)
        if order is None:
            page.get_by_role("columnheader", name="Uses", exact=True).wait_for(timeout=15_000)
        else:
            page.locator(".data-row").first.wait_for(state="visible", timeout=15_000)
            page.locator("th.data-grid-th:visible").filter(has_text="Purchase Date").first.wait_for(timeout=15_000)
        observe(later)
        if order:
            local_visit(page, order.href)
            page.locator("table.edit-order-table tbody tr").first.wait_for(timeout=15_000)
            observe(later)
    else:
        if tid == 269:
            path = urlsplit(route(config["eval"][1])).path
            pieces = path.removesuffix(".html").split("/")
            paths = ["/".join(pieces[:i]) + ".html" for i in range(2, len(pieces) + 1)]
        else:
            sort = urlencode({"product_list_order": "price", "product_list_dir": "desc"})
            paths = [VIDEO, PS4, ACCESSORIES, f"{ACCESSORIES}?{sort}"]
        for path in paths:
            local_visit(page, path)
            observe(later)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--surface", required=True, choices=("web", "macos"))
    parser.add_argument("--task", action="append")
    parser.add_argument("--webarena-root", type=Path, default=REPO / "runs/webarena")
    parser.add_argument("--axdump", type=Path)
    parser.add_argument("--fixture", type=Path)
    args = parser.parse_args()
    tasks = [task for task in task_set() if task.id in ANNOTATED_TASKS and task.surface == args.surface
             and (not args.task or task.id in args.task)]
    if args.task and set(args.task) != {task.id for task in tasks}:
        parser.error("select annotated tasks from the chosen surface")
    failures = 0
    for task in tasks:
        start: set[str] = set()
        later: set[str] = set()
        targets = native_targets(task.id) if task.surface == "macos" else ()
        status = ""
        try:
            if task.surface == "web":
                def inspect(_directory, config, page):
                    nonlocal targets
                    order = latest_order(page) if config["task_id"] == 204 else None
                    targets = web_targets(config, order)
                    check_web(config, page, RelevanceOracle(targets), order, start, later)

                with prepare_web(task, args.webarena_root.resolve(), oracle_setup=inspect):
                    pass
            else:
                with prepare_desktop(task, args.axdump, args.fixture) as ready:
                    targets = prepared_native_targets(task, ready)
                    oracle = RelevanceOracle(targets)
                    for window in ready.targets:
                        start.update(match_capture(oracle, mac_page(window, ready.axdump), "ax"))
                    if task.id == "mac-settings":
                        ready.oracle()
                        later.update(match_capture(oracle, mac_page(ready.targets[0], ready.axdump), "ax"))
        except Exception as exc:
            status = str(exc) if isinstance(exc, Unavailable) else type(exc).__name__
        matched = start | later
        if targets and (not status or matched):
            missing = ", ".join(matcher.id for matcher in targets if matcher.id not in matched)
            detail = f"{len(start)}/{len(targets)} at start, {len(matched)}/{len(targets)} total"
            if missing:
                detail += f"; not observed: {missing}"
            if status:
                detail += f"; stopped: {status}"
        else:
            detail = f"unavailable ({status})"
        print(f"{task.id}: {detail}")
        failures += bool(status or not start)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
