"""Round 6 regression tests for static complete-population catalog indexing."""

from __future__ import annotations

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.static_population import pagination_plan, static_catalog_population


def coll(cid: str, rows: list[Row]) -> Collection:
    return Collection(
        cid,
        "cards",
        "Products",
        [{"id": "title", "label": "Title"}, {"id": "price", "label": "Price"}],
        rows,
        {"seen": len(rows), "total": 4, "complete": False},
        {"next_ref": 1},
    )


def row(key: str, title: str) -> Row:
    return Row(key, "source_id", [Cell("title", title), Cell("price", "$10.00", 10, "$", {"currency": "USD"})])


def test_numeric_pagination_parameter_expands_to_complete_population_urls():
    urls, parameter = pagination_plan("https://shop.test/cat", "https://shop.test/cat?p=2", 5, 2)
    assert parameter == "p"
    assert urls == ["https://shop.test/cat?p=2", "https://shop.test/cat?p=3"]


def test_canonical_first_page_path_change_still_expands_numeric_pagination():
    urls, parameter = pagination_plan("https://shop.test/result/?q=anker", "https://shop.test/result/index/?p=2&q=anker", 5, 2)
    assert parameter == "p"
    assert urls == ["https://shop.test/result/index/?q=anker&p=2", "https://shop.test/result/index/?q=anker&p=3"]


def test_changed_non_numeric_query_is_not_accepted_as_pagination():
    urls, parameter = pagination_plan("https://shop.test/result/?q=anker", "https://shop.test/result/index/?p=2&q=sony", 5, 2)
    assert (urls, parameter) == ([], "")


def test_ajax_endpoint_path_is_not_accepted_as_canonical_pagination():
    urls, parameter = pagination_plan("https://shop.test/product.html", "https://shop.test/review/product/listAjax/id/1/?p=2", 5, 2)
    assert (urls, parameter) == ([], "")


class FakeAdapter:
    name = "web"

    def fetch_static_collections(self, surface, urls, **kwargs):
        out = []
        for url in urls:
            page_no = int(url.rsplit("=", 1)[1])
            rows = [row(f"p{page_no}-{index}", f"Product {page_no}-{index}") for index in range(2)]
            item = coll("cards-1", rows).to_dict()
            item.pop("pager", None)
            out.append({"url": url, "finalUrl": url, "ok": True, "collections": [item]})
        return out


def test_static_index_reads_all_pages_without_clicking_the_pager():
    initial_rows = [row("p1-0", "Product 1-0"), row("p1-1", "Product 1-1")]
    collection = coll("cards-1", initial_rows)
    page = Page(
        "p", "https://shop.test/cat", "shop", "Products", [800, 600], [800, 600],
        [Element(1, "link", "Next", "pager", href="/cat?p=2", node_id="n1")],
        collections=[collection],
    )
    result = static_catalog_population(
        adapter=FakeAdapter(), surface="s", initial_page=page, initial_collection=collection, row_limit=100,
    )
    assert result is not None
    _page, merged, coverage = result
    assert len(merged.rows) == 4
    assert coverage["complete"] is True
    assert coverage["pages"] == 2
    assert coverage["static_index"]["page_parameter"] == "p"
    assert [row.key for row in merged.rows] == ["p1-0", "p1-1", "p2-0", "p2-1"]
