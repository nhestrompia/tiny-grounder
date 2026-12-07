"""Offline tests for deterministic answer-form assistance."""

from __future__ import annotations

import json

from grounder.records import Cell, Collection, Page, Row
from grounder_tool.server.answer_cues import detect_format_cues
from grounder_tool.server.answer_format import analyze_collection, compact_answer_format
from grounder_tool.server.binder import GoalContext
from grounder_tool.server.core import GrounderCore
from tests.test_server_query_traversal import ScriptedAdapter


def cell(column: str, text: str, value=None, unit="", state=None) -> Cell:
    return Cell(column, text, value, unit, state or {})


def make_collection(rows: list[Row] | None = None) -> Collection:
    return Collection(
        "c1", "cards", "Products",
        columns=[
            {"id": "product", "label": "Product"},
            {"id": "dimensions", "label": "Dimensions"},
            {"id": "option", "label": "Option"},
            {"id": "rating", "label": "Rating"},
            {"id": "price", "label": "Price"},
        ],
        rows=rows or [
            Row("r1", key_quality="source_id", cells=[
                cell("product", "Example frame"),
                cell("dimensions", '40.64 cm x 60.96 cm'),
                cell("option", "Slate 12*18"),
                cell("rating", "65%", 3.25, "stars", {"percent": 65, "of": 5}),
                cell("price", "$41.99", 41.99, "$", {"currency": "USD"}),
            ])
        ],
        coverage={"seen": 1, "total": 1, "complete": True},
    )


def page_for(collection: Collection) -> Page:
    return Page("p", "http://x", "test", "Products", [800, 600], [800, 600], [], collections=[collection])


def dimension_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "task_type": {"type": "string"},
            "status": {"type": "string"},
            "retrieved_data": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "width_inches": {"type": "string", "description": "width in inches"},
                        "height_inches": {"type": "string", "description": "height in inches"},
                    },
                },
            },
            "error_details": {},
        },
    }


def core_for(collection: Collection, *, goal: str = "", schema: dict | None = None, enabled: bool = True) -> GrounderCore:
    return GrounderCore(
        ScriptedAdapter([page_for(collection)]),
        session_context=GoalContext(goal=goal, output_schema=schema),
        answer_format=enabled,
    )


def entry(analysis: dict, column: str) -> dict:
    return analysis["columns"][column]["entries"][0]


def test_inches_requested_against_cm_source_offers_converted_dimension():
    analysis = analyze_collection(make_collection(), "Return the dimensions in inches", dimension_schema())
    dimension = entry(analysis, "dimensions")["dimension"]
    assert dimension["width"]["forms"]["cm"] == "40.64 cm"
    assert dimension["width"]["forms"]["in"] == "16 in"
    assert dimension["height"]["forms"]["in"] == "24 in"
    assert dimension["preferred"] == {"width": "16 in", "height": "24 in"}
    assert entry(analysis, "dimensions")["preferred"] == {"width": "16 in", "height": "24 in"}


def test_in_abbreviation_dimensions_are_recognized():
    rows = [Row("r1", cells=[cell("dimensions", "16 in x 24 in")])]
    collection = Collection(
        "c1", "table", "Products", columns=[{"id": "dimensions", "label": "Dimensions"}], rows=rows,
        coverage={"seen": 1, "total": 1, "complete": True},
    )
    analysis = analyze_collection(collection, "Get the size. Return width and height.")
    dimension = entry(analysis, "dimensions")["dimension"]
    assert dimension["width"]["forms"]["source"] == "16 in"
    assert dimension["preferred"] == {"width": "16 in", "height": "24 in"}


def test_trailing_shared_dimension_unit_is_recognized():
    rows = [Row("r1", cells=[cell("dimensions", "16 x 24 in")])]
    collection = Collection(
        "c1", "table", "Products", columns=[{"id": "dimensions", "label": "Dimensions"}], rows=rows,
        coverage={"seen": 1, "total": 1, "complete": True},
    )
    dimension = entry(analyze_collection(collection, "Get the size"), "dimensions")["dimension"]
    assert dimension["width"]["unit"] == "in"
    assert dimension["height"]["unit"] == "in"
    plain_rows = [Row("r1", cells=[cell("dimensions", "Slate 12*18")])]
    plain = Collection(
        "c1", "table", "Products", columns=[{"id": "dimensions", "label": "Dimensions"}], rows=plain_rows,
        coverage={"seen": 1, "total": 1, "complete": True},
    )
    assert "dimension" not in entry(analyze_collection(plain, "Get the size"), "dimensions")


def test_quote_style_dimension_units_are_canonical_inches():
    rows = [Row("r1", cells=[cell("dimensions", 'Size16"x24"')])]
    collection = Collection(
        "c1", "table", "Products", columns=[{"id": "dimensions", "label": "Dimensions"}], rows=rows,
        coverage={"seen": 1, "total": 1, "complete": True},
    )
    dimension = entry(analyze_collection(collection, "Get the size"), "dimensions")["dimension"]
    assert dimension["preferred"] == {"width": "16 in", "height": "24 in"}

def test_unitless_dimension_answer_gets_nonblocking_done_note():
    schema = dimension_schema()
    core = core_for(make_collection(), goal="Return the dimensions in inches", schema=schema)
    out = core.read_rows("c1", columns=["dimensions"], scope="visible")
    assert "error" not in out, out
    assert out["data"]["answer_format"]["columns"]["dimensions"]["examples"][0]["dimension"]["preferred"]["width"] == "16 in"
    answer = {"task_type": "RETRIEVE", "status": "SUCCESS", "retrieved_data": [{"width_inches": "16", "height_inches": "24"}], "error_details": None}
    done = core.done({"answered": answer}, schema)
    assert done["data"]["acknowledged"] is True
    notes = done["data"]["answer_format_notes"]
    assert {note["kind"] for note in notes} == {"missing_unit"}
    assert any("16 in" in note["message"] for note in notes)
    core.close()


def test_rating_percent_or_raw_scale_preference_follows_generic_cues():
    percent = detect_format_cues("What is the rating percentage?", None)
    raw = detect_format_cues("What is the rating out of 5 stars?", None)
    assert percent["rating"] == "percent"
    assert raw["rating"] == "scaled"
    assert detect_format_cues("What is the rating out of 100?")["rating"] == "percent"
    percent_analysis = analyze_collection(make_collection(), "What is the rating percentage?")
    raw_analysis = analyze_collection(make_collection(), "What is the rating out of 5 stars?")
    assert entry(percent_analysis, "rating")["rating"]["preferred"] == 65
    assert entry(raw_analysis, "rating")["rating"]["preferred"] == {"value": 3.25, "scale": 5}
    assert entry(percent_analysis, "rating")["preferred"] == 65
    assert entry(raw_analysis, "rating")["preferred"] == {"value": 3.25, "scale": 5}


def test_exact_option_string_is_preserved_and_shortening_is_flagged():
    schema = {"properties": {"retrieved_data": {"type": "array", "items": {"type": "string"}}}}
    analysis = analyze_collection(make_collection(), "Get the exact color option", schema)
    option = entry(analysis, "option")
    assert option["exact"] == "Slate 12*18"
    assert option["preferred"] == "Slate 12*18"
    assert option["source"]["shortened_form"] == "Slate"
    assert option["source"]["drops_characters"] is True


def test_schema_property_unit_selects_column_conversion():
    rows = [Row("r1", cells=[cell("weight", "16 oz")])]
    collection = Collection(
        "c1", "table", "Products", columns=[{"id": "weight", "label": "Weight"}], rows=rows,
        coverage={"seen": 1, "total": 1, "complete": True},
    )
    schema = {"properties": {"retrieved_data": {"items": {"type": "object", "properties": {
        "weight_lb": {"type": "string", "description": "weight in pounds"},
    }}}}}
    analysis = analyze_collection(collection, "Return the weight", schema)
    quantity = entry(analysis, "weight")["quantities"][0]
    assert quantity["forms"]["lb"] == "1 lb"
    assert quantity["preferred"] == "1 lb"


def test_dimension_preference_wins_when_schema_also_has_plain_strings():
    schema = dimension_schema()
    properties = schema["properties"]["retrieved_data"]["items"]["properties"]
    properties["color"] = {"type": "string"}
    analysis = analyze_collection(make_collection(), "Return dimensions in inches and exact color", schema)
    dimension_entry = entry(analysis, "dimensions")
    assert dimension_entry["dimension"]["preferred"]["width"] == "16 in"
    assert dimension_entry.get("preferred") != dimension_entry["exact"]
    assert analysis["columns"]["dimensions"]["preferred_form"] == "dimension.preferred"


def test_duplicated_exact_string_is_preserved_without_cleaning():
    rows = [Row("r1", cells=[cell("option", "RemyRRemyR")])]
    schema = {"properties": {"retrieved_data": {"items": {"type": "string"}}}}
    analysis = analyze_collection(make_collection(rows), "Get reviewer names", schema)
    assert entry(analysis, "option")["exact"] == "RemyRRemyR"
    assert entry(analysis, "option")["preferred"] == "RemyRRemyR"


def test_width_and_height_schema_units_can_differ():
    rows = [Row("r1", cells=[cell("dimensions", "40.64 cm x 60.96 cm")])]
    collection = Collection(
        "c1", "table", "Products", columns=[{"id": "dimensions", "label": "Dimensions"}], rows=rows,
        coverage={"seen": 1, "total": 1, "complete": True},
    )
    schema = {"properties": {"retrieved_data": {"items": {"type": "object", "properties": {
        "width_inches": {"type": "string"}, "height_cm": {"type": "string"},
    }}}}}
    analysis = analyze_collection(collection, "Return width and height", schema)
    assert entry(analysis, "dimensions")["dimension"]["preferred"] == {"width": "16 in", "height": "60.96 cm"}

def test_money_exposes_numeric_currency_and_formatted_forms():
    analysis = analyze_collection(make_collection(), "What price?")
    money = entry(analysis, "price")["money"]
    assert money["value"] == 41.99
    assert money["currency"] == "USD"
    assert money["forms"] == {"numeric": 41.99, "formatted": "$41.99", "iso": "41.99 USD"}


def test_no_cue_means_no_preference_but_exact_and_typed_remain():
    rows = [Row("r1", cells=[cell("option", "Slate 12*18")])]
    analysis = analyze_collection(make_collection(rows), "Which option?", {"type": "object"})
    option = entry(analysis, "option")
    assert option["exact"] == "Slate 12*18"
    assert option["typed"]["kind"] == "string"
    assert "preferred" not in option


def test_structured_and_sql_reads_surface_hints_without_changing_rows():
    schema = dimension_schema()
    core = core_for(make_collection(), goal="Return dimensions in inches", schema=schema)
    structured = core.read_rows("c1", columns=["dimensions"], scope="visible")
    sql = core.read_rows("c1", sql="SELECT dimensions FROM c1 LIMIT 1", scope="visible")
    assert "answer_format" in structured["data"]
    assert "answer_format" in sql["data"]
    assert structured["data"]["rows"] == [["40.64 cm x 60.96 cm"]]
    assert sql["data"]["rows"] == [["40.64 cm x 60.96 cm"]]
    core.close()


def test_answer_format_precedes_rows_in_serialized_read_response():
    schema = dimension_schema()
    core = core_for(make_collection(), goal="Return dimensions in inches", schema=schema)
    out = core.read_rows("c1", columns=["dimensions"], scope="visible")
    data = out["data"]
    assert list(data)[:2] == ["coverage", "partial"]
    assert list(data).index("answer_format") < list(data).index("rows")
    serialized = json.dumps(out)
    assert serialized.find('"answer_format"') < serialized.find('"rows"')
    core.close()


def test_flag_off_and_no_context_leave_responses_identical():
    collection = make_collection()
    off = core_for(collection, goal="Return dimensions in inches", schema=dimension_schema(), enabled=False)
    plain = GrounderCore(ScriptedAdapter([page_for(collection)]))
    off_out = off.read_rows("c1", columns=["dimensions"], scope="visible")
    plain_out = plain.read_rows("c1", columns=["dimensions"], scope="visible")
    assert "answer_format" not in off_out["data"]
    assert off_out == plain_out
    off.close()
    plain.close()


def test_shortened_exact_source_gets_nonblocking_done_note():
    rows = [Row("r1", cells=[cell("option", "Slate 12*18")])]
    schema = {"properties": {"retrieved_data": {"type": "array", "items": {"type": "string"}}}}
    core = core_for(make_collection(rows), goal="Get the exact color option", schema=schema)
    out = core.read_rows("c1", columns=["option"], scope="visible")
    assert "error" not in out, out
    done = core.done({"answered": {"retrieved_data": ["Slate"]}}, schema)
    assert done["data"]["acknowledged"] is True
    notes = done["data"]["answer_format_notes"]
    assert notes[0]["kind"] == "shortened_exact"
    assert "Slate 12*18" in notes[0]["message"]
    core.close()


def test_exact_match_to_one_row_is_not_flagged_as_prefix_of_another():
    rows = [
        Row("r1", cells=[cell("option", "Slate")]),
        Row("r2", cells=[cell("option", "Slate 12*18")]),
    ]
    schema = {"properties": {"retrieved_data": {"type": "array", "items": {"type": "string"}}}}
    core = core_for(make_collection(rows), goal="Get the exact color option", schema=schema)
    assert "error" not in core.read_rows("c1", columns=["option"], scope="visible")
    done = core.done({"answered": {"retrieved_data": ["Slate"]}}, schema)
    assert "answer_format_notes" not in done["data"]
    core.close()

def test_punctuation_exact_match_gets_nonblocking_done_note():
    rows = [Row("r1", cells=[cell("option", "Slate 12*18")])]
    schema = {"properties": {"retrieved_data": {"type": "array", "items": {"type": "string"}}}}
    core = core_for(make_collection(rows), goal="Get the exact color option", schema=schema)
    assert "error" not in core.read_rows("c1", columns=["option"], scope="visible")
    done = core.done({"answered": {"retrieved_data": ["Slate 12 18"]}}, schema)
    assert done["data"]["answer_format_notes"][0]["kind"] == "inexact_exact"
    core.close()

def test_wrong_rating_scale_gets_nonblocking_done_note():
    rows = [Row("r1", cells=[cell("rating", "65%", 3.25, "stars", {"percent": 65, "of": 5})])]
    schema = {"properties": {"retrieved_data": {"type": "array", "items": {"type": "number", "description": "rating percentage"}}}}
    core = core_for(make_collection(rows), goal="What is the rating percentage?", schema=schema)
    out = core.read_rows("c1", columns=["rating"], scope="visible")
    assert "error" not in out, out
    done = core.done({"answered": {"retrieved_data": [3.25]}}, schema)
    assert done["data"]["acknowledged"] is True
    notes = done["data"]["answer_format_notes"]
    assert notes[0]["kind"] == "rating_scale"
    assert "65" in notes[0]["message"]
    core.close()


def test_server_flag_default_follows_goal_context_but_explicit_off_wins():
    from grounder_tool.server.mcp_app import parse_args

    auto = parse_args(["--goal-context", "on"])
    off = parse_args(["--goal-context", "on", "--answer-format", "off"])
    plain = parse_args([])
    assert auto.answer_format == "on" and auto.goal_context == "on"
    assert off.answer_format == "off"
    assert plain.answer_format == "off" and plain.goal_context == "off"


def test_embedded_snake_case_unit_names_are_generic_cues():
    cues = detect_format_cues('Return JSON like {"width_inches": "...", "height_inches": "..."}')
    assert cues["unit"] == "in"

def test_embedded_simple_response_instructions_cue_exact_strings():
    goal = """## Task Input
- **Task Objective:** `Get name(s) of reviewer(s) for the product`

### Retrieved data guidelines

- Return a list of objects only if explicitly requested in the task objective. Otherwise, return a list of simple types (strings, numbers, booleans, etc).
"""
    assert detect_format_cues(goal)["exact_strings"] is True
    object_goal = goal.replace(
        "Get name(s) of reviewer(s) for the product",
        'Get the size. Return a list of objects with keys "width" and "height".',
    )
    assert detect_format_cues(object_goal)["exact_strings"] is False

def test_date_iso_and_explicit_goal_format_are_exposed():
    rows = [Row("r1", cells=[cell("ordered", "Sep 3, 2022")])]
    collection = Collection(
        "c1", "table", "Orders", columns=[{"id": "ordered", "label": "Order date"}], rows=rows,
        coverage={"seen": 1, "total": 1, "complete": True},
    )
    iso = analyze_collection(collection, "When was it ordered?", {"properties": {"retrieved_data": {"items": {"type": "string", "format": "date"}}}})
    assert entry(iso, "ordered")["date"]["preferred"] == "2022-09-03"
    explicit = analyze_collection(collection, "Return the order date as MM/DD/YYYY")
    assert entry(explicit, "ordered")["date"]["forms"]["requested"] == "09/03/2022"
    assert entry(explicit, "ordered")["date"]["preferred"] == "09/03/2022"
    day_first = analyze_collection(collection, "Return the order date as DD/MM/YYYY")
    assert entry(day_first, "ordered")["date"]["preferred"] == "03/09/2022"


def test_cli_bench_passes_answer_format_flag(tmp_path):
    from demo import cli_bench
    from tests.test_cli_bench import task

    argv = cli_bench.server_argv(
        task(), cli_bench.GROUNDER_MCP_CONFIG, "", tmp_path, tmp_path / "s.jsonl", 40, True,
        grounder_answer_format="on",
    )
    assert argv[argv.index("--answer-format") + 1] == "on"


def test_unrelated_unit_evidence_is_not_surfaced():
    analysis = analyze_collection(make_collection(), "What price?")
    assert "price" in analysis["columns"]
    assert "dimensions" not in analysis["columns"]

def test_compact_output_is_bounded():
    rows = [Row(f"r{index}", cells=[cell("option", f"Option {index}*x")]) for index in range(8)]
    analysis = analyze_collection(make_collection(rows), "Get exact option", {"properties": {"retrieved_data": {"items": {"type": "string"}}}})
    compact = compact_answer_format(analysis, max_columns=1, max_examples=2)
    assert len(compact["columns"]) == 1
    column = next(iter(compact["columns"].values()))
    assert len(column["examples"]) == 2
    assert column["example_count"] == 8
