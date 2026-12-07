"""Round 6 regression tests for canonical typed values."""

from __future__ import annotations

from grounder.records import Cell, Collection, Page, Row
from grounder_tool.query import run_query


def cell(column: str, text: str, value=None, unit="", state=None) -> Cell:
    return Cell(column, text, value, unit, state or {})


def typed_collection() -> Collection:
    return Collection(
        id="products",
        kind="cards",
        label="Products",
        columns=[
            {"id": "price", "label": "Price"},
            {"id": "width", "label": "Width"},
            {"id": "rating", "label": "Rating"},
        ],
        rows=[
            Row("p1", "source_id", [
                cell("price", "$41.99", 41.99, "$", {"currency": "USD"}),
                cell("width", "16 in", 16, "in"),
                cell("rating", "65%", 3.25, "stars", {"percent": 65, "of": 5}),
            ])
        ],
        coverage={"seen": 1, "total": 1, "complete": True},
    )


def page_for(collection: Collection) -> Page:
    return Page("p", "https://example.test/", "x", "X", [800, 600], [800, 600], [], collections=[collection])


def test_rating_is_exposed_on_raw_scale_and_percent():
    result = run_query(page_for(typed_collection()), "products", columns=["rating"])
    assert result.rows == [[{"value": 3.25, "scale": 5, "percent": 65}]]


def test_currency_is_number_plus_code_and_dimensions_keep_units():
    result = run_query(page_for(typed_collection()), "products", columns=["price", "width"])
    assert result.rows == [[
        {"value": 41.99, "currency": "USD", "currency_symbol": "$"},
        {"value": 16, "unit": "in"},
    ]]


def test_unknown_currency_code_still_preserves_the_symbol():
    collection = Collection("items", "table", columns=[{"id": "price", "label": "Price"}], rows=[Row("r1", cells=[cell("price", "$9.99", 9.99, "$")])])
    result = run_query(page_for(collection), "items", columns=["price"])
    assert result.rows == [[{"value": 9.99, "currency_symbol": "$"}]]


def test_text_only_currency_symbols_parse_to_typed_currency():
    collection = Collection("items", "table", columns=[{"id": "price", "label": "Price"}], rows=[Row("r1", cells=[cell("price", "₹1,299.00")])])
    result = run_query(page_for(collection), "items", columns=["price"])
    assert result.rows == [[{"value": 1299, "currency": "INR", "currency_symbol": "₹"}]]
