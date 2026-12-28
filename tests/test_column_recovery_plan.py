"""Recovery proposals retain complete plans and are replayable without UI actions."""

from copy import deepcopy

import pytest

from grounder.records import Cell, Collection, Element, Row
from grounder_tool.server.column_recovery import fallback_read_rows_call, unknown_column_error
from grounder_tool.server.inputs import normalize_read_rows_plan
from tests.test_server_round5e import core_for, product_page


def recovery_for(result):
    error = result["error"]
    recovery = {**error, **error["recovery"]}
    recovery.setdefault("fallback_call", recovery["corrected_call"])
    return recovery


def replay(core, call):
    assert call["tool"] == "read_rows"
    result = core.read_rows(**call["arguments"])
    assert "error" not in result, result
    return result


def test_multiple_missing_columns_produce_one_explicit_discovery_retry():
    core, adapter = core_for(product_page())
    result = core.read_rows(
        "C1", columns=["title", "capacity", "brand"],
        where=[{"column": "capacity", "op": "ge", "value": 12}], scope="traverse",
    )
    assert result["error"]["code"] == "unknown_column"
    recovery = recovery_for(result)
    assert recovery["unknown_columns"] == ["capacity", "brand"]
    assert [item["id"] for item in recovery["available_columns"]] == ["Title", "Price", "Rating"]
    assert recovery["corrected_call_kind"] == "relaxed_discovery"
    assert "discovery only" in recovery["action"]
    assert recovery["corrected_call"]["arguments"] == {
        "collection": "C1", "columns": ["Title"], "scope": "traverse",
    }
    assert {item["field"] for item in recovery["omitted_constraints"]} == {
        "columns[1]", "columns[2]", "where[0]",
    }
    assert not adapter.dispatched
    replay(core, recovery["corrected_call"])


def test_fallback_keeps_valid_filters_sort_limit_and_scope():
    core, adapter = core_for(product_page())
    result = core.read_rows(
        "C1", columns=["Title", "capacity", "brand"],
        where=[["capacity", "ge", 12], ["Price", "ge", 100]],
        sort=[["Price", "desc"], ["brand", "asc"]], limit=1, scope="loaded",
    )
    recovery = recovery_for(result)
    args = recovery["fallback_call"]["arguments"]
    assert args["where"] == [["Price", "ge", 100]]
    assert args["sort"] == [{"column": "Price", "direction": "desc"}]
    assert args["limit"] == 1 and args["scope"] == "loaded"
    assert replay(core, recovery["fallback_call"])["data"]["rows"] == [["Table"]]
    assert not adapter.dispatched


def alternate(columns):
    return Collection(
        id="alternative", kind="table", label="Inventory",
        columns=[{"id": column, "label": column} for column in columns],
        rows=[Row("item", cells=[Cell(column, "12", 12) for column in columns])],
    )


@pytest.mark.parametrize("missing_reference", [
    {"columns": ["Title", "brand"]},
    {"where": [["brand", "eq", "Acme"]]},
    {"group_by": ["brand"]},
    {"measures": [{"measure": "sum", "column": "brand", "as": "total"}]},
    {"sort": [["brand", "asc"]]},
])
def test_alternative_matching_first_missing_column_must_support_whole_plan(missing_reference):
    page = product_page()
    page.collections.append(alternate(["Title", "capacity"]))
    core, adapter = core_for(page)
    result = core.read_rows("C1", **{
        "columns": ["Title"],
        **missing_reference,
        "where": [["capacity", "ge", 12], *missing_reference.get("where", [])],
    })
    recovery = recovery_for(result)
    assert not recovery.get("matching_collections")
    assert not adapter.dispatched
    replay(core, recovery["fallback_call"])


def test_complete_alternative_retains_constraints_and_replays():
    page = product_page()
    page.collections.extend([
        alternate(["Title", "capacity"]),
        Collection(id="complete", kind="table", label="Complete inventory", rows=[
            Row("item", cells=[Cell("Title", "Rack"), Cell("capacity", "12", 12), Cell("brand", "Acme")]),
        ]),
    ])
    core, adapter = core_for(page)
    result = core.read_rows(
        "C1", columns=["Title", "capacity", "brand"],
        where=[["capacity", "ge", 12]], sort=[["brand", "asc"]], limit=2, scope="loaded",
    )
    recovery = recovery_for(result)
    assert len(recovery["matching_collections"]) == 1
    assert recovery["corrected_call_kind"] == "matching_collection"
    args = recovery["corrected_call"]["arguments"]
    assert args["columns"] == ["Title", "capacity", "brand"]
    assert args["where"] == [["capacity", "ge", 12]]
    assert args["sort"] == [{"column": "brand", "direction": "asc"}]
    assert args["limit"] == 2 and args["scope"] == "loaded"
    assert replay(core, recovery["corrected_call"])["data"]["rows"] == [["Rack", 12, "Acme"]]
    assert not adapter.dispatched


def test_omitted_measure_also_omits_its_sort_alias():
    core, _adapter = core_for(product_page())
    result = core.read_rows(
        "C1", group_by=["Title"],
        measures=[{"measure": "sum", "column": "capacity", "as": "total"},
                  {"measure": "max", "column": "Price", "as": "highest"}],
        sort=[["total", "desc"], ["highest", "desc"]],
    )
    recovery = recovery_for(result)
    args = recovery["fallback_call"]["arguments"]
    assert args["sort"] == [{"column": "highest", "direction": "desc"}]
    assert args["measures"] == [{"measure": "max", "column": "Price", "as": "highest"}]
    assert {item["field"] for item in recovery["omitted_constraints"]} == {"measures[0]", "sort[0]"}
    replay(core, recovery["fallback_call"])


def test_visible_filter_keeps_value_when_projection_mentions_column_first():
    page = product_page()
    page.elements.append(Element(3, "checkbox", "12", context="Capacity", tag="input", node_id="capacity12"))
    core, _adapter = core_for(page)
    result = core.read_rows("C1", columns=["capacity", "brand"], where=[["capacity", "ge", 12]])
    recovery = recovery_for(result)
    assert recovery["visible_filter"]["open_view_call"]["arguments"]["view"]["filters"] == [
        {"field": "capacity", "operator": "ge", "value": 12},
    ]


def test_single_column_helpers_remain_compatible_and_do_not_mutate_plan():
    page = product_page()
    plan = {"columns": ["Title", "capacity"], "where": [["capacity", "ge", 12]], "scope": "loaded"}
    original = deepcopy(plan)
    error = unknown_column_error(page, None, page.collections[0], name="capacity", plan=plan)
    assert error.recovery["fallback_call"] == fallback_read_rows_call("C1", plan, "capacity")
    normalize_read_rows_plan(page, **error.recovery["corrected_call"]["arguments"])
    assert plan == original


def test_alternative_with_all_columns_must_also_support_retained_grouped_sort():
    page = product_page()
    page.collections.append(alternate(["Title", "capacity", "brand"]))
    core, adapter = core_for(page)
    result = core.read_rows(
        "C1", columns=["Title"], group_by=["Title"],
        where=[["capacity", "ge", 12]], sort=[["brand", "asc"]],
    )
    recovery = recovery_for(result)
    assert not recovery.get("matching_collections")
    assert recovery["corrected_call_kind"] == "relaxed_discovery"
    replay(core, recovery["corrected_call"])
    assert not adapter.dispatched


def test_fallback_keeps_valid_grouping_and_measures():
    core, adapter = core_for(product_page())
    result = core.read_rows(
        "C1", columns=["Title", "capacity"], group_by=["Title", "brand"],
        measures=[{"measure": "max", "column": "Price", "as": "highest"}],
        sort=[["highest", "desc"]], limit=1, scope="loaded",
    )
    recovery = recovery_for(result)
    args = recovery["corrected_call"]["arguments"]
    assert args["group_by"] == ["Title"]
    assert args["measures"] == [{"measure": "max", "column": "Price", "as": "highest"}]
    assert args["sort"] == [{"column": "highest", "direction": "desc"}]
    replay(core, recovery["corrected_call"])
    assert not adapter.dispatched


def test_invalid_retained_plan_does_not_fall_back_to_a_single_spelling_guess():
    core, adapter = core_for(product_page())
    error = core.read_rows("C1", columns=["Prce", "brand"], limit=-1)["error"]
    assert error["code"] == "unknown_column"
    assert error["recovery"]["unknown_columns"] == ["Prce", "brand"]
    assert not error.get("corrected_call")
    assert not error["recovery"].get("corrected_call")
    assert not adapter.dispatched


def test_visible_filter_does_not_suggest_only_one_end_of_a_range():
    page = product_page()
    page.elements.append(Element(3, "checkbox", "12", context="Capacity", tag="input", node_id="capacity12"))
    core, adapter = core_for(page)
    result = core.read_rows("C1", columns=["capacity"], where=[["capacity", "ge", 12], ["capacity", "le", 20]])
    recovery = recovery_for(result)
    assert recovery["visible_filter"]["present"]
    assert "open_view_call" not in recovery["visible_filter"]
    assert {item["field"] for item in recovery["omitted_constraints"]} == {"columns[0]", "where[0]", "where[1]"}
    assert not adapter.dispatched
