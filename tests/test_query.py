from __future__ import annotations

import json
import random
from copy import deepcopy
from pathlib import Path

import pytest

from grounder.records import Cell, Collection, Page, Row
from grounder_tool.query import QueryError, format_result, run_query, run_query_steps
from grounder_tool.views import est_tokens


def cell(column: str, text: str = "", value: int | float | None = None, unit: str = "", state=None) -> Cell:
    return Cell(column=column, text=text, value=value, unit=unit, state=state or {})


def row(key: str, cells: list[Cell], quality: str = "source_id", **kwargs) -> Row:
    return Row(key=key, key_quality=quality, cells=cells, **kwargs)


def collection(
    columns: list[tuple[str, str]],
    rows: list[Row],
    *,
    cid: str = "table-1",
    kind: str = "table",
    coverage: dict | None = None,
    pager: dict | None = None,
) -> Collection:
    return Collection(
        id=cid,
        kind=kind,
        label=cid,
        columns=[{"id": c, "label": label} for c, label in columns],
        rows=rows,
        coverage=coverage or {"seen": len(rows), "total": len(rows), "complete": True},
        pager=pager,
    )


def page_for(coll: Collection, *, url: str = "https://example.test/") -> Page:
    return Page("p", url, "test", "Test", [800, 600], [800, 600], [], collections=[coll])


def shuffled_rows(coll: Collection, seed: int = 7) -> Collection:
    clone = deepcopy(coll)
    random.Random(seed).shuffle(clone.rows)
    return clone


def bestseller_collection(*, jan_cases_qty: int = 30, feb_audio_qty: int = 99) -> Collection:
    rows = [
        row("jan-audio", [cell("period", "Jan 2023"), cell("product_type", "Audio"), cell("quantity", "42", 42)]),
        row("jan-wearables", [cell("period", "Jan 2023"), cell("product_type", "Wearables"), cell("quantity", "30", 30)]),
        row("jan-cases", [cell("period", "Jan 2023"), cell("product_type", "Cases"), cell("quantity", str(jan_cases_qty), jan_cases_qty)]),
        row("feb-audio", [cell("period", "Feb 2023"), cell("product_type", "Audio"), cell("quantity", str(feb_audio_qty), feb_audio_qty)]),
    ]
    return collection(
        [("period", "Period"), ("product_type", "Product Type"), ("quantity", "Quantity")],
        rows,
        cid="bestsellers",
    )


def top_bestseller(coll: Collection):
    return run_query(
        page_for(coll),
        "bestsellers",
        columns=["product_type", "quantity"],
        where=[("period", "eq", "Jan 2023")],
        sort=[("quantity", "desc")],
        limit=1,
    )


def test_bestseller_period_filter_sorts_numbers_and_reports_ties():
    result = top_bestseller(bestseller_collection())
    assert result.rows == [["Audio", 42]]
    assert result.row_keys == ["jan-audio"]
    assert result.ties["policy"] == "stable page order"
    tie_keys = [set(group["row_keys"]) for group in result.ties["groups"]]
    assert {"jan-wearables", "jan-cases"} in tie_keys


def test_bestseller_perturbations():
    assert top_bestseller(bestseller_collection(jan_cases_qty=43)).rows == [["Cases", 43]]
    assert top_bestseller(bestseller_collection(feb_audio_qty=500)).rows == [["Audio", 42]]
    shuffled = top_bestseller(page_for(shuffled_rows(bestseller_collection())).collections[0])
    assert shuffled.rows == [["Audio", 42]]
    assert {tuple(sorted(g["row_keys"])) for g in shuffled.ties["groups"]} == {
        tuple(sorted(g["row_keys"])) for g in top_bestseller(bestseller_collection()).ties["groups"]
    }


def review_collection(*, flimsy_rating: str = "2/5") -> Collection:
    rows = [
        row("rev-warm", [
            cell("title", "Warm but bulky"),
            cell("rating", "60%", 3, state={"percent": 60, "of": 5}),
            cell("content", "unrelated text"),
        ]),
        row("rev-flimsy", [
            cell("title", "Flimsy cord"),
            cell("rating", flimsy_rating),
            cell("content", "unrelated text"),
        ]),
        row("rev-great", [
            cell("title", "Surprisingly great"),
            cell("rating", "80%", 4, state={"percent": 80, "of": 5}),
            cell("content", "unrelated text"),
        ]),
    ]
    return collection(
        [("title", "Title"), ("rating", "Rating"), ("content", "Content")],
        rows,
        cid="reviews",
        kind="cards",
    )


def low_reviews(coll: Collection):
    return run_query(
        page_for(coll),
        "reviews",
        columns=["title", "rating"],
        where=[("rating", "le", 3)],
        sort=[("title", "asc")],
    )


def test_reviews_compare_percent_and_n_over_five_on_the_declared_scale():
    result = low_reviews(review_collection())
    assert [r[0] for r in result.rows] == ["Flimsy cord", "Warm but bulky"]
    assert [r[1] for r in result.rows] == [
        {"value": 2, "scale": 5, "percent": 40},
        {"value": 3, "scale": 5, "percent": 60},
    ]
    assert result.row_keys == ["rev-flimsy", "rev-warm"]


def test_reviews_perturbations():
    assert [r[0] for r in low_reviews(review_collection(flimsy_rating="4/5")).rows] == ["Warm but bulky"]
    changed_content = deepcopy(review_collection())
    changed_content.rows[0].cells[2].text = "completely different unrelated words"
    assert low_reviews(changed_content).rows == low_reviews(review_collection()).rows
    assert low_reviews(shuffled_rows(review_collection())).rows == low_reviews(review_collection()).rows


def test_percent_rating_uses_column_scale_inferred_from_sibling_rows():
    rows = [
        row("r-percent", [cell("title", "Percent only"), cell("rating", "60%")]),
        row("r-scale", [cell("title", "Scale"), cell("rating", "4/5")]),
    ]
    coll = collection([("title", "Title"), ("rating", "Rating")], rows, cid="reviews")
    result = run_query(page_for(coll), "reviews", columns=["title"], where=[("rating", "le", 3)])
    assert result.rows == [["Percent only"]]


def test_percent_rating_without_any_column_scale_is_refused():
    rows = [row("r-percent", [cell("title", "Percent only"), cell("rating", "60%", state={"percent": 60})])]
    coll = collection([("title", "Title"), ("rating", "Rating")], rows, cid="reviews")
    with pytest.raises(QueryError, match="scale"):
        run_query(page_for(coll), "reviews", where=[("rating", "le", 3)])


def order_collection(*, alice_third_status: str = "Processing", coverage_dict: dict | None = None) -> Collection:
    rows = [
        row("o1", [cell("order_id", "0001"), cell("customer", "Alice"), cell("status", "Processing"), cell("total", "$10.00", 10, "$")]),
        row("o2", [cell("order_id", "0002"), cell("customer", "Alice"), cell("status", "Processing"), cell("total", "$20.00", 20, "$")]),
        row("o3", [cell("order_id", "0003"), cell("customer", "Alice"), cell("status", alice_third_status), cell("total", "$30.00", 30, "$")]),
        row("o3-dupe", [cell("order_id", "0003"), cell("customer", "Alice"), cell("status", alice_third_status), cell("total", "$30.00", 30, "$")]),
        row("o4", [cell("order_id", "0004"), cell("customer", "Bob"), cell("status", "Processing"), cell("total", "$40.00", 40, "$")]),
        row("o5", [cell("order_id", "0005"), cell("customer", "Bob"), cell("status", "Complete"), cell("total", "$50.00", 50, "$")]),
        row("o6", [cell("order_id", "0006"), cell("customer", "Bob"), cell("status", "Canceled"), cell("total", "$60.00", 60, "$")]),
    ]
    return collection(
        [("order_id", "Order ID"), ("customer", "Customer"), ("status", "Status"), ("total", "Total")],
        rows,
        cid="orders",
        kind="grid",
        coverage=coverage_dict,
    )


def top_customer(coll: Collection):
    return run_query(
        page_for(coll),
        "orders",
        where=[("status", "ne", "Canceled")],
        group_by=["customer"],
        measures=[("count_distinct", "order_id")],
        sort=[("count_distinct(order_id)", "desc")],
        limit=1,
    )


def test_mixed_rating_scales_are_refused_as_ambiguous():
    rows = [
        row("r5", [cell("rating", "4/5")]),
        row("r10", [cell("rating", "8/10")]),
    ]
    coll = collection([("rating", "Rating")], rows, cid="reviews")
    with pytest.raises(QueryError) as err:
        run_query(page_for(coll), "reviews", where=[("rating", "ge", 4)])
    assert err.value.code == "unknown_scale"


def test_order_history_groups_filters_counts_distinct_and_takes_the_maximum():
    result = top_customer(order_collection())
    assert result.headers == ["customer", "count_distinct(order_id)"]
    assert result.rows == [["Alice", 3]]
    assert result.row_keys == [["o1", "o2", "o3", "o3-dupe"]]
    assert result.partial is False


def test_order_history_perturbations():
    tied = top_customer(order_collection(alice_third_status="Canceled"))
    assert tied.rows == [["Alice", 2]]
    assert tied.ties["groups"] and tied.ties["boundary"] is True
    changed_total = deepcopy(order_collection())
    changed_total.rows[0].cells[3].text = "$999.00"
    changed_total.rows[0].cells[3].value = 999
    assert top_customer(changed_total).rows == top_customer(order_collection()).rows
    assert top_customer(shuffled_rows(order_collection())).rows == top_customer(order_collection()).rows


def test_order_history_partial_coverage_returns_subtotal_and_continuation():
    partial = {"seen": 7, "total": 12, "complete": False}
    result = top_customer(order_collection(coverage_dict=partial))
    assert result.rows == [["Alice", 3]]
    assert result.partial is True
    assert result.coverage["complete"] is False
    assert result.continuation_hint and "subtotal" in result.continuation_hint
    assert "complete" not in result.continuation_hint


def test_duplicate_display_rows_keep_distinct_keys_and_count_rows():
    rows = [
        row("pos-1", [cell("title", "Same order"), cell("price", "$10.00", 10, "$")], quality="position"),
        row("pos-2", [cell("title", "Same order"), cell("price", "$10.00", 10, "$")], quality="position"),
    ]
    coll = collection([("title", "Title"), ("price", "Price")], rows, cid="cards")
    result = run_query(page_for(coll), "cards", columns=["title", "price"])
    assert result.rows == [["Same order", {"value": 10, "currency_symbol": "$"}], ["Same order", {"value": 10, "currency_symbol": "$"}]]
    assert result.row_keys == ["pos-1", "pos-2"]
    counted = run_query(page_for(coll), "cards", measures=["count_rows", ("count_distinct", "title")])
    assert counted.rows == [[2, 1]]


def test_collapsed_outline_descendants_make_aggregate_coverage_incomplete():
    rows = [
        row("root-open", [cell("name", "open"), cell("amount", "2", 2, "smoot")], depth=0),
        row("root-closed", [cell("name", "closed"), cell("amount", "3", 3, "smoot")], depth=0, expanded=False, unvisited=2),
    ]
    coll = collection(
        [("name", "Name"), ("amount", "Amount")], rows, cid="outline", kind="list",
        coverage={"seen": 2, "total": 4, "complete": True, "collapsed_rows": 1},
    )
    result = run_query(page_for(coll), "outline", measures=[("sum", "amount")])
    assert result.rows == [[5]]
    assert result.coverage["complete"] is False
    assert result.partial is True
    assert "collapsed" in result.continuation_hint


def test_sum_rejects_mixed_currencies_and_mixed_or_unknown_units():
    mixed_currency = collection(
        [("price", "Price")],
        [row("r1", [cell("price", "$10.00", 10, "$")]), row("r2", [cell("price", "€2.00", 2, "€")])],
        cid="prices",
    )
    with pytest.raises(QueryError) as err:
        run_query(page_for(mixed_currency), "prices", measures=[("sum", "price")])
    assert err.value.code == "mixed_units"

    same_unknown = collection(
        [("amount", "Amount")],
        [row("r1", [cell("amount", "2", 2, "smoot")]), row("r2", [cell("amount", "3", 3, "smoot")])],
        cid="amounts",
    )
    result = run_query(page_for(same_unknown), "amounts", measures=[("sum", "amount")])
    assert result.rows == [[5]]
    assert result.measure_meta[0]["unit"] == "smoot"

    mixed_units = deepcopy(same_unknown)
    mixed_units.rows[1].cells[0].unit = "m"
    with pytest.raises(QueryError, match="mixed units"):
        run_query(page_for(mixed_units), "amounts", measures=[("sum", "amount")])

    unitless = deepcopy(same_unknown)
    unitless.rows[1].cells[0].unit = ""
    with pytest.raises(QueryError) as no_unit:
        run_query(page_for(unitless), "amounts", measures=[("sum", "amount")])
    assert no_unit.value.code == "mixed_units"


def test_nulls_are_counted_explicitly():
    rows = [
        row("r1", [cell("amount", "10", 10)]),
        row("r2", [cell("amount", "")]),
        row("r3", [cell("amount", "20", 20)]),
    ]
    coll = collection([("amount", "Amount")], rows, cid="amounts")
    result = run_query(
        page_for(coll), "amounts",
        measures=["count_rows", ("count_nonnull", "amount"), ("sum", "amount")],
    )
    assert result.rows == [[3, 2, 30]]
    assert result.null_counts["amount"] == 1
    assert result.measure_meta[1]["nulls"] == 1


def test_min_max_avg_measures_use_typed_numbers():
    rows = [
        row("r1", [cell("amount", "10", 10)]),
        row("r2", [cell("amount", "20", 20)]),
        row("r3", [cell("amount", "")]),
    ]
    coll = collection([("amount", "Amount")], rows, cid="amounts")
    result = run_query(
        page_for(coll), "amounts",
        measures=[("min", "amount"), ("max", "amount"), ("avg", "amount")],
    )
    assert result.rows == [[10, 20, 15]]


def test_identifier_strings_keep_leading_zeroes():
    rows = [
        row("r1", [cell("order_id", "0007"), cell("customer", "A")]),
        row("r2", [cell("order_id", "7"), cell("customer", "B")]),
        row("r3", [cell("order_id", "007"), cell("customer", "C")]),
    ]
    coll = collection([("order_id", "Order ID"), ("customer", "Customer")], rows, cid="orders")
    exact = run_query(page_for(coll), "orders", columns=["order_id"], where=[("order_id", "eq", "0007")])
    assert exact.rows == [["0007"]]
    assert run_query(page_for(coll), "orders", columns=["customer"], where=[("order_id", "eq", "7")]).rows == [["B"]]
    counted = run_query(page_for(coll), "orders", measures=[("count_distinct", "order_id")])
    assert counted.rows == [[3]]


def test_locale_safe_decimals_and_casefolded_string_operators():
    rows = [
        row("r1", [cell("total", "$1,234.50", unit="$"), cell("status", "Canceled")]),
        row("r2", [cell("total", "$2.00", 2, "$"), cell("status", "Processing")]),
    ]
    coll = collection([("total", "Total"), ("status", "Status")], rows, cid="orders")
    result = run_query(page_for(coll), "orders", measures=[("sum", "total")])
    assert result.rows == [[1236.5]]
    assert run_query(page_for(coll), "orders", where=[("status", "eq", "canceled")]).row_keys == ["r1"]
    assert run_query(page_for(coll), "orders", where=[("status", "contains", "CANCEL")]).row_keys == ["r1"]
    assert run_query(page_for(coll), "orders", where=[("status", "in", ["processing", "pending"])]).row_keys == ["r2"]


def test_common_date_formats_compare_as_dates():
    rows = [
        row("d1", [cell("created", "4/20/23")]),
        row("d2", [cell("created", "Apr 19, 2023, 12:15:20 PM")]),
        row("d3", [cell("created", "Oct 26, 2022 9:11:16 PM")]),
    ]
    coll = collection([("created", "Created")], rows, cid="dates")
    result = run_query(page_for(coll), "dates", columns=["created"], sort=[("created", "asc")])
    assert result.row_keys == ["d3", "d2", "d1"]

    times = collection(
        [("at", "At")],
        [row("t1", [cell("at", "12:15:20 PM")]), row("t2", [cell("at", "9:11:16 AM")])],
        cid="times",
    )
    assert run_query(page_for(times), "times", sort=[("at", "asc")]).row_keys == ["t2", "t1"]


def test_equal_sort_keys_keep_stable_page_order():
    rows = [
        row("first", [cell("name", "b"), cell("quantity", "2", 2)]),
        row("second", [cell("name", "a"), cell("quantity", "2", 2)]),
    ]
    coll = collection([("name", "Name"), ("quantity", "Quantity")], rows, cid="items")
    result = run_query(page_for(coll), "items", sort=[("quantity", "desc")])
    assert result.row_keys == ["first", "second"]
    assert result.ties["groups"][0]["row_keys"] == ["first", "second"]


def test_distinct_on_keeps_the_first_row_after_sorting():
    rows = [
        row("expensive", [cell("product", "A"), cell("price", "20", 20)]),
        row("cheap", [cell("product", "A"), cell("price", "10", 10)]),
        row("other", [cell("product", "B"), cell("price", "15", 15)]),
    ]
    coll = collection([("product", "Product"), ("price", "Price")], rows, cid="products")
    result = run_query(
        page_for(coll), "products", columns=["product", "price"],
        sort=[("price", "asc")], distinct_on="product",
    )
    assert result.rows == [["A", 10], ["B", 15]]
    assert result.row_keys == ["cheap", "other"]


def test_unknown_ambiguous_type_mismatch_and_position_key_warnings():
    coll = collection(
        [("total", "Total"), ("c1", "Same"), ("c2", "Same")],
        [row("r1", [cell("total", "10", 10), cell("c1", "x"), cell("c2", "y")], quality="position")],
        cid="grid",
    )
    page = page_for(coll)
    with pytest.raises(QueryError) as unknown:
        run_query(page, "grid", columns=["missing"])
    assert unknown.value.code == "unknown_column"
    assert "total" in str(unknown.value) and "c1" in str(unknown.value)

    with pytest.raises(QueryError) as ambiguous:
        run_query(page, "grid", columns=["Same"])
    assert ambiguous.value.code == "ambiguous_column"

    with pytest.raises(QueryError) as mismatch:
        run_query(page, "grid", where=[("total", "gt", "not a number")])
    assert mismatch.value.code == "type_mismatch"

    result = run_query(page, "grid", columns=["total"], sort=[("total", "asc")])
    assert any("positional" in warning for warning in result.warnings)


def test_mac_style_ax_table_uses_the_same_query_engine():
    rows = [
        row("file-1", [cell("name", "alpha.txt"), cell("size", "2", 2, "MB")]),
        row("file-2", [cell("name", "beta.txt"), cell("size", "4", 4, "MB")]),
    ]
    coll = collection([("name", "Name"), ("size", "Size")], rows, cid="files")
    page = page_for(coll, url="ax://Finder")
    result = run_query(
        page, "files", columns=["name", "size"], where=[("size", "gt", 3)], sort=[("name", "asc")]
    )
    assert result.rows == [["beta.txt", {"value": 4, "unit": "MB"}]]
    assert result.coverage["complete"] is True


def test_format_result_compacts_rows_within_the_same_token_estimator():
    result = low_reviews(review_collection())
    text = format_result(result, 80)
    assert est_tokens(text) <= 80
    assert "title" in text and "rating" in text
    assert "Flimsy cord" in text
    tiny = format_result(result, 12)
    assert est_tokens(tiny) <= 12


def load_capture(task: int, shot: int) -> Page:
    path = Path("runs/evidence/pages-all") / str(task) / f"{shot}.json"
    if not path.exists():
        pytest.skip("requires ignored runs/evidence/pages-all captures")
    return Page.from_dict(json.loads(path.read_text()))


def test_real_admin_orders_grid_smoke():
    page = load_capture(292, 2)
    result = run_query(
        page,
        "table-2",
        where=[("status", "ne", "Canceled")],
        group_by=["bill-to-name"],
        measures=[("count_distinct", "id")],
        sort=[("count_distinct(id)", "desc")],
        limit=3,
    )
    assert len(result.rows) == 3
    assert all(isinstance(r[1], int) for r in result.rows)
    assert result.partial is True
    assert result.coverage["seen"] == 200 and result.coverage["total"] == 308


def test_real_review_rating_smoke():
    page = load_capture(214, 6)
    result = run_query(page, "list-1", columns=["field", "rating"], where=[("rating", "le", 3)])
    assert result.rows == [["Detailed Rating", {"value": 2, "scale": 5, "percent": 40}]]
    assert result.partial is False


def test_real_dashboard_bestseller_smoke():
    page = load_capture(5, 0)
    result = run_query(page, "table-1", columns=["product", "quantity"], sort=[("quantity", "desc")], limit=2)
    assert len(result.rows) == 2
    quantities = [r[1] for r in result.rows]
    assert quantities == sorted(quantities, reverse=True)
    assert result.coverage["complete"] is True


def test_lookup_join_handles_missing_keys_and_first_match_without_fanout():
    customers = collection(
        [("name", "Name"), ("email", "Email")],
        [
            row("c1", [cell("name", "Ada"), cell("email", "first@example.test")]),
            row("c2", [cell("name", "Ada"), cell("email", "second@example.test")]),
            row("c3", [cell("name", "Grace"), cell("email", "grace@example.test")]),
        ],
        cid="customers",
    )
    orders = collection(
        [("customer", "Customer"), ("total", "Total")],
        [
            row("o1", [cell("customer", "Ada"), cell("total", "10", 10)]),
            row("o2", [cell("customer", "Missing"), cell("total", "4", 4)]),
            row("o3", [cell("customer", ""), cell("total", "2", 2)]),
        ],
        cid="orders",
    )
    page = Page("p", "https://example.test", "test", "Test", [800, 600], [800, 600], [], collections=[orders, customers])
    result = run_query(
        page,
        "orders",
        columns=["customer", "customers.email"],
        joins=[{
            "collection": "customers", "left": "customer", "right": "name",
            "columns": ["email"], "prefix": "customers.", "cardinality": "first",
        }],
    )
    assert result.rows == [["Ada", "first@example.test"], ["Missing", None], [None, None]]
    assert result.coverage["matched"] == 3

    inner = run_query(
        page,
        "orders",
        columns=["customer"],
        joins=[{
            "collection": "customers", "left": "customer", "right": "name", "how": "inner",
            "columns": ["email"], "prefix": "customers.", "cardinality": "many",
        }],
    )
    assert inner.rows == [["Ada"], ["Ada"]]


def test_derived_date_trunc_and_date_in_period_group_months_with_missing_dates():
    coll = collection(
        [("created", "Created"), ("amount", "Amount")],
        [
            row("a", [cell("created", "Feb 2, 2022"), cell("amount", "2", 2)]),
            row("b", [cell("created", "Feb 8, 2022"), cell("amount", "3", 3)]),
            row("c", [cell("created", "Mar 1, 2022"), cell("amount", "4", 4)]),
            row("missing", [cell("created", ""), cell("amount", "99", 99)]),
            row("outside", [cell("created", "Apr 1, 2022"), cell("amount", "99", 99)]),
        ],
        cid="events",
    )
    result = run_query(
        page_for(coll),
        "events",
        derive=[{"as": "month", "op": "date_trunc", "column": "created", "unit": "month"}],
        where=[("created", "date_in_period", ["2022-02-01", "2022-04-01"])],
        group_by=["month"],
        measures=[{"op": "sum", "column": "amount", "as": "total"}],
        sort=[("month", "asc")],
    )
    assert result.rows == [["2022-02-01", 5], ["2022-03-01", 4]]
    assert result.null_counts["created"] == 0


def test_text_contains_all_mentions_and_not_contains_are_token_oriented():
    coll = collection(
        [("text", "Text")],
        [
            row("exact", [cell("text", "Circe Hooded Ice Fleece")]),
            row("stemmed", [cell("text", "This coating resists fingerprints")]),
            row("negative", [cell("text", "plain cotton shirt")]),
            row("missing", [cell("text", "")]),
        ],
        cid="texts",
    )
    page = page_for(coll)
    assert run_query(page, "texts", where=[("text", "contains_all", "circe fleece")]).row_keys == ["exact"]
    assert run_query(page, "texts", where=[("text", "mentions", "fingerprint resistant")]).row_keys == ["stemmed"]
    assert run_query(page, "texts", where=[("text", "not_contains", "cotton")]).row_keys == ["exact", "stemmed"]


def test_explicit_tie_policies_stable_lexical_include_and_error():
    coll = collection(
        [("name", "Name"), ("score", "Score")],
        [
            row("z", [cell("name", "Zulu"), cell("score", "10", 10)]),
            row("a", [cell("name", "Alpha"), cell("score", "10", 10)]),
            row("b", [cell("name", "Beta"), cell("score", "9", 9)]),
        ],
        cid="scores",
    )
    page = page_for(coll)
    stable = run_query(page, "scores", columns=["name"], sort=[("score", "desc")], limit=1, tie_policy="stable")
    lexical = run_query(page, "scores", columns=["name"], sort=[("score", "desc")], limit=1, tie_policy="lexical")
    included = run_query(page, "scores", columns=["name"], sort=[("score", "desc")], limit=1, tie_policy="include")
    assert stable.rows == [["Zulu"]]
    assert lexical.rows == [["Alpha"]]
    assert included.rows == [["Zulu"], ["Alpha"]]
    assert included.ties["boundary"] is True
    with pytest.raises(QueryError, match="ambiguous_tie"):
        run_query(page, "scores", columns=["name"], sort=[("score", "desc")], limit=1, tie_policy="error")


def test_top_k_per_group_uses_sorted_order_and_missing_partition():
    coll = collection(
        [("person", "Person"), ("score", "Score")],
        [
            row("a1", [cell("person", "Ada"), cell("score", "3", 3)]),
            row("a2", [cell("person", "Ada"), cell("score", "2", 2)]),
            row("a3", [cell("person", "Ada"), cell("score", "1", 1)]),
            row("g1", [cell("person", "Grace"), cell("score", "5", 5)]),
            row("none", [cell("person", ""), cell("score", "4", 4)]),
        ],
        cid="scores",
    )
    result = run_query(
        page_for(coll),
        "scores",
        columns=["person", "score"],
        sort=[("score", "desc")],
        top_k_per_group={"column": "person", "k": 1},
    )
    assert result.rows == [["Grace", 5], [None, 4], ["Ada", 3]]


def test_collect_measures_skip_missing_values_and_collect_distinct_dedupes_typed_values():
    coll = collection(
        [("name", "Name"), ("price", "Price")],
        [
            row("a", [cell("name", "Alpha"), cell("price", "$2.00", 2)]),
            row("b", [cell("name", "Alpha"), cell("price", "$2.0", 2)]),
            row("c", [cell("name", ""), cell("price", "")]),
        ],
        cid="items",
    )
    result = run_query(
        page_for(coll),
        "items",
        measures=[
            {"op": "collect", "column": "name", "as": "names"},
            {"op": "collect_distinct", "column": "price", "as": "prices"},
        ],
    )
    assert result.rows == [[["Alpha", "Alpha"], [{"value": 2, "currency_symbol": "$"}]]]
    assert result.measure_meta[0]["nulls"] == 1


def test_query_steps_join_back_to_an_intermediate_argmax_group():
    orders = collection(
        [("customer", "Customer"), ("status", "Status")],
        [
            row("o1", [cell("customer", "Ada"), cell("status", "Canceled")]),
            row("o2", [cell("customer", "Ada"), cell("status", "Canceled")]),
            row("o3", [cell("customer", "Grace"), cell("status", "Canceled")]),
        ],
        cid="orders",
    )
    details = collection(
        [("customer", "Customer"), ("email", "Email")],
        [row("d1", [cell("customer", "Ada"), cell("email", "ada@example.test")])],
        cid="details",
    )
    page = Page("p", "https://example.test", "test", "Test", [800, 600], [800, 600], [], collections=[orders, details])
    results = run_query_steps(page, [
        {
            "name": "top_customers",
            "collection": "orders",
            "query": {
                "where": [("status", "eq", "Canceled")],
                "group_by": ["customer"],
                "measures": [{"op": "count_rows", "as": "cancellations"}],
                "sort": [("cancellations", "desc")],
                "limit": 1,
                "tie_policy": "stable",
            },
        },
        {
            "name": "contact",
            "collection": "details",
            "query": {
                "columns": ["top_customers.customer", "email"],
                "joins": [{
                    "collection": "top_customers", "left": "customer", "right": "customer",
                    "columns": ["customer"], "prefix": "top_customers.", "how": "inner", "cardinality": "first",
                }],
            },
        },
    ])
    assert results["contact"].rows == [["Ada", "ada@example.test"]]


def test_mentions_plural_normalization_handles_cases_without_destroying_final_e():
    coll = collection(
        [("text", "Text")],
        [row("case", [cell("text", "EYZUTAK phone case")]), row("class", [cell("text", "class example")])],
        cid="texts",
    )
    page = page_for(coll)
    assert run_query(page, "texts", where=[("text", "mentions", "phone cases eyzutak")]).row_keys == ["case"]
    assert run_query(page, "texts", where=[("text", "mentions", "classes")]).row_keys == ["class"]


def test_query_package_reexports_public_api_and_keeps_modules_cohesive():
    import grounder_tool.query as query_package

    assert query_package.__all__ == [
        "QueryError", "QueryResult", "format_result", "result_to_collection", "run_query", "run_query_steps",
        "validate_query_plan",
    ]
    for name in query_package.__all__:
        assert callable(getattr(query_package, name)) or name in {"QueryError", "QueryResult"}
    module_dir = Path(query_package.__file__).parent
    assert module_dir.name == "query"
    assert max(len(path.read_text(encoding="utf-8").splitlines()) for path in module_dir.glob("*.py")) <= 500


@pytest.mark.parametrize("needle", ["2023-02", "Feb 2023", "February, 2023", "02/2023"])
def test_text_operator_on_a_date_column_reads_a_month_as_its_period(needle):
    rows = [
        row("o1", [cell("order", "161"), cell("date", "2/27/23")]),
        row("o2", [cell("order", "157"), cell("date", "2/9/23")]),
        row("o3", [cell("order", "170"), cell("date", "5/17/23")]),
        row("o4", [cell("order", "150"), cell("date", "1/31/23")]),
    ]
    coll = collection([("order", "Order #"), ("date", "Date")], rows, cid="orders")
    result = run_query(page_for(coll), "orders", columns=["order"], where=[("date", "contains", needle)])
    assert sorted(item[0] for item in result.rows) == [157, 161]


def test_text_operator_on_a_date_column_reads_a_year_as_its_period():
    rows = [row("o1", [cell("date", "2/27/23")]), row("o2", [cell("date", "12/1/22")])]
    coll = collection([("date", "Date")], rows, cid="orders")
    result = run_query(page_for(coll), "orders", columns=["date"], where=[("date", "starts_with", "2022")])
    assert len(result.rows) == 1


def test_text_operator_on_a_mixed_free_text_column_matches_the_shown_text():
    rows = [
        row("r1", [cell("id", "1"), cell("review", "A decent pair of shoes")]),
        row("r2", [cell("id", "2"), cell("review", "5")]),
        row("r3", [cell("id", "3"), cell("review", "2/9/23")]),
        row("r4", [cell("id", "4"), cell("review", "Not decent at all")]),
        row("r5", [cell("id", "5"), cell("review", "Great")]),
    ]
    coll = collection([("id", "ID"), ("review", "Review")], rows, cid="reviews")
    result = run_query(page_for(coll), "reviews", columns=["id"], where=[("review", "contains", "decent")])
    assert sorted(item[0] for item in result.rows) == ["1", "4"]
    numeric = run_query(page_for(coll), "reviews", columns=["id"], where=[("review", "contains", "5")])
    assert [item[0] for item in numeric.rows] == ["2"]
