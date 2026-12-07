from __future__ import annotations

from grounder.records import Cell, Collection, Page, Row
from tools.binding_oracle import (
    Filter,
    Measure,
    PlanStep,
    Program,
    SortKey,
    TaskSpec,
    TypedPlan,
    compare_components,
    execute_program,
    gold_program,
    load_dev_tasks,
    oracle_family_program,
    parse_period,
    response_for,
    rule_program,
    shape_simple,
)
from grounder_tool.query import run_query


def task(template_id: int, intent: str, instantiation: dict | None = None) -> TaskSpec:
    return TaskSpec(
        task_id=999,
        wa="wa-999",
        site="shopping_admin",
        intent=intent,
        template_id=template_id,
        template="",
        instantiation=instantiation or {},
        start_urls=(),
        expected_status="SUCCESS",
        expected_data=[],
        labels=("derived/computed",),
    )


def page_with_collection(collection: Collection) -> Page:
    return Page("p", "https://example.test", "test", "Test", [800, 600], [800, 600], [], collections=[collection])


def test_parse_period_supports_years_month_ranges_and_quarters():
    assert parse_period("in 2022") == ("2022-01-01", "2023-01-01")
    assert parse_period("from Feb 2022 through Nov 2022, inclusive") == ("2022-02-01", "2022-12-01")
    assert parse_period("Quarter 1 2022") == ("2022-01-01", "2022-04-01")


def test_rule_binds_monthly_count_to_status_date_population():
    specimen = task(
        270,
        'Get the monthly count of completed orders from Feb 2022 through Nov 2022, inclusive. Return a list of objects with keys "month" and "count".',
        {"period": "from Feb 2022 through Nov 2022, inclusive"},
    )
    program = rule_program(specimen)
    assert program is not None
    assert program.plan.collection == "orders"
    assert program.plan.group_by == ("month",)
    assert program.plan.derive[0].op == "date_trunc"
    assert program.plan.derive[0].column == "purchase-date"
    assert (Filter("status", "eq", "Complete"), Filter("purchase-date", "date_in_period", ["2022-02-01", "2022-12-01"])) == program.plan.filters
    assert program.shaper == "month_count"


def test_rule_binds_rating_review_comparative_and_projection():
    specimen = task(
        250,
        'Get title and rating for all reviews with 4 stars or above for Antonia Racer Tank. Return a list of objects with keys "title" and "rating".',
        {"product": "Antonia Racer Tank"},
    )
    program = rule_program(specimen)
    assert program is not None
    assert program.plan.columns == ("title", "rating")
    assert Filter("product", "contains_all", "antonia racer tank") in program.plan.filters
    assert Filter("rating", "ge", 4) in program.plan.filters


def test_rule_binds_count_measure_and_phone_lookup_alias():
    count_task = task(248, "How many reviews did our shop receive in Apr 2023?", {"time": "in Apr 2023"})
    count_program = rule_program(count_task)
    assert count_program is not None
    assert count_program.plan.measures == (Measure("count_rows", alias="count"),)

    phone_task = task(
        364,
        'Get the customer name and email with phone number +1 2058812302. Return a list of objects with keys "name" and "email".',
        {"PhoneNum": "+1 2058812302"},
    )
    phone_program = rule_program(phone_task)
    assert phone_program is not None
    assert phone_program.plan.collection == "customers"
    assert phone_program.plan.columns == ("name", "email")
    assert Filter("phone_digits", "eq", "2058812302") in phone_program.plan.filters
    assert phone_program.plan.derive[0].op == "digits"


def test_execute_program_runs_typed_query_and_shapes_objects():
    columns = [
        {"id": "title", "label": "Title"},
        {"id": "rating", "label": "Rating"},
        {"id": "product", "label": "Product"},
    ]
    rows = [
        Row("r1", cells=[
            cell for cell in [
                Cell("title", "Good"),
                Cell("rating", "4/5", 4, state={"checked_of": [4, 5]}),
                Cell("product", "Tank"),
            ]
        ]),
    ]
    collection = Collection("reviews_enriched", "table", columns=columns, rows=rows, coverage={"seen": 1, "total": 1, "complete": True})
    program = Program(
        (PlanStep("result", TypedPlan(
            "reviews_enriched",
            columns=("title", "rating"),
            filters=(Filter("rating", "ge", 4),),
            sort=(SortKey("title", "asc"),),
        )),),
        shaper="objects",
        output_keys=("title", "rating"),
    )
    outcome = execute_program(page_with_collection(collection), program)
    assert outcome.status == "ok"
    assert outcome.data == [{"title": "Good", "rating": {"value": 4, "scale": 5, "percent": 80}}]


def test_component_scores_are_exact_for_same_plan_and_partial_for_wrong_column():
    gold = TypedPlan("orders", columns=("purchase-date",), filters=(Filter("status", "eq", "Complete"),), sort=(SortKey("purchase-date", "asc"),))
    same = compare_components(gold, gold)
    assert same.collection == same.columns == same.filters == same.measures == same.sort == 1.0
    wrong = compare_components(gold, TypedPlan("orders", columns=("id",), filters=gold.filters, sort=gold.sort))
    assert wrong.collection == 1.0
    assert wrong.columns == 0.0
    assert wrong.filters == 1.0


def test_response_for_empty_denotation_is_not_found():
    assert response_for([])["status"] == "NOT_FOUND_ERROR"
    assert response_for([0])["status"] == "SUCCESS"
    assert response_for([0])["retrieved_data"] == [0]


def test_month_count_shaper_uses_parsed_dates():
    collection = Collection(
        "orders",
        "table",
        columns=[{"id": "purchase-date", "label": "Purchase Date"}],
        rows=[
            Row("1", cells=[Cell("purchase-date", "Feb 2, 2022")]),
            Row("2", cells=[Cell("purchase-date", "Feb 8, 2022")]),
            Row("3", cells=[Cell("purchase-date", "Mar 1, 2022")]),
        ],
        coverage={"seen": 3, "total": 3, "complete": True},
    )
    result = run_query(
        page_with_collection(collection), "orders",
        derive=[{"as": "month", "op": "date_trunc", "column": "purchase-date", "unit": "month"}],
        group_by=["month"], measures=[("count_rows",)], sort=[("month", "asc")],
    )
    assert shape_simple(result, "month_count", ()) == [
        {"month": "February", "count": 2},
        {"month": "March", "count": 1},
    ]


def test_gold_bestseller_brand_aggregates_report_rows_by_family():
    rows = [
        Row("q1-0", cells=[Cell("period", "20220101_to_20220401"), Cell("product", "Dash Digital Watch"), Cell("ordered-quantity", "3", 3)]),
        Row("q1-1", cells=[Cell("period", "20220101_to_20220401"), Cell("product", "Quest Lumaflex™ Band"), Cell("ordered-quantity", "3", 3)]),
        Row("q1-2", cells=[Cell("period", "20220101_to_20220401"), Cell("product", "Sprite Yoga Strap 6 foot"), Cell("ordered-quantity", "2", 2)]),
        Row("q1-3", cells=[Cell("period", "20220101_to_20220401"), Cell("product", "Sprite Stasis Ball 55 cm"), Cell("ordered-quantity", "2", 2)]),
    ]
    collection = Collection("bestsellers", "table", columns=[], rows=rows, coverage={"seen": 4, "total": 4, "complete": True})
    specimen = task(279, "Get the top-1 best-selling brand name(s) in Quarter 1 2022", {"n": 1, "period": "Quarter 1 2022", "entity": "brand name(s)"})
    program = gold_program(specimen)
    assert program is not None
    outcome = execute_program(page_with_collection(collection), program)
    assert outcome.status == "ok"
    assert outcome.data == ["Sprite"]


def test_gold_bestseller_product_uses_only_requested_period():
    rows = [
        Row("2022-0", cells=[Cell("period", "20220101_to_20230101"), Cell("product", "Quest Lumaflex™ Band"), Cell("ordered-quantity", "5", 5)]),
        Row("2022-1", cells=[Cell("period", "20220101_to_20230101"), Cell("product", "Sprite Stasis Ball 55 cm"), Cell("ordered-quantity", "4", 4)]),
        Row("2023-0", cells=[Cell("period", "20230101_to_20240101"), Cell("product", "Sprite Yoga Strap 6 foot"), Cell("ordered-quantity", "99", 99)]),
    ]
    collection = Collection("bestsellers", "table", columns=[], rows=rows, coverage={"seen": 3, "total": 3, "complete": True})
    specimen = task(279, "Get the top-2 best-selling product name(s) in 2022", {"n": 2, "period": "2022", "entity": "product name(s)"})
    program = gold_program(specimen)
    assert program is not None
    outcome = execute_program(page_with_collection(collection), program)
    assert outcome.status == "ok"
    assert outcome.data == ["Quest Lumaflex™ Band", "Sprite Stasis Ball 55 cm"]


def test_dev_task_loader_uses_ledger_dev_scope():
    from pathlib import Path

    import pytest

    if not Path("runs/gaps/ledger.json").exists() or not Path("runs/webarena/webarena-verified/assets/dataset/webarena-verified.json").exists():
        pytest.skip("requires ignored binding ledger and WebArena dataset artifacts")
    tasks = load_dev_tasks()
    assert len(tasks) == 87
    assert {0, 111, 292, 388} <= {item.task_id for item in tasks}
    assert not {792, 793} & {item.task_id for item in tasks}


def test_rule_binder_is_template_id_independent_for_same_natural_language():
    intent = 'Get title and rating for all reviews with 4 stars or above for Antonia Racer Tank. Return a list of objects with keys "title" and "rating".'
    first = rule_program(task(250, intent, {"product": "Antonia Racer Tank"}))
    second = rule_program(task(999999, intent, {"product": "different metadata must not matter"}))
    assert first == second


def test_rule_binder_source_has_no_task_or_template_dispatch():
    import inspect

    import tools.binding.rule as rule_module

    source = inspect.getsource(rule_module)
    assert "template_id" not in source
    assert "task_id" not in source
    assert "Deliberate" not in source
    assert "unhappy_customer_rule" not in source
    assert "cancellation_rule" not in source
    assert "bestseller_rule" not in source


def test_negative_superlative_rule_builds_review_then_customer_join():
    specimen = task(244, "Get the email address of the customer who is most unhappy with Circe fleece")
    program = oracle_family_program(specimen)
    assert rule_program(specimen) is None
    assert program is not None
    assert [step.name for step in program.steps] == ["unhappy_review", "customer_contact"]
    review, contact = program.steps
    assert review.plan.sort == (SortKey("rating", "asc"),)
    assert contact.plan.collection == "customers"
    assert contact.plan.joins[0].collection == "unhappy_review"


def test_cancellation_superlative_is_not_confused_with_most_recent_adjective():
    cancellation_task = task(234, "Get the email of the customer who has the most cancellations in the history")
    superlative = oracle_family_program(cancellation_task)
    recent = rule_program(task(366, "Get the customer email of the most recent cancelled order"))
    assert rule_program(cancellation_task) is None
    assert superlative is not None and superlative.steps[0].name == "top_customers"
    assert recent is not None and recent.steps[0].name == "result"
    assert recent.plan.sort == (SortKey("purchase-date", "desc"),)


def test_capture_review_parser_reads_rating_author_date_and_content():
    from tools.binding.capture_repair import parse_review_block

    block = '''
    <div class="review-title">Great</div>
    <div class="rating-result" id="review_7_vote_8" title="80%"><span><span itemprop="ratingValue">80%</span></span></div>
    <div class="review-content">Works well.</div>
    <strong class="review-details-value" itemprop="author">A Reviewer</strong>
    <time class="review-details-value" itemprop="datePublished">4/20/23">4/20/23</time>
    '''
    parsed = parse_review_block(block, "product-slug")
    assert parsed is not None
    fields = {cell.column: cell for cell in parsed.cells}
    assert fields["product"].text == "product-slug"
    assert fields["rating"].value == 4
    assert fields["author"].text == "A Reviewer"


def test_capture_product_card_parser_reads_title_price_and_url():
    from tools.binding.capture_repair import parse_product_cards

    fragment = '''
    <div class="product-item-info">
      <a class="product-item-link" href="http://localhost:7770/item.html"> Example Product </a>
      <span id="product-price-1" data-price-amount="19.99" class="price-wrapper"><span class="price">$19.99</span></span>
    </div>
    '''
    rows = parse_product_cards(fragment, "example")
    assert len(rows) == 1
    fields = {cell.column: cell for cell in rows[0].cells}
    assert fields["title"].text == "Example Product"
    assert fields["price"].value == 19.99
    assert fields["url"].text.endswith("/item.html")


def test_surface_literalness_detects_schema_columns_absent_from_task_text():
    from tools.binding.analysis import surface_analysis

    columns = [
        {"id": "purchase-date", "label": "Purchase Date"},
        {"id": "ordered-quantity", "label": "Ordered Quantity"},
    ]
    collection = Collection("orders", "table", columns=columns, rows=[], coverage={"seen": 0, "total": 0, "complete": True})
    pages = {"p": page_with_collection(collection)}
    specimen = task(279, "Get the most recent purchase date")
    program = Program((PlanStep("result", TypedPlan(
        "orders", columns=("purchase-date",), measures=(Measure("sum", "ordered-quantity", "quantity"),),
    )),))
    analysis = surface_analysis(specimen, program, pages)
    assert analysis["literal"] is False
    assert analysis["nonliteral_columns"] == ["ordered-quantity"]


def test_clustered_bootstrap_reports_discordance_and_deterministic_interval():
    from tools.binding.analysis import clustered_bootstrap

    rows = [
        {"task_id": 1, "template_id": 10, "gold": 1.0, "rules": 0.0, "diff": 1.0},
        {"task_id": 2, "template_id": 10, "gold": 1.0, "rules": 1.0, "diff": 0.0},
        {"task_id": 3, "template_id": 11, "gold": 0.0, "rules": 0.0, "diff": 0.0},
    ]
    stats = clustered_bootstrap(rows, resamples=200, seed=1)
    assert stats["n"] == 3
    assert stats["clusters"] == 2
    assert stats["discordant"]["gold_only"] == 1
    assert stats["ci95"][0] <= stats["mean_diff"] <= stats["ci95"][1]
    assert stats == clustered_bootstrap(rows, resamples=200, seed=1)
