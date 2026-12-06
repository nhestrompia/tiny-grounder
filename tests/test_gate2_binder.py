from __future__ import annotations

import json

from grounder.records import Cell, Collection, Page, Row
from grounder_tool.server.binder import BindingResult, Binder, GoalContext, OracleBinder, RowVerdict, binder_from_spec, compact_binding
from grounder_tool.server.core import GrounderCore
from tests.test_server_query_traversal import ScriptedAdapter


def collection_page() -> Page:
    rows = [
        Row("p1", key_quality="source_id", cells=[Cell("title", "Included brush head"), Cell("price", "$12.99", 12.99, "$")]),
        Row("p2", key_quality="source_id", cells=[Cell("title", "Generic compatible head"), Cell("price", "$18.99", 18.99, "$")]),
    ]
    collection = Collection(
        "c1", "cards", "Search results / Products",
        columns=[{"id": "title", "label": "Title"}, {"id": "price", "label": "Price"}],
        rows=rows,
        coverage={"seen": 2, "total": 2, "complete": True},
    )
    return Page("p", "http://x", "test", "Products", [800, 600], [800, 600], [], collections=[collection])


def oracle_labels(path):
    payload = {
        "version": 1,
        "tasks": {
            "wa-x": {
                "goal_regex": "brush heads",
                "required_columns": ["title", "price"],
                "output_shape": {"names": "exact full source titles"},
                "population": {"required": True, "expected_cardinality": 1},
                "collections": [{
                    "match": {"label_contains": "products"},
                    "rows": {
                        "p1": {
                            "include": True,
                            "reason_code": "target_product_type",
                            "reason": "genuine requested product",
                            "fields": {"title": {"exact": "Included brush head", "normalized": "Included brush head"}},
                        },
                    },
                    "default_exclude": {"reason_code": "semantic_boundary", "reason": "outside requested product type"},
                }],
            },
        },
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def core_with_binder(binder: Binder | None, context: GoalContext | None = None) -> GrounderCore:
    return GrounderCore(
        ScriptedAdapter([collection_page()]),
        binder=binder,
        session_context=context or GoalContext(),
    )


def test_goal_context_update_echo_and_clear():
    core = core_with_binder(None)
    out = core.context(goal="find rows", output_schema={"names": "exact"}, current_date="2023-03-15")
    assert out["kind"] == "context"
    assert out["data"]["goal"] == "find rows"
    assert out["data"]["output_schema"] == {"names": "exact"}
    assert out["data"]["binder_configured"] is False
    cleared = core.context(clear=True)
    assert cleared["data"]["present"] is False
    core.close()


def test_oracle_binder_requires_goal_and_emits_row_verdicts(tmp_path):
    labels = oracle_labels(tmp_path / "labels.json")
    binder = OracleBinder(labels, task_id="wa-x")
    collection = collection_page().collections[0]
    request_rows = [GrounderCore._binding_row(row) for row in collection.rows]
    request = lambda goal: __import__("grounder_tool.server.binder", fromlist=["BindingRequest"]).BindingRequest(
        goal=goal,
        subgoal="",
        output_schema=None,
        current_date="",
        collection={"id": collection.id, "label": collection.label, "kind": collection.kind, "columns": collection.columns},
        rows=request_rows,
        coverage={"complete": True},
    )
    missing = binder.bind(request(""))
    assert missing.abstain is True
    assert missing.reason_code == "missing_goal_context"
    result = binder.bind(request("Oral-B brush heads designed for children"))
    assert result.abstain is False
    assert [row.row_key for row in result.rows if row.include] == ["p1"]
    assert [row.row_key for row in result.rows if not row.include] == ["p2"]
    assert result.rows[0].fields["title"]["exact"] == "Included brush head"
    assert result.population["sufficient"] is True


def test_binder_from_spec_validation(tmp_path):
    assert binder_from_spec("none") is None
    labels = oracle_labels(tmp_path / "labels.json")
    assert isinstance(binder_from_spec(f"oracle:{labels}", task_id="wa-x"), OracleBinder)


def test_read_rows_surfaces_compact_binding_without_hiding_raw_rows(tmp_path):
    labels = oracle_labels(tmp_path / "labels.json")
    binder = OracleBinder(labels, task_id="wa-x")
    context = GoalContext(goal="Oral-B brush heads designed for children")
    core = core_with_binder(binder, context)
    out = core.read_rows("c1", columns=["title", "price"], scope="visible", subgoal="select exact rows")
    assert "error" not in out, out
    assert len(out["data"]["rows"]) == 2
    assert out["data"]["rows"][0][0] == "Included brush head"
    assert out["data"]["rows"][1][0] == "Generic compatible head"
    binding = out["data"]["binding"]
    assert binding["match_count"] == 1
    assert binding["excluded_count"] == 1
    assert binding["matches"][0]["row_key"] == "p1"
    assert binding["matches"][0]["fields"]["title"]["exact"] == "Included brush head"
    assert binding["output_shape"]["names"] == "exact full source titles"
    assert out["normalized_plan"]["subgoal"] == "select exact rows"
    core.close()


def test_read_rows_backward_compatible_without_context_or_binder(tmp_path):
    plain = core_with_binder(None)
    binderless = plain.read_rows("c1", columns=["title"], scope="visible")
    labels = oracle_labels(tmp_path / "labels.json")
    oracle = core_with_binder(OracleBinder(labels, task_id="wa-x"))
    no_goal = oracle.read_rows("c1", columns=["title"], scope="visible")
    assert "binding" not in binderless["data"]
    assert no_goal["data"]["binding"]["reason_code"] == "missing_goal_context"
    assert binderless["data"]["rows"] == no_goal["data"]["rows"]
    assert binderless["data"]["coverage"] == no_goal["data"]["coverage"]
    plain.close()
    oracle.close()


def test_find_surfaces_binding_summary(tmp_path):
    labels = oracle_labels(tmp_path / "labels.json")
    context = GoalContext(goal="Oral-B brush heads designed for children")
    core = core_with_binder(OracleBinder(labels, task_id="wa-x"), context)
    out = core.find_text("brush", subgoal="select exact rows")
    assert "error" not in out, out
    assert out["data"]["binding"]["collections"][0]["match_count"] == 1
    core.close()


def test_compact_binding_bounds_excluded_samples():
    rows = [
        RowVerdict(str(index), False, 1.0, "outside") for index in range(20)
    ]
    compact = compact_binding(BindingResult(False, rows=rows))
    assert compact["excluded_count"] == 20
    assert len(compact["excluded_sample"]) == 8


def test_small_profile_exposes_context_only_when_enabled():
    import asyncio

    from grounder_tool.server.mcp_app import build_mcp

    core = core_with_binder(None)
    try:
        enabled, enabled_pool = build_mcp(core, profile="small", context_enabled=True)
        disabled, disabled_pool = build_mcp(core, profile="small", context_enabled=False)
        try:
            enabled_names = {tool.name for tool in asyncio.run(enabled.list_tools())}
            disabled_names = {tool.name for tool in asyncio.run(disabled.list_tools())}
        finally:
            enabled_pool.shutdown()
            disabled_pool.shutdown()
        assert "context" in enabled_names
        assert "run" not in enabled_names
        assert "context" not in disabled_names
    finally:
        core.close()


def test_label_builder_matches_dimension_gold_only_within_one_cell():
    from tools.build_gate2_labels import row_matches_gold

    gold = {"width": "^16(?:\\.0+)?\\s*inch$", "height": "^24(?:\\.0+)?\\s*inch$"}
    framed = {"cells": {"product": 'Forest Canvas Print Size16"x24"', "price": "$29.99"}}
    split = {"cells": {"product": "Poster 16 pack", "price": "$24.00"}}
    assert row_matches_gold(framed, gold)
    assert not row_matches_gold(split, gold)
    assert row_matches_gold({"cells": {"option": "Blue 3"}}, "Blue 3")
