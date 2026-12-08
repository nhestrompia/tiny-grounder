from __future__ import annotations

import pytest

from grounder.records import Cell, Collection, Row
from grounder_tool.server.completion import corrected_answer_example, validate_answer_schema
from grounder_tool.server.errors import ServerError
from grounder_tool.server.inputs import normalize_read_rows_plan, normalize_where_with_notes, resolve_collection_name
from grounder.records import Page
from tests.test_server_snapshot_first import nav_server, web_core  # noqa: F401


def _collection(cid: str, label: str) -> Collection:
    columns = [{"id": "title", "label": "Title"}]
    return Collection(cid, "table", label, columns, [Row("r1", cells=[Cell("title", "x")])], {"seen": 1, "total": 1, "complete": True})


def test_conflicting_operator_spellings_are_rejected_not_interpreted():
    with pytest.raises(ServerError) as err:
        normalize_where_with_notes([{"column": "Price", "op": "ge", "operator": "lt", "value": 10}])
    assert err.value.code == "invalid_argument"
    assert "conflicting operator" in err.value.detail
    assert "valid_options" in err.value.recovery


def test_meaningful_unknown_query_keys_are_rejected_and_harmless_notes_are_ignored():
    page = Page("p", "http://x", "x", "x", [800, 600], [800, 600], [], collections=[_collection("table-1", "Orders")])
    with pytest.raises(ServerError) as err:
        normalize_read_rows_plan(page, collection="Orders", where=[{"column": "Title", "op": "eq", "value": "x", "approximate": True}])
    assert err.value.code == "invalid_argument"
    assert "unexpected key" in err.value.detail

    _cid, plan = normalize_read_rows_plan(page, collection="Orders", where=[{"column": "Title", "op": "eq", "value": "x", "note": "agent annotation"}])
    assert plan["where"] == [{"column": "title", "op": "eq", "value": "x"}]
    assert any(item["interpreted_as"] == "ignored" for item in plan["interpreted_as"])


def test_ambiguous_collection_names_return_titled_candidates_and_no_guess():
    page = Page(
        "p", "http://x", "x", "x", [800, 600], [800, 600], [],
        collections=[_collection("table-1", "Reviews"), _collection("table-2", "Reviews")],
    )
    with pytest.raises(ServerError) as err:
        resolve_collection_name(page, "Reviews")
    assert err.value.code == "ambiguous_collection"
    candidates = err.value.recovery["candidates"]
    assert len(candidates) == 2
    assert all({"handle", "title", "row_count"} <= set(item) for item in candidates)
    assert {item["handle"] for item in candidates} == {"table-1", "table-2"}


def test_read_rows_unknown_key_error_contains_complete_copyable_correction(web_core, nav_server):
    web_core.open(f"{nav_server}/skin")
    out = web_core.read_rows(
        "Products",
        where=[{"column": "Price", "op": "ge", "value": 10, "approximate": True}],
    )
    assert out["error"]["code"] == "invalid_argument"
    corrected = out["error"]["corrected_call"]
    assert corrected["tool"] == "read_rows"
    assert corrected["arguments"]["where"] == [{"column": "Price", "op": "ge", "value": 10}]
    assert "approximate" not in corrected["arguments"]["where"][0]


def test_done_schema_error_identifies_field_and_builds_corrected_example():
    schema = {"type": "object", "properties": {"retrieved_data": {"type": "array", "items": {"type": "object", "properties": {"rating": {"type": "string"}}}}}}
    value = {"retrieved_data": [{"rating": 3}]}
    corrected, errors, changed = validate_answer_schema(value, schema)
    assert changed is True
    assert corrected["retrieved_data"][0]["rating"] == "3"
    assert errors == []

    invalid, errors, _changed = validate_answer_schema({"retrieved_data": None}, schema)
    assert errors[0]["path"] == "$.retrieved_data"
    example = corrected_answer_example(invalid, schema, errors)
    assert example["retrieved_data"] == []


def test_count_rows_with_a_column_still_counts_rows_and_says_the_column_was_ignored():
    from grounder_tool.server.inputs import normalize_measures_with_notes

    measures, notes = normalize_measures_with_notes([{"fn": "count", "column": "Status", "as": "n"}])
    assert measures == [{"measure": "count_rows", "as": "n"}]
    assert any(note.get("interpreted_as") == "count_rows" and "ignored" in note["reason"] for note in notes)


def test_visible_title_matching_uses_whole_tokens_not_substrings():
    page = Page("p", "http://x", "x", "x", [800, 600], [800, 600], [], collections=[_collection("table-1", "Items Ordered")])
    with pytest.raises(ServerError) as err:
        resolve_collection_name(page, "item")
    assert err.value.code == "unknown_collection"

    cid, resolution = resolve_collection_name(page, "Order Items Ordered")
    assert cid == "table-1" and resolution["matched_by"] == "visible_title"


@pytest.mark.parametrize(
    ("raw", "operator", "value"),
    [
        ("<199", "lt", 199),
        ("<= 199", "le", 199),
        ("!= 0", "ne", 0),
        ("=199", "eq", 199),
        ("under $199", "lt", 199),
        ("less than 199", "lt", 199),
        ("$199", "eq", 199),
    ],
)
def test_where_embedded_operator_values_are_interpreted(raw, operator, value):
    where, notes = normalize_where_with_notes({"price": raw})
    assert where == [{"column": "price", "op": operator, "value": value}]
    assert notes


def test_where_nested_operator_dict_and_between_phrase_are_interpreted():
    where, notes = normalize_where_with_notes({"price": {"lte": "199"}, "rating": {"gt": 4}})
    assert where == [
        {"column": "price", "value": 199, "op": "le"},
        {"column": "rating", "value": 4, "op": "gt"},
    ]
    assert len(notes) >= 2

    ranged, range_notes = normalize_where_with_notes({"price": "between 50 and 100"})
    assert ranged == [{"column": "price", "op": "between", "value": [50, 100]}]
    assert range_notes


def test_typed_where_embedded_operator_overrides_only_the_default_equality():
    where, notes = normalize_where_with_notes([{"column": "Price", "value": "<199"}])
    assert where == [{"column": "Price", "op": "lt", "value": 199}]
    assert any(note.get("reason") == "embedded operator in value" for note in notes)


def test_conflicting_embedded_and_explicit_operators_are_rejected():
    with pytest.raises(ServerError) as err:
        normalize_where_with_notes([{"column": "Price", "op": "eq", "value": "<199"}])
    assert err.value.code == "invalid_argument"
    assert "conflicting operators" in err.value.detail

    with pytest.raises(ServerError) as nested:
        normalize_where_with_notes({"price": {"lt": 199, "gt": 100}})
    assert nested.value.code == "invalid_argument"
    assert "conflicting operators" in nested.value.detail


def test_read_rows_natural_sort_and_string_projection_are_interpreted(web_core, nav_server):
    web_core.open(f"{nav_server}/skin")
    out = web_core.read_rows("Products", columns="Name", sort={"Price": "desc"}, limit=1, detail="full")
    assert "error" not in out, out
    assert "normalized_plan" not in out
    assert out["data"]["scope"]["columns"] == ["name"]
    assert out["data"]["sort"] == [{"key": "price", "direction": "desc", "type": "column"}]
    assert any(note.get("reason") == "natural column/direction object" for note in out["data"]["interpreted_as"])


def test_conflicting_sort_column_spellings_are_rejected():
    from grounder_tool.server.inputs import normalize_sort_with_notes

    with pytest.raises(ServerError) as err:
        normalize_sort_with_notes([{"column": "Price", "field": "Name", "direction": "desc"}])
    assert err.value.code == "invalid_argument"
    assert "conflicting sort column" in err.value.detail


def test_single_where_triple_and_sort_pair_are_interpreted(web_core, nav_server):
    web_core.open(f"{nav_server}/skin")
    out = web_core.read_rows("Products", where=["Price", "<", 20], sort=["Price", "desc"], limit=1, detail="full")
    assert "error" not in out, out
    assert "normalized_plan" not in out
    assert out["data"]["filters"] == [{"column": "price", "op": "lt", "value": 20}]
    assert out["data"]["sort"] == [{"key": "price", "direction": "desc", "type": "column"}]
