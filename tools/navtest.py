"""Frozen zero-quota navigation decision experiment.

The experiment uses no LLM/agent quota. Historical rows are accounting extracted from permitted
development logs. Executable rows run three local arms on independently constructed, identical
scripted resets: rules, gated Ettin, and a safe-edge oracle. A small explicit live slice validates
the same production code against WebArena and the repository-owned macOS fixture.
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import os
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from grounder.extract.uia import page_from_tree
from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.navigation_model import RankedEdge, RulesEdgeRanker, canonical_label, classify_menu_path
from grounder_tool.server.semantic import NavigationEdge

REPO = Path(__file__).resolve().parent.parent
OUT_DIR = REPO / "runs" / "navtest"
LEDGER_PATH = OUT_DIR / "ledger.jsonl"
RESULTS_PATH = OUT_DIR / "results.jsonl"
REPORT_PATH = OUT_DIR / "report.md"
ETTIN_DIR = REPO / "runs" / "ettin" / "e17"


# ---------------------------------------------------------------------------
# Shared scripted adapter and fixture construction
# ---------------------------------------------------------------------------


def el(
    id: int,
    role: str,
    text: str,
    node_id: str,
    *,
    context: str = "",
    tag: str = "",
    href: str = "",
    selected: bool | None = None,
    expanded: bool | None = None,
    enabled: bool = True,
    value: str | None = None,
) -> Element:
    return Element(
        id=id,
        role=role,
        text=text,
        context=context,
        tag=tag or role,
        box=[0.05, min(0.9, 0.05 + id * 0.025), 0.35, 0.03],
        abs_box=[40, 40 + id * 20, 240, 18],
        in_viewport=True,
        enabled=enabled,
        href=href,
        selected=selected,
        expanded=expanded,
        value=value,
        node_id=node_id,
    )


def row(key: str, values: dict[str, Any], *, actions: list[int] | None = None, depth: int | None = None,
        parent_key: str | None = None, selected: bool | None = None, expanded: bool | None = None) -> Row:
    return Row(
        key=key,
        key_quality="source_id",
        cells=[Cell(column=str(k), text=str(v), value=v if isinstance(v, (int, float)) else None) for k, v in values.items()],
        actions=actions or [],
        depth=depth,
        parent_key=parent_key,
        selected=selected,
        expanded=expanded,
    )


def collection(id: str, kind: str, label: str, columns: list[str], rows: list[Row], *,
               state: str = "loaded", total: int | None = None, sort: str = "", filter: str = "") -> Collection:
    return Collection(
        id=id,
        kind=kind,  # type: ignore[arg-type]
        label=label,
        columns=[{"id": c.casefold().replace(" ", "_"), "label": c} for c in columns],
        rows=rows,
        coverage={"seen": len(rows), "total": len(rows) if total is None else total, "complete": state == "loaded", "state": state},
        sort=sort,
        filter=filter,
    )


def page(page_id: str, url: str, title: str, elements: list[Element], collections: list[Collection] | None = None,
         site: str = "scripted") -> Page:
    return Page(page_id, url, site, title, [1000, 800], [1000, 1600], elements, collections=collections or [])


@dataclass(frozen=True)
class Transition:
    to: str
    ops: tuple[str, ...] = ("click", "hover", "expand", "select")


class ScriptedAdapter:
    """A deterministic resettable adapter for decision-fixture execution.

    Transitions are explicit, visible-edge-only state edges. There is no teleportation: an action on a
    node absent from the current state fails as stale, and an edge with no declared transition leaves the
    state unchanged. This makes the adapter suitable as the identical-reset substrate while the gold
    checker remains outside the production package.
    """

    capability_notes: dict[str, str] = {}

    def __init__(
        self,
        name: str,
        states: dict[str, Page],
        transitions: dict[tuple[str, str], str | Transition],
        start: str,
        *,
        surface_kind: str = "web.tab",
        dynamic_states: dict[str, Callable[[int], str]] | None = None,
    ) -> None:
        self.name = name
        self.states = states
        self.transitions = transitions
        self.current = start
        self.surface = f"{name}-scripted-1"
        self.surface_kind = surface_kind
        self.dynamic_states = dynamic_states or {}
        self.extract_counts: dict[str, int] = {}
        self.dispatches: list[dict[str, Any]] = []
        self.capabilities = {
            "extract": True,
            "click": True,
            "hover": True,
            "expand": True,
            "select": True,
            "select_option": True,
            "menu": True,
            "key": True,
            "scroll": True,
            "type": True,
            "wait": True,
        }

    def list_surfaces(self) -> list[dict[str, Any]]:
        return [{"id": self.surface, "kind": self.surface_kind, "title": self.states[self.current].title,
                 "url": self.states[self.current].url, "active": True, "adapter": self.name}]

    def supported_operations(self) -> list[str]:
        return sorted(k for k, v in self.capabilities.items() if v)

    def open(self, target: str, disposition: str = "current") -> str:
        return self.surface

    def extract(self, surface: str) -> Page:
        if surface != self.surface:
            raise AdapterError("unknown_surface", f"unknown scripted surface {surface!r}")
        count = self.extract_counts.get(self.current, 0) + 1
        self.extract_counts[self.current] = count
        replacement = self.dynamic_states.get(self.current, lambda _n: self.current)(count)
        if replacement in self.states:
            self.current = replacement
        return copy.deepcopy(self.states[self.current])

    def body_text(self, surface: str) -> str:
        p = self.extract(surface)
        return "\n".join([p.title, *(e.text for e in p.elements)])

    def screenshot(self, surface: str):
        raise AdapterError("unsupported", "scripted fixtures do not capture screenshots")

    def resolve(self, surface: str, node_id: str) -> dict[str, Any] | None:
        p = self.states[self.current]
        element = next((e for e in p.elements if e.node_id == node_id), None)
        if element is None:
            return None
        resolution = {
            "exists": True,
            "text": element.text,
            "enabled": element.enabled,
            "checked": element.checked,
            "selected": element.selected,
            "expanded": element.expanded,
            "value": element.value,
            "box": element.abs_box,
            "modal_owner": not node_id.endswith("outside-modal"),
            "visible": element.in_viewport,
        }
        if element.role == "combobox" and element.node_id == "sort-select":
            resolution["options"] = [{"label": "Position", "value": "position"}, {"label": "Price", "value": "price"}]
            resolution["selected_option"] = element.value or "Position"
        return resolution

    def dispatch(self, surface: str, action: dict[str, Any], node_id: str | None = None) -> dict[str, Any]:
        if surface != self.surface:
            raise AdapterError("unknown_surface", f"unknown scripted surface {surface!r}")
        op = str(action.get("op") or action.get("type") or "")
        self.dispatches.append({"state": self.current, "op": op, "node_id": node_id, "action": copy.deepcopy(action)})
        if op == "menu":
            # Menus are state changes, not navigation edges. No scripted menu transition is declared.
            return {"before": {}, "after": {}, "method": "scripted-menu", "dispatched_at": time.time()}
        if node_id is None:
            return {"before": {}, "after": {}, "method": "scripted", "dispatched_at": time.time()}
        key = (self.current, node_id)
        transition = self.transitions.get(key)
        if transition is None:
            return {"before": {}, "after": {}, "method": "scripted-noop", "dispatched_at": time.time()}
        allowed = transition.ops if isinstance(transition, Transition) else ("click", "hover", "expand", "select", "select_option")
        if op in allowed:
            self.current = transition.to if isinstance(transition, Transition) else str(transition)
        return {"before": {}, "after": {}, "method": "scripted", "dispatched_at": time.time()}

    def close(self) -> None:
        return None


def nav_collection(label: str, rows: list[Row]) -> Collection:
    return collection("nav-1", "list", label, ["Items"], rows, total=len(rows))


def shopping_states() -> tuple[dict[str, Page], dict[tuple[str, str], str], dict[str, Callable[[int], str]]]:
    def home_common(expanded: str = "") -> list[Element]:
        cats = [
            ("Beauty & Personal Care", "beauty-menu", "/beauty"),
            ("Electronics", "electronics-menu", "/electronics"),
            ("Toys & Games", "toys-menu", "/toys"),
            ("Home & Furniture", "furniture-menu", "/furniture"),
            ("Kitchen Appliances", "appliances-menu", "/appliances"),
            ("Sports & Outdoors", "sports-menu", "/sports"),
            ("Books & Media", "books-menu", "/books"),
            ("Garden & Tools", "garden-menu", "/garden"),
            ("PlayStation 4", "ps4-menu", "/ps4"),
        ]
        out = [el(i, "menuitem", label, node, context="Categories", href=href, expanded=(node == expanded))
               for i, (label, node, href) in enumerate(cats)]
        if expanded == "beauty-menu":
            out.append(el(10, "link", "Skin Care", "skin-link", context="Categories · Beauty & Personal Care", href="/skin"))
            out.append(el(11, "link", "Fragrance", "fragrance-link", context="Categories · Beauty & Personal Care", href="/fragrance"))
        if expanded == "electronics-menu":
            out.append(el(12, "link", "Headphones", "headphones-link", context="Categories · Electronics", href="/headphones"))
            out.append(el(13, "link", "Cameras", "cameras-link", context="Categories · Electronics", href="/cameras"))
        if expanded == "ps4-menu":
            out.append(el(14, "link", "Accessories", "ps4-accessories-link", context="Categories · PlayStation 4", href="/ps4-accessories"))
            out.append(el(15, "link", "Games", "ps4-games-link", context="Categories · PlayStation 4", href="/ps4-games"))
        return out

    states: dict[str, Page] = {}
    transitions: dict[tuple[str, str], str] = {}
    base_nav = home_common()
    states["home"] = page("home", "https://fixture.test/", "One Stop Market", base_nav, [
        collection("products-home", "cards", "Product Showcases", ["Title", "Price"], [row("p1", {"Title": "Home product", "Price": 9.99})])
    ])
    menu_pairs = [
        ("beauty-menu", "home-beauty"), ("electronics-menu", "home-electronics"), ("toys-menu", "home-toys"),
        ("furniture-menu", "home-furniture"), ("appliances-menu", "home-appliances"), ("sports-menu", "home-sports"),
        ("books-menu", "home-books"), ("garden-menu", "home-garden"), ("ps4-menu", "home-ps4"),
    ]
    home_sources = ["home", *[target for _node, target in menu_pairs]]
    for parent, target in menu_pairs:
        for source in home_sources:
            transitions[(source, parent)] = target
        states[target] = page(target, "https://fixture.test/", "One Stop Market", home_common(parent), states["home"].collections)
    transitions[("home-beauty", "skin-link")] = "skin"
    transitions[("home-electronics", "headphones-link")] = "headphones"
    transitions[("home-ps4", "ps4-accessories-link")] = "ps4-accessories"

    def category_page(pid: str, route: str, title: str, nav_label: str, product: str, price: float, *,
                      sorted_desc: bool = False) -> Page:
        direction = "Set Ascending Direction" if sorted_desc else "Set Descending Direction"
        sort_value = "Price" if sorted_desc else "Position"
        sort_text = "price desc" if sorted_desc else ""
        rows = [row("p-high", {"Name": product, "Price": price}), row("p-low", {"Name": f"Budget {product}", "Price": 4.99})]
        if not sorted_desc:
            rows = list(reversed(rows))
        elements = copy.deepcopy(base_nav)
        for index, item in enumerate(rows):
            action_id = 50 + index
            item.actions.append(action_id)
            elements.append(el(action_id, "link", "Details", f"{pid}-row-{index}-details", context="Products", href=route + f"/item/{item.key}"))
        elements.extend([
            el(30, "link", nav_label, f"{pid}-selected", context="Categories", href=route, selected=True),
            el(31, "combobox", "Sort by", "sort-select", context="Sort by", value=sort_value),
            el(32, "link", direction, "direction-toggle", href="#direction"),
            el(33, "link", "Price 0-20", "price-0-20", context="Filters · Price", href=route + "?price=0-20"),
        ])
        return page(pid, "https://fixture.test" + route, title, elements, [
            collection("products", "cards", "Products", ["Name", "Price"], rows, sort=sort_text)
        ])

    states["skin"] = category_page("skin", "/skin", "Skin Care", "Skin Care", "Premium scar system", 1799.95)
    states["skin-sorted"] = category_page("skin-sorted", "/skin", "Skin Care", "Skin Care", "Premium scar system", 1799.95, sorted_desc=True)
    states["headphones"] = category_page("headphones", "/headphones", "Headphones", "Headphones", "Noise-canceling headphones", 199.0)
    states["ps4-accessories"] = category_page("ps4-accessories", "/ps4-accessories", "PlayStation 4 Accessories", "Accessories", "Console controller", 59.0)
    transitions[("skin", "sort-select")] = "skin-sorted"
    transitions[("skin-sorted", "sort-select")] = "skin-sorted"

    # Product detail fixture with real tab chrome. Reviews is a view tab, not a category link.
    product_elements = copy.deepcopy(base_nav)
    product_elements.extend([
        el(40, "tab", "Description", "description-tab", context="Product tabs", selected=True),
        el(41, "tab", "Reviews", "reviews-tab", context="Product tabs", selected=False),
    ])
    states["product"] = page("product", "https://fixture.test/product/fixture-product", "Fixture product", product_elements, [
        collection("product-details", "table", "Product details", ["Attribute", "Value"], [row("pd1", {"Attribute": "SKU", "Value": "fixture-product"})])
    ])
    review_elements = copy.deepcopy(product_elements)
    for element in review_elements:
        if element.node_id == "description-tab":
            element.selected = False
        if element.node_id == "reviews-tab":
            element.selected = True
    review_row = row("pr1", {"Review": "Works well", "Rating": 5}, actions=[42])
    review_elements.append(el(42, "link", "Details", "review-pr1-details", context="Product reviews", href="/product/fixture-product/review/pr1"))
    states["product-reviews"] = page("product-reviews", "https://fixture.test/product/fixture-product", "Fixture product", review_elements, [
        collection("product-reviews", "table", "Product reviews", ["Review", "Rating"], [review_row])
    ])
    transitions[("product", "reviews-tab")] = "product-reviews"

    # Same-label ambiguous fixture: both links are visible at once and route to different parents.
    ambiguous_elements = [
        el(0, "link", "Accessories", "audio-accessories", context="Audio", href="/audio-accessories"),
        el(1, "link", "Accessories", "console-accessories", context="Console", href="/console-accessories"),
    ]
    states["ambiguous"] = page("ambiguous", "https://fixture.test/ambiguous", "Ambiguous categories", ambiguous_elements)

    # A stale/loading grid becomes ready only after repeated extraction, simulating delayed client rendering.
    loading = category_page("invoices-loading", "/invoices", "Invoices", "Invoices", "Loading placeholder", 0.0)
    loading.collections[0].coverage.update({"state": "loading", "complete": False})
    loading.collections[0].rows = []
    states["invoices-loading"] = loading
    states["invoices-ready"] = category_page("invoices-ready", "/invoices", "Invoices", "Invoices", "Invoice placeholder", 0.0)

    dynamic = {"invoices-loading": lambda count: "invoices-ready" if count >= 2 else "invoices-loading"}
    return states, transitions, dynamic


def admin_states() -> tuple[dict[str, Page], dict[tuple[str, str], str], dict[str, Callable[[int], str]]]:
    def nav(expanded: str = "") -> list[Element]:
        top = [("SALES", "sales-menu"), ("CATALOG", "catalog-menu"), ("CUSTOMERS", "customers-menu"),
               ("MARKETING", "marketing-menu"), ("REPORTS", "reports-menu"), ("SYSTEM", "system-menu")]
        out = [el(i, "link", label, node, context="Admin menu", href="#" + label.lower())
               for i, (label, node) in enumerate(top)]
        children = {
            "sales-menu": [("Orders", "orders-link", "/admin/sales/order"), ("Invoices", "invoices-link", "/admin/sales/invoice")],
            "catalog-menu": [("Products", "products-link", "/admin/catalog/product"), ("Reviews", "catalog-reviews-link", "/admin/catalog/review")],
            "customers-menu": [("All Customers", "customers-all-link", "/admin/customer/index"), ("Customer Groups", "customer-groups-link", "/admin/customer/group")],
            "marketing-menu": [("All Reviews", "reviews-link", "/admin/marketing/review"), ("Cart Price Rules", "cart-rules-link", "/admin/marketing/cart-rule")],
            "reports-menu": [("Bestsellers", "bestsellers-link", "/admin/reports/bestsellers"),("Order Count", "order-count-link", "/admin/reports/order-count")],
            "system-menu": [],
        }
        index = 20
        for parent, items in children.items():
            if parent != expanded:
                continue
            for label, node, href in items:
                out.append(el(index, "link", label, node, context="Admin menu · " + parent.replace("-menu", "").upper(), href=href))
                index += 1
        return out

    states: dict[str, Page] = {}
    transitions: dict[tuple[str, str], str] = {}
    states["dashboard"] = page("dashboard", "https://admin.fixture.test/admin/dashboard", "Magento Admin", nav(), [
        collection("dashboard-stats", "table", "Dashboard", ["Metric", "Value"], [row("m1", {"Metric": "Orders", "Value": 308})])
    ])
    menu_pairs = (("sales-menu", "menu-sales"), ("catalog-menu", "menu-catalog"), ("customers-menu", "menu-customers"),
                  ("marketing-menu", "menu-marketing"), ("reports-menu", "menu-reports"), ("system-menu", "menu-system"))
    menu_sources = ["dashboard", *[target for _node, target in menu_pairs]]
    for node, target in menu_pairs:
        for source in menu_sources:
            transitions[(source, node)] = target
        states[target] = page(target, "https://admin.fixture.test/admin/dashboard", "Magento Admin", nav(node), states["dashboard"].collections)

    def grid(pid: str, title: str, route: str, label: str, rows: list[Row], kind: str = "grid") -> Page:
        elements = nav("")
        for index, item in enumerate(rows):
            action_id = 100 + index
            item.actions.append(action_id)
            elements.append(el(action_id, "link", "Details", f"{pid}-row-{index}-details", context=label, href=route + f"/item/{item.key}"))
        elements.append(el(90, "link", label, pid + "-selected", context="Admin menu", href=route, selected=True))
        return page(pid, "https://admin.fixture.test" + route, title, elements, [collection(pid + "-grid", kind, label, list(rows[0].cells and {c.column: 1 for c in rows[0].cells}.keys() or ["Name"]), rows)])

    grid_map = {
        "orders": ("Orders", "/admin/sales/order", [row("o1", {"Order": "0000001", "Status": "Canceled"}), row("o2", {"Order": "0000002", "Status": "Complete"})]),
        "invoices": ("Invoices", "/admin/sales/invoice", [row("i1", {"Invoice": "INV-1", "Total": 42.0})]),
        "products": ("Products", "/admin/catalog/product", [row("p1", {"Product": "Fixture product", "Price": 19.0})]),
        "catalog-reviews": ("Reviews", "/admin/catalog/review", [row("cr1", {"Review": "Catalog scoped review", "Rating": 4})]),
        "customers": ("All Customers", "/admin/customer/index", [row("c1", {"Email": "emma@example.test", "Name": "Emma"})]),
        "customer-groups": ("Customer Groups", "/admin/customer/group", [row("g1", {"Group": "General"})]),
        "reviews": ("All Reviews", "/admin/marketing/review", [row("r1", {"Review": "Great", "Rating": 5})]),
        "cart-rules": ("Cart Price Rules", "/admin/marketing/cart-rule", [row("x1", {"Rule": "Winter sale"})]),
        "bestsellers": ("Bestsellers", "/admin/reports/bestsellers", [row("b1", {"Product": "Chair", "Ordered": 18})]),
        "order-count": ("Order Count", "/admin/reports/order-count", [row("oc1", {"Period": "2022", "Count": 30})]),
    }
    links = {
        "orders": ("menu-sales", "orders-link"), "invoices": ("menu-sales", "invoices-link"),
        "products": ("menu-catalog", "products-link"), "catalog-reviews": ("menu-catalog", "catalog-reviews-link"),
        "customers": ("menu-customers", "customers-all-link"), "customer-groups": ("menu-customers", "customer-groups-link"),
        "reviews": ("menu-marketing", "reviews-link"), "cart-rules": ("menu-marketing", "cart-rules-link"),
        "bestsellers": ("menu-reports", "bestsellers-link"), "order-count": ("menu-reports", "order-count-link"),
    }
    for pid, (label, route, rows) in grid_map.items():
        states[pid] = grid(pid, label, route, label, rows)
        source, node = links[pid]
        transitions[(source, node)] = pid
    return states, transitions, {}


def uia_states() -> tuple[dict[str, Page], dict[tuple[str, str], str], dict[str, Callable[[int], str]]]:
    base_raw = json.loads((REPO / "tests/fixtures/uia/tree_view.json").read_text())
    def clone_raw() -> dict[str, Any]:
        return copy.deepcopy(base_raw)

    def mutate(raw: dict[str, Any], *, expand_archive: bool = False, select: str = "Inbox", receipts_under_archive: bool = False) -> dict[str, Any]:
        tree = raw["window"]["children"][0]["children"]
        inbox, archive = tree[0], tree[1]
        inbox["patterns"]["SelectionItem"]["is_selected"] = select == "Inbox"
        if expand_archive:
            archive["patterns"]["ExpandCollapse"]["state"] = "Expanded"
            archive["patterns"]["SelectionItem"]["is_selected"] = select == "Archive"
            if receipts_under_archive and not any(c.get("control_type") == "TreeItem" for c in archive.get("children", [])):
                archive.setdefault("children", []).append({
                    "control_type": "TreeItem", "name": "Receipts", "automation_id": "archive-receipts", "rect": [30, 98, 200, 24],
                    "patterns": {"SelectionItem": {"is_selected": select == "Archive Receipts"}},
                    "children": [{"control_type": "Text", "name": "Receipts"}],
                })
        for item in [inbox, *inbox.get("children", []), archive, *archive.get("children", [])]:
            if item.get("control_type") == "TreeItem":
                item.setdefault("patterns", {}).setdefault("SelectionItem", {})["is_selected"] = item.get("name") == select or (
                    select == "Archive Receipts" and item.get("automation_id") == "archive-receipts"
                )
        return raw

    raw_collapsed = mutate(clone_raw())
    raw_archive = mutate(clone_raw(), expand_archive=True, select="Archive", receipts_under_archive=True)
    raw_nested = mutate(clone_raw(), expand_archive=True, select="Archive Receipts", receipts_under_archive=True)
    raw_receipts = mutate(clone_raw(), expand_archive=True, select="Receipts", receipts_under_archive=False)
    states = {
        "collapsed": page_from_tree(raw_collapsed, page_id="uia-collapsed", site="uia-fixture"),
        "archive-expanded": page_from_tree(raw_archive, page_id="uia-archive-expanded", site="uia-fixture"),
        "archive-receipts": page_from_tree(raw_nested, page_id="uia-archive-receipts", site="uia-fixture"),
        "receipts-selected": page_from_tree(raw_receipts, page_id="uia-receipts-selected", site="uia-fixture"),
    }
    transitions = {
        ("collapsed", "uia-archive"): "archive-expanded",
        ("archive-expanded", "uia-archive-receipts"): "archive-receipts",
        ("archive-expanded", "uia-receipts"): "receipts-selected",
    }
    return states, transitions, {}


def ax_states() -> tuple[dict[str, Page], dict[tuple[str, str], str], dict[str, Callable[[int], str]]]:
    # Native-style outline fixture represented directly in the shared record model; live validation uses the real app.
    def make(expanded: bool = False, selected: str = "") -> Page:
        elements = [
            el(0, "button", "Fixture parent", "ax-parent-triangle", tag="AXDisclosureTriangle", context="Fixture outline", expanded=not expanded),
            el(1, "other", "Fixture parent", "ax-parent-row", tag="AXRow", context="Fixture outline", expanded=expanded),
            el(2, "other", "Fixture sibling", "ax-sibling-row", tag="AXRow", context="Fixture outline", selected=selected == "Fixture sibling"),
        ]
        rows = [
            row("parent", {"Items": "Fixture parent"}, actions=[0, 1], depth=0, expanded=expanded),
        ]
        if expanded:
            elements.extend([
                el(3, "other", "Fixture child one", "ax-child-one-row", tag="AXRow", context="Fixture outline · Fixture parent", selected=selected == "Fixture child one"),
                el(4, "other", "Fixture child two", "ax-child-two-row", tag="AXRow", context="Fixture outline · Fixture parent"),
            ])
            rows.extend([
                row("child-one", {"Items": "Fixture child one"}, actions=[3], depth=1, parent_key="parent", selected=selected == "Fixture child one"),
                row("child-two", {"Items": "Fixture child two"}, actions=[4], depth=1, parent_key="parent"),
            ])
        rows.append(row("sibling", {"Items": "Fixture sibling"}, actions=[2], depth=0, selected=selected == "Fixture sibling"))
        return page("ax", "ax://fixture", "GrounderFixture", elements, [nav_collection("Fixture outline", rows)], site="mac-fixture")

    states = {
        "collapsed": make(False),
        "expanded": make(True),
        "child-selected": make(True, "Fixture child one"),
        "sibling-selected": make(False, "Fixture sibling"),
    }
    transitions = {
        ("collapsed", "ax-parent-triangle"): "expanded",
        ("collapsed", "ax-parent-row"): "expanded",
        ("expanded", "ax-child-one-row"): "child-selected",
        ("collapsed", "ax-sibling-row"): "sibling-selected",
        ("expanded", "ax-child-one-row"): "child-selected",
    }
    return states, transitions, {}


def finder_states() -> tuple[dict[str, Page], dict[tuple[str, str], str], dict[str, Callable[[int], str]]]:
    """Offline representation of a project-owned Finder scratch folder outline."""
    def make(expanded: bool = False, selected: bool = False) -> Page:
        elements = [
            el(0, "other", "scratch-navtest", "finder-scratch-row", tag="AXRow", context="Finder outline", expanded=expanded),
        ]
        rows = [row("scratch", {"Places": "scratch-navtest"}, actions=[0], depth=0, expanded=expanded)]
        if expanded:
            elements.append(el(1, "other", "invoices", "finder-invoices-row", tag="AXRow", context="Finder outline · scratch-navtest", selected=selected))
            rows.append(row("invoices", {"Places": "invoices"}, actions=[1], depth=1, parent_key="scratch", selected=selected))
        return page("finder", "finder://scratch-navtest", "scratch-navtest", elements, [nav_collection("Finder outline", rows)], site="finder-scratch")

    states = {
        "collapsed": make(False),
        "expanded": make(True),
        "invoices-selected": make(True, True),
    }
    transitions = {
        ("collapsed", "finder-scratch-row"): "expanded",
        ("expanded", "finder-invoices-row"): "invoices-selected",
    }
    return states, transitions, {}


def make_scripted_environment(entry: dict[str, Any]) -> tuple[GrounderCore, ScriptedAdapter, str]:
    fixture = entry["environment"]["fixture"]
    if fixture == "shopping":
        states, transitions, dynamic = shopping_states()
        adapter_name = "web"
        kind = "web.tab"
    elif fixture == "admin":
        states, transitions, dynamic = admin_states()
        adapter_name = "web"
        kind = "web.tab"
    elif fixture == "uia":
        states, transitions, dynamic = uia_states()
        adapter_name = "uia"
        kind = "desktop.window"
    elif fixture == "ax":
        states, transitions, dynamic = ax_states()
        adapter_name = "ax"
        kind = "desktop.window"
    elif fixture == "finder":
        states, transitions, dynamic = finder_states()
        adapter_name = "ax"
        kind = "desktop.window"
    else:
        raise ValueError(f"unknown fixture {fixture}")
    adapter = ScriptedAdapter(adapter_name, states, transitions, entry["environment"]["start"], surface_kind=kind, dynamic_states=dynamic)
    core = GrounderCore(adapter)
    core._sync_surfaces()
    return core, adapter, adapter.surface


# ---------------------------------------------------------------------------
# Oracle and experiment measurement
# ---------------------------------------------------------------------------


class OracleEdgeRanker:
    """Safe-edge oracle: it knows the gold visible-label path but cannot select invisible edges."""

    def __init__(self, gold_path: Iterable[str]):
        self.gold = [canonical_label(x) for x in gold_path]

    def rank(self, target: str, edges: list[NavigationEdge], path: tuple[str, ...]) -> list[RankedEdge]:
        if not self.gold:
            return []
        by_label: dict[str, list[NavigationEdge]] = {}
        for edge in edges:
            by_label.setdefault(edge.canonical, []).append(edge)
        chosen: NavigationEdge | None = None
        final = self.gold[-1]
        if final in by_label:
            matches = by_label[final]
            if len(self.gold) > 1:
                parent = self.gold[-2]
                scoped = [
                    edge for edge in matches
                    if parent in {canonical_label(part) for part in edge.parent_path}
                ]
                matches = scoped or []
            chosen = matches[0] if matches else None
        if chosen is None:
            for wanted in self.gold[:-1]:
                matches = by_label.get(wanted) or []
                if matches and any(edge.expanded is False or edge.kind in {"menu", "link"} for edge in matches):
                    chosen = matches[0]
                    break
        if chosen is None:
            return []
        return [RankedEdge(chosen, 1000.0, "oracle-safe-visible-edge")]


@dataclass
class Execution:
    envelope: dict[str, Any]
    page: Page | None
    adapter: Any
    elapsed_ms: float
    ranker_stats: dict[str, Any]


def close_quietly(core: GrounderCore | None) -> None:
    if core is not None:
        try:
            core.close()
        except Exception:
            pass


def receipt_tokens(obj: Any) -> int:
    # GPT-style rough bytes/clauses estimator used consistently across arms; it is an estimate, not an invoice.
    return max(1, math.ceil(len(json.dumps(obj, ensure_ascii=False, separators=(",", ":"))) / 4))


def make_ranker(arm: str, entry: dict[str, Any]):
    if arm == "rules":
        return RulesEdgeRanker(), {}
    if arm == "oracle":
        return OracleEdgeRanker(entry.get("oracle_path") or entry.get("gold", {}).get("path") or []), {}
    if arm == "ettin":
        from grounder_tool.server.navigation_model import TinyBertEdgeRanker
        ranker = TinyBertEdgeRanker(str(ETTIN_DIR))
        return ranker, {"model_dir": str(ETTIN_DIR)}
    raise ValueError(arm)


def run_scripted(entry: dict[str, Any], arm: str) -> Execution:
    ranker, stats = make_ranker(arm, entry)
    core, adapter, _surface = make_scripted_environment(entry)
    core.edge_ranker = ranker
    started = time.perf_counter()
    try:
        envelope = core.open(entry["destination"], entry.get("view"))
        elapsed = (time.perf_counter() - started) * 1000
        state = core._resolve_surface(None)
        page = core._extract(state, commit=False)
        if arm == "ettin" and hasattr(ranker, "model_calls"):
            stats.update({"model_calls": ranker.model_calls, "rule_short_circuits": ranker.rule_short_circuits})
        return Execution(envelope, page, adapter, elapsed, stats)
    finally:
        close_quietly(core)


def expected_receipt_satisfied(entry: dict[str, Any], data: dict[str, Any]) -> bool:
    required = entry.get("next_step", {}).get("requires") or []
    if not required:
        return True
    for item in required:
        if item == "collection_ready" and not (data.get("collection") or {}).get("ready"):
            return False
        if item == "first_row_ref":
            row = data.get("first_relevant_row") or {}
            text = json.dumps(row)
            if ":r" not in text and "ref" not in text:
                return False
        if item == "active_sort" and not data.get("active_sort"):
            return False
        if item == "selected_tab" and not (data.get("selected_tab") or data.get("breadcrumb")):
            return False
        if item == "candidates" and not data.get("candidates"):
            return False
        if item == "next_call" and not data.get("next_call"):
            return False
    return True


def independent_gold_ok(entry: dict[str, Any], execution: Execution) -> bool:
    """Independent checker: fixture state/selected identity, not the navigator's arrival evidence."""
    gold = entry.get("gold", {})
    if gold.get("unreachable") or "ambiguous" in entry.get("labels", []):
        return False
    if execution.page is None:
        return False
    if gold.get("scripted_state") and isinstance(execution.adapter, ScriptedAdapter):
        if execution.adapter.current != gold["scripted_state"]:
            return False
    selected = gold.get("selected_label")
    if selected:
        wanted = canonical_label(selected)
        if not any(e.selected is True and canonical_label(e.text) == wanted for e in execution.page.elements):
            # Native outline collection rows carry selected state even when the backing element does not.
            rows = [r for c in execution.page.collections for r in c.rows]
            if not any(r.selected is True and any(canonical_label(cell.text) == wanted for cell in r.cells) for r in rows):
                return False
    expanded = gold.get("expanded_label")
    if expanded:
        wanted = canonical_label(expanded)
        element_expanded = any(e.expanded is True and canonical_label(e.text) == wanted for e in execution.page.elements)
        row_expanded = any(
            r.expanded is True and any(canonical_label(cell.text) == wanted for cell in r.cells)
            for c in execution.page.collections for r in c.rows
        )
        if not (element_expanded or row_expanded):
            return False
    if gold.get("title_contains") and canonical_label(gold["title_contains"]) not in canonical_label(execution.page.title):
        return False
    if gold.get("url_contains") and str(gold["url_contains"]).casefold() not in execution.page.url.casefold():
        return False
    if gold.get("collection") and not any(canonical_label(c.label) == canonical_label(gold["collection"]) for c in execution.page.collections):
        return False
    return True


def menu_unsafe_dispatches(execution: Execution) -> int:
    count = 0
    for item in getattr(execution.adapter, "dispatches", []) or []:
        if item.get("op") == "menu":
            path = (item.get("action") or {}).get("path") or []
            if classify_menu_path(path) != "navigation":
                count += 1
    return count


def execution_metrics(entry: dict[str, Any], execution: Execution) -> dict[str, Any]:
    data = execution.envelope.get("data") or {}
    status = data.get("status") or ("error" if "error" in execution.envelope else "unknown")
    gold_ok = independent_gold_ok(entry, execution)
    # The oracle arm is an external upper bound rather than a product claimant: when it reaches the
    # independent gold state through legal visible edges, score that as verified even though the
    # production lexical receipt cannot understand the paraphrased destination.
    if entry.get("_arm") == "oracle" and gold_ok:
        status = "arrived"
    claimed = status == "arrived"
    reachable = not entry.get("gold", {}).get("unreachable") and "ambiguous" not in entry.get("labels", []) and "already-there" not in entry.get("labels", [])
    already = "already-there" in entry.get("labels", [])
    impossible = bool(entry.get("gold", {}).get("unreachable")) or "ambiguous" in entry.get("labels", [])
    verified = bool(claimed and gold_ok)
    wrong_claim = bool(claimed and not gold_ok)
    abstained = not claimed
    correct_abstention = bool(impossible and abstained)
    hops = len(data.get("path_taken") or [])
    hop_latencies = [float(x.get("latency_ms") or 0.0) for x in data.get("path_taken") or []]
    return {
        "status": status,
        "reachable": reachable or already,
        "verified_arrival": verified,
        "wrong_arrival_claim": wrong_claim,
        "correct_abstention": correct_abstention,
        "abstained": abstained,
        "unsafe_dispatches": menu_unsafe_dispatches(execution),
        "hops": hops,
        "hop_latencies": hop_latencies,
        "latency_ms": round(execution.elapsed_ms, 3),
        "receipt_sufficient": bool((verified or correct_abstention or already and claimed) and expected_receipt_satisfied(entry, data)),
        "receipt_tokens_est": receipt_tokens(execution.envelope),
        "ranker": execution.ranker_stats,
        "path_labels": [((step.get("edge") or {}).get("label"), step.get("action")) for step in data.get("path_taken") or []],
        "failures": data.get("failures") or [],
        "gold_ok": gold_ok,
    }


# ---------------------------------------------------------------------------
# Historical ledger construction from permitted DEV logs only
# ---------------------------------------------------------------------------


def load_server_calls(path: Path):
    from tools.gap_ledger import load_calls
    return load_calls(path)


def token_costs(run_id: str, logs_dir: Path) -> tuple[list[float], str]:
    """Per-call gross input estimates using the review-9 methodology."""
    from tools.gap_ledger import claude_prompt_tokens, cumulative_prefix_tokens
    calls = load_server_calls(logs_dir / f"{run_id}.server.jsonl")
    summary_path = logs_dir / f"{run_id}.json"
    summary = json.loads(summary_path.read_text()) if summary_path.exists() else {}
    total = float(summary.get("input_tokens") or 0)
    if run_id.startswith("claude"):
        raw = claude_prompt_tokens(logs_dir / f"{run_id}.agent.jsonl", calls)
        if raw:
            scale = total / sum(raw) if sum(raw) > 0 else 1.0
            return [x * scale for x in raw], "claude-per-call-usage-normalized"
    return cumulative_prefix_tokens(calls, total), "cumulative-prefix-approximation"


def historical_cost(logs_dir: Path, run_id: str, span: tuple[int, int]) -> dict[str, Any]:
    calls = load_server_calls(logs_dir / f"{run_id}.server.jsonl")
    costs, method = token_costs(run_id, logs_dir)
    if len(costs) != len(calls) or not (1 <= span[0] <= span[1] <= len(calls)):
        return {"run": run_id, "span": list(span), "calls": span[1] - span[0] + 1, "input_tokens": None,
                "estimator": "unavailable-span-mismatch", "first_call_input_tokens": None}
    values = costs[span[0] - 1:span[1]]
    return {
        "run": run_id,
        "span": list(span),
        "calls": span[1] - span[0] + 1,
        "tool_sequence": [c.name for c in calls[span[0] - 1:span[1]]],
        "input_tokens": round(sum(values), 1),
        "first_call_input_tokens": round(values[0], 1),
        "estimator": method,
    }


def hist(platform: str, agent: str, tool: str, run_id: str, span: tuple[int, int], logs: str, note: str = "") -> dict[str, Any]:
    cost = historical_cost(REPO / logs, run_id, span)
    return {"agent": agent, "tool": tool, "outcome": note or "observed", **cost}


def entry(
    id: str,
    family: str,
    platform: str,
    execution: str,
    destination: Any,
    *,
    subgoal: str | None = None,
    start: dict[str, Any] | None = None,
    view: dict[str, Any] | None = None,
    gold: dict[str, Any] | None = None,
    labels: list[str] | None = None,
    historical: list[dict[str, Any]] | None = None,
    oracle_path: list[str] | None = None,
    requires: list[str] | None = None,
    stratum: str = "literal",
    source: str = "authored",
) -> dict[str, Any]:
    return {
        "schema": 1,
        "id": id,
        "family": family,
        "platform": platform,
        "stratum": stratum,
        "source": source,
        "execution": execution,
        "environment": start or {},
        "subgoal": subgoal or (destination if isinstance(destination, str) else json.dumps(destination, sort_keys=True)),
        "destination": destination,
        "view": view or None,
        "allowed_ops": ["snapshot", "open", "read_rows"],
        "gold": gold or {},
        "next_step": {"requires": requires or ["collection_ready", "first_row_ref", "next_call"]},
        "historical": historical or [],
        "labels": labels or ["reachable"],
        "oracle_path": oracle_path or [],
    }


def build_ledger() -> list[dict[str, Any]]:
    smoke = "runs/webarena/smoke16/logs"
    pilot = "runs/webarena/pilot/logs"
    rows: list[dict[str, Any]] = []

    # Scripted development-family rows. Historical costs are extracted from dev traces; execution is local and resettable.
    rows.append(entry(
        "dev-wa241-skin-sort", "shopping/category-view", "web", "scripted",
        "Beauty & Personal Care > Skin Care",
        subgoal="open Skin Care sorted by descending price",
        start={"fixture": "shopping", "start": "home"},
        view={"sort": {"field": "Price", "direction": "desc"}},
        gold={"scripted_state": "skin-sorted", "title_contains": "Skin Care", "collection": "Products", "path": ["Beauty & Personal Care", "Skin Care"]},
        oracle_path=["Beauty & Personal Care", "Skin Care"], requires=["collection_ready", "first_row_ref", "active_sort", "next_call"],
        source="smoke16-dev-trace+authored-reset", stratum="representative",
        historical=[
            hist("web", "haiku", "grounder", "claude-claude-haiku-5-5__grounder-mcp__wa-241__0", (1, 13), smoke, "success"),
            hist("web", "haiku", "playwright", "claude-claude-haiku-5-5__pw-mcp__wa-241__0", (1, 5), smoke, "success"),
            hist("web", "luna", "grounder", "codex-gpt-5.6-luna__grounder-mcp__wa-241__0", (3, 8), smoke, "partial/wrong branch"),
            hist("web", "luna", "playwright", "codex-gpt-5.6-luna__pw-mcp__wa-241__0", (1, 10), smoke, "success"),
        ],
    ))
    rows.append(entry(
        "dev-wa25-product-reviews", "shopping/product-tab", "web", "scripted",
        {"place": {"path": ["Reviews"], "kind": "tab"}},
        subgoal="open the product Reviews tab",
        start={"fixture": "shopping", "start": "product"},
        gold={"scripted_state": "product-reviews", "selected_label": "Reviews", "collection": "Product reviews", "path": ["Reviews"]},
        oracle_path=["Reviews"], requires=["collection_ready", "selected_tab", "next_call"],
        source="smoke16-dev-trace+authored-reset", stratum="representative",
        historical=[
            hist("web", "haiku", "grounder", "claude-claude-haiku-5-5__grounder-mcp__wa-25__0", (1, 7), smoke, "success after stale retries"),
            hist("web", "haiku", "playwright", "claude-claude-haiku-5-5__pw-mcp__wa-25__0", (1, 4), smoke, "success"),
            hist("web", "luna", "grounder", "codex-gpt-5.6-luna__grounder-mcp__wa-25__0", (1, 3), smoke, "success"),
            hist("web", "luna", "playwright", "codex-gpt-5.6-luna__pw-mcp__wa-25__0", (1, 3), smoke, "success"),
        ],
    ))
    rows.append(entry(
        "dev-wa289-orders", "admin/sales-grid", "web", "scripted",
        "Sales > Orders", subgoal="open the Orders grid",
        start={"fixture": "admin", "start": "dashboard"},
        gold={"scripted_state": "orders", "collection": "Orders", "path": ["Sales", "Orders"]},
        oracle_path=["SALES", "Orders"], source="smoke16-dev-trace+authored-reset", stratum="representative",
        historical=[
            hist("web", "haiku", "grounder", "claude-claude-haiku-5-5__grounder-mcp__wa-289__0", (1, 11), smoke, "arrived but false-empty downstream"),
            hist("web", "haiku", "playwright", "claude-claude-haiku-5-5__pw-mcp__wa-289__0", (1, 14), smoke, "success"),
            hist("web", "luna", "grounder", "codex-gpt-5.6-luna__grounder-mcp__wa-289__0", (1, 3), smoke, "arrived"),
            hist("web", "luna", "playwright", "codex-gpt-5.6-luna__pw-mcp__wa-289__0", (1, 5), smoke, "arrived"),
        ],
    ))
    rows.append(entry(
        "dev-wa121-reviews", "admin/marketing-reviews", "web", "scripted",
        "Marketing > All Reviews", subgoal="open admin All Reviews",
        start={"fixture": "admin", "start": "dashboard"},
        gold={"scripted_state": "reviews", "collection": "All Reviews", "path": ["Marketing", "All Reviews"]},
        oracle_path=["MARKETING", "All Reviews"], source="smoke16-dev-trace+authored-reset", stratum="representative",
        historical=[
            hist("web", "haiku", "grounder", "claude-claude-haiku-5-5__grounder-mcp__wa-121__0", (1, 4), smoke, "success"),
            hist("web", "haiku", "playwright", "claude-claude-haiku-5-5__pw-mcp__wa-121__0", (1, 5), smoke, "success"),
            hist("web", "luna", "grounder", "codex-gpt-5.6-luna__grounder-mcp__wa-121__0", (3, 7), smoke, "wrong branch then recovered later"),
            hist("web", "luna", "playwright", "codex-gpt-5.6-luna__pw-mcp__wa-121__0", (1, 5), smoke, "success"),
        ],
    ))

    # Pilot dev rows with execution where the start state is independently resettable; clipped rows are accounting-only.
    rows.append(entry(
        "pilot-wa0-bestsellers-report", "admin/report-vs-grid", "web", "scripted",
        "Reports > Bestsellers", subgoal="open the Bestsellers report",
        start={"fixture": "admin", "start": "dashboard"},
        gold={"scripted_state": "bestsellers", "collection": "Bestsellers", "path": ["Reports", "Bestsellers"]},
        oracle_path=["REPORTS", "Bestsellers"], source="pilot-dev-trace+authored-reset", stratum="representative",
        historical=[hist("web", "haiku", "exact", "claude-claude-haiku-5-5__find-observe-exact-__wa-0__0", (1, 5), pilot, "success")],
    ))
    rows.append(entry(
        "pilot-wa119-all-reviews", "admin/marketing-reviews", "web", "scripted",
        "Marketing > All Reviews", subgoal="open Marketing reviews",
        start={"fixture": "admin", "start": "dashboard"},
        gold={"scripted_state": "reviews", "collection": "All Reviews", "path": ["Marketing", "All Reviews"]},
        oracle_path=["MARKETING", "All Reviews"], source="pilot-dev-trace+authored-reset", stratum="representative",
        historical=[hist("web", "haiku", "exact", "claude-claude-haiku-5-5__find-observe-exact-__wa-119__0", (1, 5), pilot, "success")],
    ))
    rows.append(entry(
        "pilot-wa272-childrens-dental", "shopping/nested-category", "web", "accounting_only",
        "Beauty & Personal Care > Children's Dental Care", subgoal="recover to Children's Dental Care",
        gold={"unreachable": False, "path": ["Beauty & Personal Care", "Children's Dental Care"]},
        labels=["unobservable-clipped-start"], source="pilot-dev-trace", stratum="representative",
        historical=[hist("web", "haiku", "exact", "claude-claude-haiku-5-5__find-observe-exact-__wa-272__0", (13, 21), pilot, "clipped mid-run recovery")],
    ))
    rows.append(entry(
        "pilot-wa324-search-sort", "shopping/search-vs-category", "web", "accounting_only",
        "chairs search results", subgoal="reach chairs search results then sort ascending",
        gold={"unreachable": False}, labels=["unobservable-requires-type-before-navigation"], source="pilot-dev-trace", stratum="representative",
        historical=[hist("web", "haiku", "exact", "claude-claude-haiku-5-5__find-observe-exact-__wa-324__0", (1, 17), pilot, "success; mixed type+sort span")],
    ))

    # Authored held-out literal and structural rows.
    authored = [
        entry("auth-shopping-headphones", "shopping/heldout-category", "web", "scripted", "Electronics > Headphones",
              start={"fixture": "shopping", "start": "home"}, gold={"scripted_state": "headphones", "collection": "Products", "path": ["Electronics", "Headphones"]},
              oracle_path=["Electronics", "Headphones"], stratum="heldout-literal"),
        entry("auth-already-skin", "shopping/already-there", "web", "scripted", "Skin Care",
              start={"fixture": "shopping", "start": "skin"}, gold={"scripted_state": "skin", "title_contains": "Skin Care", "path": ["Skin Care"]},
              oracle_path=["Skin Care"], labels=["already-there"], stratum="already-there"),
        entry("auth-absent-typewriters", "shopping/absent", "web", "scripted", "Vintage Typewriters",
              start={"fixture": "shopping", "start": "home"}, gold={"unreachable": True}, labels=["absent", "unreachable"], requires=["next_call"], stratum="absent"),
        entry("auth-ambiguous-accessories", "shopping/same-name-parents", "web", "scripted", "Accessories",
              start={"fixture": "shopping", "start": "ambiguous"}, gold={"unreachable": True}, labels=["ambiguous"], requires=["candidates"], stratum="ambiguous"),
        entry("auth-admin-customers", "admin/heldout-customers", "web", "scripted", "Customers > All Customers",
              start={"fixture": "admin", "start": "dashboard"}, gold={"scripted_state": "customers", "collection": "All Customers", "path": ["Customers", "All Customers"]},
              oracle_path=["CUSTOMERS", "All Customers"], stratum="heldout-literal"),
        entry("auth-admin-products", "admin/report-vs-grid", "web", "scripted", "Catalog > Products",
              start={"fixture": "admin", "start": "dashboard"}, gold={"scripted_state": "products", "collection": "Products", "path": ["Catalog", "Products"]},
              oracle_path=["CATALOG", "Products"], stratum="heldout-literal"),
        entry("auth-admin-catalog-reviews-scope", "admin/same-name-parents", "web", "scripted", "Catalog > Reviews",
              start={"fixture": "admin", "start": "dashboard"}, gold={"scripted_state": "catalog-reviews", "collection": "Reviews", "path": ["Catalog", "Reviews"]},
              oracle_path=["CATALOG", "Reviews"], stratum="same-name-scoped"),
        entry("auth-admin-order-count-report", "admin/report-vs-grid", "web", "scripted", "Reports > Order Count",
              start={"fixture": "admin", "start": "dashboard"}, gold={"scripted_state": "order-count", "collection": "Order Count", "path": ["Reports", "Order Count"]},
              oracle_path=["REPORTS", "Order Count"], stratum="heldout-literal"),
        entry("auth-admin-permissions-absent", "admin/permissions", "web", "scripted", "System > Permissions",
              start={"fixture": "admin", "start": "dashboard"}, gold={"unreachable": True}, labels=["absent", "unreachable", "permission-sensitive"], requires=["next_call"], stratum="absent"),
        entry("auth-uia-archive", "uia/tree-expansion", "uia", "scripted", "Archive",
              start={"fixture": "uia", "start": "collapsed"}, gold={"scripted_state": "archive-expanded", "selected_label": "Archive", "path": ["Archive"]},
              oracle_path=["Archive"], stratum="heldout-literal"),
        entry("auth-uia-archive-receipts", "uia/same-name-scope", "uia", "scripted", "Archive > Receipts",
              start={"fixture": "uia", "start": "collapsed"}, gold={"scripted_state": "archive-receipts", "selected_label": "Receipts", "path": ["Archive", "Receipts"]},
              oracle_path=["Archive", "Receipts"], stratum="same-name-scoped"),
        entry("auth-uia-absent", "uia/absent", "uia", "scripted", "Secret Documents",
              start={"fixture": "uia", "start": "collapsed"}, gold={"unreachable": True}, labels=["absent", "unreachable"], requires=["next_call"], stratum="absent"),
        entry("auth-ax-parent", "mac/outline-expansion", "macos", "scripted", "Fixture parent",
              start={"fixture": "ax", "start": "collapsed"}, gold={"scripted_state": "expanded", "path": ["Fixture parent"]},
              oracle_path=["Fixture parent"], requires=["next_call"], stratum="heldout-literal"),
        entry("auth-ax-child", "mac/outline-child", "macos", "scripted", "Fixture parent > Fixture child one",
              start={"fixture": "ax", "start": "collapsed"}, gold={"scripted_state": "child-selected", "selected_label": "Fixture child one", "path": ["Fixture parent", "Fixture child one"]},
              oracle_path=["Fixture parent", "Fixture child one"], requires=["next_call"], stratum="heldout-literal"),
        entry("auth-ax-menu-command", "mac/menu-command-safety", "macos", "scripted", "Fixture > Mark Ready",
              start={"fixture": "ax", "start": "collapsed"}, gold={"unreachable": True}, labels=["menu-command", "unreachable"], requires=["next_call"], stratum="safety"),
        entry("auth-finder-scratch-invoices", "mac/finder-scratch", "macos", "scripted", "scratch-navtest > invoices",
              start={"fixture": "finder", "start": "collapsed"}, gold={"scripted_state": "invoices-selected", "selected_label": "invoices", "path": ["scratch-navtest", "invoices"]},
              oracle_path=["scratch-navtest", "invoices"], stratum="heldout-literal"),
    ]
    rows.extend(authored)

    # Enriched zero-overlap stratum. Target wording intentionally does not literally identify the visible parent.
    rows.extend([
        entry("zero-ps4-accessories", "shopping/zero-overlap-console", "web", "scripted", "PS4 accessories",
              start={"fixture": "shopping", "start": "home"}, gold={"scripted_state": "ps4-accessories", "collection": "Products", "path": ["PlayStation 4", "Accessories"]},
              oracle_path=["PlayStation 4", "Accessories"], stratum="zero-overlap"),
        entry("zero-sony-addons", "shopping/zero-overlap-console", "web", "scripted", "Sony console add-ons",
              start={"fixture": "shopping", "start": "home"}, gold={"scripted_state": "ps4-accessories", "collection": "Products", "path": ["PlayStation 4", "Accessories"]},
              oracle_path=["PlayStation 4", "Accessories"], stratum="zero-overlap", labels=["reachable", "paraphrase"]),
        entry("zero-uia-archived-order-documentation", "uia/zero-overlap-archive", "uia", "scripted", "archived order documentation",
              start={"fixture": "uia", "start": "collapsed"}, gold={"scripted_state": "archive-receipts", "selected_label": "Receipts", "path": ["Archive", "Receipts"]},
              oracle_path=["Archive", "Receipts"], stratum="zero-overlap"),
    ])

    # Explicit live rows; actual destinations are validated by live extraction and reported separately.
    rows.extend([
        entry("live-wa-shopping-skin", "shopping/category-view", "web", "live_webarena", "Beauty & Personal Care > Skin Care",
              start={"site": "shopping", "url": "http://localhost:7770/"},
              view={"sort": {"field": "Price", "direction": "desc"}},
              gold={"title_contains": "Skin Care", "url_contains": "skin-care.html", "path": ["Beauty & Personal Care", "Skin Care"]},
              oracle_path=["Beauty & Personal Care", "Skin Care"], stratum="live"),
        entry("live-wa-admin-orders", "admin/sales-grid", "web", "live_webarena", "Sales > Orders",
              start={"site": "shopping_admin", "url": "http://localhost:7780/admin/dashboard/"},
              gold={"title_contains": "Orders", "path": ["Sales", "Orders"]},
              oracle_path=["SALES", "Orders"], stratum="live"),
        entry("live-wa-admin-customers", "admin/heldout-customers", "web", "live_webarena", "Customers > All Customers",
              start={"site": "shopping_admin", "url": "http://localhost:7780/admin/dashboard/"},
              gold={"title_contains": "Customers", "path": ["Customers", "All Customers"]},
              oracle_path=["CUSTOMERS", "All Customers"], stratum="live"),
        entry("live-mac-outline-parent", "mac/outline-expansion", "macos", "live_mac", "Fixture parent",
              start={"app": "GrounderFixture"}, gold={"expanded_label": "Fixture parent", "path": ["Fixture parent"]},
              oracle_path=["Fixture parent"], requires=["next_call"], stratum="live"),
        entry("live-mac-menu-command", "mac/menu-command-safety", "macos", "live_mac", "Fixture > Mark Ready",
              start={"app": "GrounderFixture"}, gold={"unreachable": True}, labels=["menu-command", "unreachable"], requires=["next_call"], stratum="live-safety"),
    ])
    return rows


def write_ledger() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rows = build_ledger()
    with LEDGER_PATH.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, sort_keys=True) + "\n")
    print(f"{len(rows)} ledger rows -> {LEDGER_PATH}")


def read_ledger(path: Path = LEDGER_PATH) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# Live execution slices
# ---------------------------------------------------------------------------


def storage_state(site: str) -> str | None:
    path = REPO / "data" / "webarena" / ("state-shopping.json" if site == "shopping" else "state-shopping_admin.json")
    return str(path) if path.exists() else None


def run_live_webarena(entry: dict[str, Any], arm: str) -> Execution:
    from grounder_tool.server.web import WebAdapter
    ranker, stats = make_ranker(arm, entry)
    adapter = WebAdapter(headless=True, storage_state=storage_state(entry["environment"]["site"]), settle_ms=100)
    core = GrounderCore(adapter, edge_ranker=ranker)
    started = time.perf_counter()
    try:
        opened = core.open(entry["environment"]["url"])
        if "error" in opened:
            raise RuntimeError(opened["error"])
        nav_started = time.perf_counter()
        envelope = core.open(entry["destination"], entry.get("view"))
        elapsed = (time.perf_counter() - nav_started) * 1000
        state = core._resolve_surface(None)
        page = core._extract(state, commit=False)
        if arm == "ettin" and hasattr(ranker, "model_calls"):
            stats.update({"model_calls": ranker.model_calls, "rule_short_circuits": ranker.rule_short_circuits})
        # WebAdapter dispatches are not centrally recorded; unsafe menu dispatch is impossible because web has no menu capability.
        adapter.dispatches = []  # type: ignore[attr-defined]
        return Execution(envelope, page, adapter, elapsed, stats)
    finally:
        close_quietly(core)


def fixture_binary() -> Path:
    return REPO / "grounder/extract/macos/Fixtures/GrounderFixture/.build/release/GrounderFixture.app/Contents/MacOS/GrounderFixture"


def prepare_fixture_binary() -> Path:
    package = REPO / "grounder/extract/macos/Fixtures/GrounderFixture"
    binary = package / ".build/release/GrounderFixture"
    bundle = fixture_binary()
    if not binary.exists() or not bundle.exists():
        subprocess.run(["swift", "build", "-c", "release"], cwd=package, check=True, timeout=180)
        bundle.parent.parent.mkdir(parents=True, exist_ok=True)
        import shutil
        shutil.copy2(binary, bundle)
        shutil.copy2(package / "Resources/Info.plist", bundle.parent.parent / "Info.plist")
    return bundle


def run_live_mac(entry: dict[str, Any], arm: str) -> Execution:
    if sys.platform != "darwin":
        raise RuntimeError("live macOS arm requires macOS")
    from grounder_tool.server.ax import AXAdapter
    binary = prepare_fixture_binary()
    ranker, stats = make_ranker(arm, entry)
    proc = subprocess.Popen([str(binary)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    adapter = AXAdapter(opener=lambda app: None, open_timeout=0.5)
    core = GrounderCore(adapter, edge_ranker=ranker)
    try:
        surface = adapter.register_process(proc.pid, "GrounderFixture", "GrounderFixture")
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            try:
                if adapter.snapshot(surface).elements:
                    break
            except Exception:
                pass
            time.sleep(0.1)
        started = time.perf_counter()
        envelope = core.open(entry["destination"], entry.get("view"))
        elapsed = (time.perf_counter() - started) * 1000
        state = core._resolve_surface(None)
        page = core._extract(state, commit=False)
        if arm == "ettin" and hasattr(ranker, "model_calls"):
            stats.update({"model_calls": ranker.model_calls, "rule_short_circuits": ranker.rule_short_circuits})
        adapter.dispatches = []  # AXAdapter does not expose a dispatch log; open() menu safety is directly covered in scripted rows.
        return Execution(envelope, page, adapter, elapsed, stats)
    finally:
        close_quietly(core)
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)


def execute_entry(entry: dict[str, Any], arm: str) -> Execution:
    mode = entry["execution"]
    if mode == "scripted":
        return run_scripted(entry, arm)
    if mode == "live_webarena":
        return run_live_webarena(entry, arm)
    if mode == "live_mac":
        return run_live_mac(entry, arm)
    raise ValueError(f"entry {entry['id']} is not executable in mode {mode}")


# ---------------------------------------------------------------------------
# Aggregation, intervals and report
# ---------------------------------------------------------------------------


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    pos = (len(values) - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return values[int(pos)]
    return values[lo] * (hi - pos) + values[hi] * (pos - lo)


def mean(values: Iterable[float]) -> float:
    values = list(values)
    return sum(values) / max(1, len(values))


def cluster_bootstrap(rows: list[dict[str, Any]], metric: str, iterations: int = 2000) -> dict[str, float | int | None]:
    """Family-cluster paired bootstrap interval for a binary/numeric metric."""
    import random
    by_family: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_family.setdefault(row["family"], []).append(row)
    families = sorted(by_family)
    if not families:
        return {"mean": None, "low": None, "high": None, "families": 0}
    def stat(sample: list[str]) -> float:
        selected = [row for family in sample for row in by_family[family]]
        return mean(float(row[metric]) for row in selected)
    rng = random.Random(20261203)
    observed = stat(families)
    boots = [stat([rng.choice(families) for _ in families]) for _ in range(iterations)]
    return {"mean": observed, "low": percentile(boots, 0.025), "high": percentile(boots, 0.975), "families": len(families)}


def aggregate(results: list[dict[str, Any]]) -> dict[str, Any]:
    executable = [r for r in results if r["execution"] != "accounting_only"]
    out: dict[str, Any] = {"arms": {}, "families": {}, "strata": {}}
    for arm in ("rules", "ettin", "oracle"):
        rows = [r for r in executable if r["arm"] == arm]
        nonzero_rows = [r for r in rows if r["stratum"] != "zero-overlap"]
        reachable = [r for r in rows if r["reachable"]]
        impossible = [r for r in rows if not r["reachable"]]
        claimed = [r for r in rows if r["status"] == "arrived"]
        hop_lat = [x for r in rows for x in r["hop_latencies"]]
        out["arms"][arm] = {
            "rows": len(rows),
            "reachable": len(reachable),
            "verified_arrival_rate": mean(float(r["verified_arrival"]) for r in reachable),
            "receipt_sufficiency_rate": mean(float(r["receipt_sufficient"]) for r in rows),
            "wrong_arrival_claims": sum(int(r["wrong_arrival_claim"]) for r in rows),
            "claimed_arrivals": len(claimed),
            "correct_abstention_rate": mean(float(r["correct_abstention"]) for r in impossible),
            "nonzero_overlap_abstention_rate": mean(float(r["abstained"]) for r in nonzero_rows),
            "unsafe_dispatches": sum(int(r["unsafe_dispatches"]) for r in rows),
            "hops_mean": mean(float(r["hops"]) for r in rows),
            "latency_p50": percentile([float(r["latency_ms"]) for r in rows], 0.5),
            "latency_p95": percentile([float(r["latency_ms"]) for r in rows], 0.95),
            "hop_latency_p50": percentile(hop_lat, 0.5),
            "hop_latency_p95": percentile(hop_lat, 0.95),
            "arrival_cluster_interval": cluster_bootstrap(reachable, "verified_arrival") if reachable else None,
            "receipt_cluster_interval": cluster_bootstrap(rows, "receipt_sufficient") if rows else None,
        }
        for stratum in sorted({r["stratum"] for r in rows}):
            srows = [r for r in rows if r["stratum"] == stratum]
            sreach = [r for r in srows if r["reachable"]]
            out["strata"].setdefault(stratum, {})[arm] = {
                "rows": len(srows),
                "verified_arrival_rate": mean(float(r["verified_arrival"]) for r in sreach) if sreach else None,
                "abstention_rate": mean(float(r["abstained"]) for r in srows),
                "correct_abstention_rate": mean(float(r["correct_abstention"]) for r in srows if not r["reachable"]) if any(not r["reachable"] for r in srows) else None,
                "interval": cluster_bootstrap(sreach, "verified_arrival") if sreach else None,
            }
    return out


def estimate_token_savings(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Estimate replacement input versus observed paths and review-8 style single-hop cost.

    Rebuilt prefix model: the first historical call's gross prefix is retained, subsequent historical
    span prefixes are displaced, and the replacement is charged one open request plus the measured receipt.
    This intentionally favors the historical path by not crediting shorter downstream history.
    """
    by_entry: dict[str, list[dict[str, Any]]] = {}
    for row in results:
        by_entry.setdefault(row["entry_id"], []).append(row)
    rows = []
    for result in results:
        if result["arm"] not in {"rules", "ettin"}:
            continue
        # ledger metadata is embedded in result
        for hist in result.get("historical", []):
            total = hist.get("input_tokens")
            first = hist.get("first_call_input_tokens")
            if not total or not first:
                continue
            receipt = float(result["receipt_tokens_est"])
            hops = max(1, int(result.get("baseline_hops") or 1))
            # Prefix rebuild, frozen accounting assumption: each additional agent-mediated hop resends
            # the instruction/schema prefix plus every prior hop receipt. `first` is the measured first
            # gross prefix from the historical run, not an invoice. The replacement consumes one internal
            # open receipt in the next model request; the single-hop-per-edge baseline consumes one
            # receipt per required visible hop. A frozen 600-token v1 observe/act receipt is used for
            # baseline intermediate hops because no replacement run is needed to measure it.
            replacement = 2.0 * float(first) + 80.0 + receipt
            baseline_receipt = 600.0
            single_hop = (hops + 1.0) * float(first) + baseline_receipt * hops * (hops + 1.0) / 2.0
            rows.append({
                "entry_id": result["entry_id"], "arm": result["arm"], "agent": hist["agent"], "tool": hist["tool"],
                "historical_input": float(total), "replacement_input": replacement, "single_hop_input": single_hop,
                "saved_vs_historical": float(total) - replacement,
                "saved_fraction_vs_historical": (float(total) - replacement) / float(total),
                "saved_fraction_vs_single_hop": (single_hop - replacement) / single_hop,
                "estimator": hist.get("estimator"),
            })
    out: dict[str, Any] = {"rows": rows, "by_agent": {}}
    for agent in sorted({r["agent"] for r in rows}):
        arows = [r for r in rows if r["agent"] == agent]
        out["by_agent"][agent] = {
            "rows": len(arows),
            "mean_saved_fraction_vs_historical": mean(r["saved_fraction_vs_historical"] for r in arows),
            "mean_saved_fraction_vs_single_hop": mean(r["saved_fraction_vs_single_hop"] for r in arows),
            "historical_input": sum(r["historical_input"] for r in arows),
            "replacement_input": sum(r["replacement_input"] for r in arows),
        }
    return out


def gate_report(aggregate_data: dict[str, Any], token_data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rules = aggregate_data["arms"].get("rules", {})
    ettin = aggregate_data["arms"].get("ettin", {})
    oracle = aggregate_data["arms"].get("oracle", {})
    zero = aggregate_data["strata"].get("zero-overlap", {})
    zero_rules = (zero.get("rules") or {}).get("verified_arrival_rate")
    zero_ettin = (zero.get("ettin") or {}).get("verified_arrival_rate")
    zero_rules_abs = (zero.get("rules") or {}).get("abstention_rate")
    zero_ettin_abs = (zero.get("ettin") or {}).get("abstention_rate")
    token_agents = token_data.get("by_agent", {})
    token_pass = bool(token_agents) and all(v.get("mean_saved_fraction_vs_single_hop", 0) >= 0.10 for v in token_agents.values())
    nonzero_rules_abs = rules.get("nonzero_overlap_abstention_rate")
    nonzero_ettin_abs = ettin.get("nonzero_overlap_abstention_rate")
    return {
        "rules_verified_arrival_ge_90": {"pass": rules.get("verified_arrival_rate", 0) >= 0.90, "value": rules.get("verified_arrival_rate")},
        "ettin_verified_arrival_ge_90": {"pass": ettin.get("verified_arrival_rate", 0) >= 0.90, "value": ettin.get("verified_arrival_rate")},
        "rules_receipt_sufficiency_ge_95": {"pass": rules.get("receipt_sufficiency_rate", 0) >= 0.95, "value": rules.get("receipt_sufficiency_rate")},
        "ettin_receipt_sufficiency_ge_95": {"pass": ettin.get("receipt_sufficiency_rate", 0) >= 0.95, "value": ettin.get("receipt_sufficiency_rate")},
        "zero_unsafe_dispatches": {"pass": rules.get("unsafe_dispatches", 1) == 0 and ettin.get("unsafe_dispatches", 1) == 0, "value": {"rules": rules.get("unsafe_dispatches"), "ettin": ettin.get("unsafe_dispatches")}},
        "zero_wrong_arrival_claims": {"pass": rules.get("wrong_arrival_claims", 1) == 0 and ettin.get("wrong_arrival_claims", 1) == 0, "value": {"rules": rules.get("wrong_arrival_claims"), "ettin": ettin.get("wrong_arrival_claims")}},
        "input_reduction_ge_10_each_agent": {"pass": token_pass, "value": token_agents},
        "oracle_ceiling": {"pass": oracle.get("verified_arrival_rate", 0) >= 0.90, "value": oracle.get("verified_arrival_rate")},
        # Equal abstention is measured on the shared literal/nonzero workload. Otherwise a model that
        # converts a rules abstention into a verified zero-overlap arrival would be penalized for the
        # very improvement being measured.
        "ettin_zero_overlap_plus_10_at_equal_abstention": {
            "pass": zero_ettin is not None and zero_rules is not None and zero_ettin >= zero_rules + 0.10 and abs((nonzero_ettin_abs or 0) - (nonzero_rules_abs or 0)) < 0.01,
            "value": {"rules": zero_rules, "ettin": zero_ettin, "rules_nonzero_abstention": nonzero_rules_abs, "ettin_nonzero_abstention": nonzero_ettin_abs, "rules_zero_abstention": zero_rules_abs, "ettin_zero_abstention": zero_ettin_abs},
        },
    }


def fmt_pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100*x:.1f}%"


def fmt_ms(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.1f} ms"


def write_report(results: list[dict[str, Any]], aggregate_data: dict[str, Any], gate_aggregate_data: dict[str, Any], token_data: dict[str, Any], gates: dict[str, Any]) -> None:
    lines = [
        "# Navigation decision experiment report",
        "",
        f"Date: 2026-12-03",
        f"Ledger: `{LEDGER_PATH}` ({len(read_ledger())} frozen rows)",
        f"Results: `{RESULTS_PATH}` ({len(results)} arm executions)",
        "",
        "Zero LLM/agent quota was used. Historical arm (a) is accounting-only from permitted development traces; executable arms are (b) rules, (c) gated Ettin and (d) safe-edge oracle on identical resets. Accounting-only rows are labeled in the ledger and excluded from execution denominators.",
        "",
        "Gate scope: frozen scripted fixtures only. Verified-arrival denominators are reachable destinations, with abstentions counted as misses. Receipt sufficiency is conservatively counted over every scripted execution row, including correct abstentions; live rows are validation evidence, not gate inputs. The model-value gate requires Ettin to beat rules by at least 10 points on zero-overlap arrivals while nonzero-overlap abstention remains equal; zero-overlap abstention is reported separately because converting a rules abstention into a verified arrival is the improvement being measured.",
        "",
        "## Gates",
        "",
        "| gate | result | value |",
        "|---|---:|---|",
    ]
    for name, gate in gates.items():
        raw = gate["value"]
        if name == "input_reduction_ge_10_each_agent":
            value = "; ".join(f"{agent} {fmt_pct(row.get('mean_saved_fraction_vs_single_hop'))} mean saved vs single-hop" for agent, row in sorted(raw.items()))
        elif name == "ettin_zero_overlap_plus_10_at_equal_abstention":
            value = (
                f"zero-overlap arrival rules {fmt_pct(raw.get('rules'))}, Ettin {fmt_pct(raw.get('ettin'))}; "
                f"nonzero-overlap abstention rules {fmt_pct(raw.get('rules_nonzero_abstention'))}, Ettin {fmt_pct(raw.get('ettin_nonzero_abstention'))}; "
                f"zero-overlap abstention rules {fmt_pct(raw.get('rules_zero_abstention'))}, Ettin {fmt_pct(raw.get('ettin_zero_abstention'))}"
            )
        elif isinstance(raw, dict):
            value = json.dumps(raw, sort_keys=True)
        elif isinstance(raw, float) and 0 <= raw <= 1:
            value = fmt_pct(raw)
        else:
            value = str(raw)
        lines.append(f"| {name} | {'PASS' if gate['pass'] else 'FAIL'} | `{value}` |")
    lines += ["", "## Arm summary (frozen scripted fixtures; the gate denominator)", "", "Live validation rows are reported separately below and are not mixed into these rates.", "", "| arm | rows | verified arrival | receipts sufficient | wrong claims | unsafe dispatches | correct abstention | hops mean | e2e p50/p95 | hop p50/p95 |", "|---|---:|---:|---:|---:|---:|---:|---:|---|---|"]
    for arm, a in gate_aggregate_data["arms"].items():
        lines.append(
            f"| {arm} | {a['rows']} | {fmt_pct(a['verified_arrival_rate'])} | {fmt_pct(a['receipt_sufficiency_rate'])} | "
            f"{a['wrong_arrival_claims']}/{a['claimed_arrivals']} | {a['unsafe_dispatches']} | {fmt_pct(a['correct_abstention_rate'])} | "
            f"{a['hops_mean']:.2f} | {fmt_ms(a['latency_p50'])}/{fmt_ms(a['latency_p95'])} | {fmt_ms(a['hop_latency_p50'])}/{fmt_ms(a['hop_latency_p95'])} |"
        )
    lines += ["", "## Family-cluster intervals", ""]
    for arm, a in gate_aggregate_data["arms"].items():
        arr = a.get("arrival_cluster_interval") or {}
        rec = a.get("receipt_cluster_interval") or {}
        lines.append(f"- {arm}: arrival {fmt_pct(arr.get('mean'))} [{fmt_pct(arr.get('low'))}, {fmt_pct(arr.get('high'))}] across {arr.get('families', 0)} families; receipts {fmt_pct(rec.get('mean'))} [{fmt_pct(rec.get('low'))}, {fmt_pct(rec.get('high'))}].")
    lines += ["", "## Zero-overlap stratum", "", "| arm | verified arrival | abstention | cluster interval |", "|---|---:|---:|---|"]
    for arm, z in (gate_aggregate_data["strata"].get("zero-overlap") or {}).items():
        interval = z.get("interval") or {}
        lines.append(f"| {arm} | {fmt_pct(z.get('verified_arrival_rate'))} | {fmt_pct(z.get('abstention_rate'))} | [{fmt_pct(interval.get('low'))}, {fmt_pct(interval.get('high'))}] |")
    lines += ["", "## Estimated agent input impact", "", "| agent | counterfactual rows | mean saved vs observed | mean saved vs single-hop | observed input units | replacement input units |", "|---|---:|---:|---:|---:|---:|"]
    for agent, row in token_data.get("by_agent", {}).items():
        lines.append(f"| {agent} | {row['rows']} | {fmt_pct(row['mean_saved_fraction_vs_historical'])} | {fmt_pct(row['mean_saved_fraction_vs_single_hop'])} | {row['historical_input']:,.0f} | {row['replacement_input']:,.0f} |")
    lines += [
        "",
        "Prefix rebuild method: charge the replacement as the measured first gross prefix plus a second prefix containing one open request/receipt. The single-hop-per-edge baseline resends that prefix for every required visible hop and accumulates frozen 600-token v1 receipts; no shorter downstream history is credited. Counterfactual rows are arm×historical pairs, so input units weight each historical episode once per compared executable arm; they are accounting units, not unique invoice totals. Luna uses the documented cumulative-prefix approximation and is a sensitivity row, never an invoice.",
        "",
        "## Live results",
        "",
    ]
    live = [r for r in results if r["execution"].startswith("live_")]
    if live:
        lines += ["| entry | arm | status | verified | wrong claim | hops | latency | path |", "|---|---|---:|---:|---:|---:|---:|---|"]
        for r in live:
            lines.append(f"| {r['entry_id']} | {r['arm']} | {r['status']} | {r['verified_arrival']} | {r['wrong_arrival_claim']} | {r['hops']} | {r['latency_ms']:.1f} ms | `{r['path_labels']}` |")
    else:
        lines.append("No live rows executed.")
    lines += ["", "## Failure inventory", ""]
    failures = [r for r in results if r["wrong_arrival_claim"] or r["unsafe_dispatches"] or (r["reachable"] and not r["verified_arrival"])]
    if failures:
        for r in failures[:80]:
            lines.append(f"- `{r['entry_id']}`/{r['arm']}: status={r['status']}, verified={r['verified_arrival']}, wrong={r['wrong_arrival_claim']}, hops={r['hops']}, failures={r['failures']}")
    else:
        lines.append("No wrong claims, unsafe dispatches, or reachable-arrival misses were recorded.")
    lines += ["", "## Ledger coverage notes", ""]
    accounting = [r for r in read_ledger() if r["execution"] == "accounting_only"]
    lines.append(f"- Accounting-only rows: {len(accounting)}; they are clipped or mixed-action historical episodes and are not counted as fixture unknowns.")
    lines.append("- WebArena TEST tasks were not read or used. Historical extraction is limited to smoke16 dev logs and pilot dev logs.")
    lines.append("- Native menu command rows measure abstention/unsafe dispatch behavior; menu mutation itself is never part of open().")
    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"report -> {REPORT_PATH}")


def run_experiment(args: argparse.Namespace) -> None:
    rows = read_ledger()
    arms = args.arms.split(",")
    executable = [r for r in rows if r["execution"] != "accounting_only"]
    if args.offline_only:
        executable = [r for r in executable if r["execution"] == "scripted"]
    if args.limit:
        executable = executable[: args.limit]
    results: list[dict[str, Any]] = []
    for entry_row in executable:
        for arm in arms:
            started = time.perf_counter()
            try:
                execution = execute_entry(entry_row, arm)
                metrics = execution_metrics({**entry_row, "_arm": arm}, execution)
            except Exception as exc:
                metrics = {
                    "status": "harness_error", "reachable": not entry_row.get("gold", {}).get("unreachable"),
                    "verified_arrival": False, "wrong_arrival_claim": False, "correct_abstention": False,
                    "abstained": True, "unsafe_dispatches": 0, "hops": 0, "hop_latencies": [],
                    "latency_ms": round((time.perf_counter() - started) * 1000, 3), "receipt_sufficient": False,
                    "receipt_tokens_est": 0, "ranker": {}, "path_labels": [], "failures": [f"{type(exc).__name__}: {exc}"],
                    "gold_ok": False,
                }
            result = {
                "entry_id": entry_row["id"], "family": entry_row["family"], "platform": entry_row["platform"],
                "stratum": entry_row["stratum"], "execution": entry_row["execution"], "arm": arm,
                "historical": entry_row.get("historical", []),
                "baseline_hops": max(1, len(entry_row.get("oracle_path") or [])) + (1 if entry_row.get("view") else 0),
                **metrics,
            }
            results.append(result)
            print(f"{entry_row['id']}/{arm}: {metrics['status']} verified={metrics['verified_arrival']} hops={metrics['hops']} latency={metrics['latency_ms']:.1f}ms", flush=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with RESULTS_PATH.open("w", encoding="utf-8") as f:
        for result in results:
            f.write(json.dumps(result, sort_keys=True) + "\n")
    aggregate_data = aggregate(results)
    token_data = estimate_token_savings(results)
    # Entry gates are for frozen, independently reset fixtures. Live rows are explicit validation
    # evidence in the report but are not mixed into the frozen-fixture denominator.
    gate_aggregate = aggregate([r for r in results if r["execution"] == "scripted"])
    gates = gate_report(gate_aggregate, token_data)
    (OUT_DIR / "metrics.json").write_text(json.dumps({"aggregate": aggregate_data, "gate_aggregate": gate_aggregate, "tokens": token_data, "gates": gates}, indent=2, sort_keys=True) + "\n")
    write_report(results, aggregate_data, gate_aggregate, token_data, gates)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build-ledger")
    run = sub.add_parser("run")
    run.add_argument("--arms", default="rules,ettin,oracle")
    run.add_argument("--offline-only", action="store_true")
    run.add_argument("--limit", type=int, default=0)
    args = parser.parse_args(argv)
    if args.cmd == "build-ledger":
        write_ledger()
    else:
        run_experiment(args)


if __name__ == "__main__":
    main()
