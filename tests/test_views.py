from __future__ import annotations

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.views import est_tokens, render


def cell(column: str, text: str = "", ref: int | None = None) -> Cell:
    return Cell(column=column, text=text, ref=ref)


def page_with_collection(collection: Collection, elements: list[Element] | None = None, url: str = "http://x") -> Page:
    return Page("p", url, "site", "Window title", [800, 600], [800, 600], elements or [], collections=[collection])


def review_collection(rows: list[Row], columns: list[dict[str, str]] | None = None) -> Collection:
    return Collection(
        id="cards-1", kind="cards", label="Customer Reviews",
        columns=columns or [
            {"id": "title", "label": "Title"}, {"id": "rating", "label": "Rating"},
            {"id": "author", "label": "Author"}, {"id": "date", "label": "Date"},
            {"id": "content", "label": "Content"},
        ],
        rows=rows, coverage={"seen": len(rows), "total": None, "complete": False}, pager={"next": 41},
    )


def test_rows_are_atomic_and_coverage_is_printed():
    row = Row("review_1", cells=[
        cell("title", "Too small"), cell("rating", "1/5"), cell("author", "Catso"),
        cell("date", "4/20/23"), cell("content", "short"),
    ])
    view = render(page_with_collection(review_collection([row])), "reviews", 400)
    row_lines = [line for line in view.text.splitlines() if line.startswith("review_1|")]
    assert len(row_lines) == 1
    assert row_lines[0] == "review_1|Too small|1/5|Catso|4/20/23|short"
    assert "rows 1-1 of ? | next=41" in view.text


def test_column_dropping_drops_the_longest_free_text_column_first():
    columns = [
        {"id": "name", "label": "Name"}, {"id": "content", "label": "Content"},
        {"id": "description", "label": "Description"}, {"id": "details", "label": "Details"},
    ]
    rows = [Row(str(i), cells=[
        cell("name", f"n{i}"), cell("content", "c" * 180), cell("description", "d" * 80),
        cell("details", "x" * 120),
    ]) for i in range(6)]
    view = render(page_with_collection(review_collection(rows, columns)), "names", 180)
    assert "cols dropped: Content" in view.text
    assert "#key|Name|Description" in view.text
    assert "Content" not in view.text.split("#key", 1)[1].splitlines()[0]


def test_goal_matching_column_is_not_dropped():
    columns = [
        {"id": "name", "label": "Name"}, {"id": "content", "label": "Content"},
        {"id": "review", "label": "Review"}, {"id": "details", "label": "Details"},
    ]
    rows = [Row(str(i), cells=[
        cell("name", f"n{i}"), cell("content", "c" * 180), cell("review", "r" * 160),
        cell("details", "x" * 120),
    ]) for i in range(6)]
    view = render(page_with_collection(review_collection(rows, columns)), "show the review", 180)
    assert "cols dropped: Content" in view.text
    assert "Review" in view.text.splitlines()[3]


def test_budget_is_never_exceeded_and_omission_is_reported():
    rows = [Row(f"r{i}", cells=[cell("title", f"title {i}"), cell("rating", "5/5"), cell("author", "a"),
                                cell("date", "d"), cell("content", "x" * 130)]) for i in range(8)]
    for budget in (100, 150, 200, 400):
        view = render(page_with_collection(review_collection(rows)), "reviews", budget)
        assert view.tokens <= budget
        assert est_tokens(view.text) == view.tokens
    many = rows * 4
    assert "rows omitted" in render(page_with_collection(review_collection(many)), "reviews", 150).text


def test_one_oversize_row_is_truncated_not_split():
    row = Row("r1", cells=[cell("title", "t"), cell("rating", "5/5"), cell("content", "x" * 1000)])
    view = render(page_with_collection(review_collection([row])), "reviews", 120)
    row_lines = [line for line in view.text.splitlines() if line.startswith("r1|")]
    assert len(row_lines) == 1
    assert row_lines[0].endswith("…")
    assert "cells clipped: use read_rows C1" in view.text
    assert view.tokens <= 120


def test_elements_in_shown_rows_are_not_repeated_in_digest():
    row = Row("r1", cells=[cell("title", "In row", ref=10), cell("rating", "5/5")], actions=[11])
    elements = [
        Element(10, "text", "In row", "row context"),
        Element(11, "button", "Row action", "row context"),
        Element(12, "button", "Outside control", "elsewhere"),
    ]
    view = render(page_with_collection(review_collection([row]), elements), "outside", 400)
    digest = view.text.split("--- other controls ---", 1)[1]
    assert "Outside control" in digest
    assert "Row action" not in digest
    assert digest.count("In row") == 0


def test_compact_view_footer_names_existing_observe_root_not_inspect():
    elements = [Element(i, "button", f"button {i}", "ctx") for i in range(30)]
    page = Page("p", "http://x", "site", "Window title", [800, 600], [800, 600], elements, collections=[])
    view = render(page, "button", 300)
    assert "observe(view=full, root=<ref>) for detail" in view.text
    assert "inspect(id)" not in view.text


def test_ax_pages_use_app_window_header_and_render_collections_the_same_way():
    row = Row("r1", cells=[cell("title", "Native row"), cell("rating", "4/5")])
    page = page_with_collection(review_collection([row]), url="ax://TextEdit")
    view = render(page, "native", 300)
    assert view.text.startswith("app: site | window: Window title")
    assert "Native row" in view.text and "rows 1-1 of ?" in view.text


def test_selector_selects_high_scored_rows_but_keeps_page_order():
    rows = [Row(f"r{i}", cells=[cell("title", f"title {i}"), cell("rating", "5/5"),
                                cell("content", "x" * 140)]) for i in range(4)]
    scores = {"r1": 2.0, "r3": 5.0}

    def selector(_collection, row):
        return scores.get(row.key, 0.0) if row is not None else 1.0

    view = render(page_with_collection(review_collection(rows)), "titles", 160, selector=selector)
    keys = [line.split("|", 1)[0] for line in view.text.splitlines() if line.startswith("r")]
    assert keys == ["r1", "r3"]
    assert view.shown["cards-1"] == ["r1", "r3"]
    assert "rows 2-4 of ?" in view.text


def test_long_locator_is_clipped_to_a_tiny_budget():
    row = Row("r1", cells=[cell("title", "row")])
    page = page_with_collection(review_collection([row]), url="http://example.com/" + "x" * 200)
    view = render(page, "row", 60)
    assert view.tokens <= 60
    assert view.text.startswith("url: http://example.com/")
