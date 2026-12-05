from __future__ import annotations

import json
from pathlib import Path

from grounder.extract import ax
from grounder.records import Page

FIXTURES = Path(__file__).parent / "fixtures" / "ax"


def load(name: str) -> tuple[dict, Page]:
    raw = json.loads((FIXTURES / name).read_text())
    return raw, ax.page_from_dump(raw, f"ax-{name}", "fixture")


def test_table_headers_keep_rows_cells_refs_and_numeric_values_together():
    _, page = load("table_headers.json")
    collection = page.collections[0]
    assert [c["label"] for c in collection.columns] == ["Name", "Size"]
    first, second = collection.rows
    assert first.key == "file-1" and first.key_quality == "source_id"
    assert [c.text for c in first.cells] == ["alpha.txt", "2 MB"]
    assert first.cells[1].value == 2 and first.cells[1].unit == "MB"
    assert first.cells[0].ref == 0 and first.cells[1].ref == 1 and first.actions == [0, 1]
    assert second.cells[0].text == "beta.txt"
    assert collection.coverage == {"seen": 2, "total": 2, "complete": True}


def test_outline_records_depth_parent_and_collapsed_rows_as_unvisited():
    _, page = load("outline_collapsed.json")
    rows = {row.key: row for row in page.collections[0].rows}
    assert rows["child"].depth == 1 and rows["child"].parent_key == "root-open"
    assert rows["root-closed"].expanded is False and rows["root-closed"].unvisited == 2
    assert page.collections[0].coverage["complete"] is False
    assert page.collections[0].coverage["collapsed_rows"] == 1


def test_list_selected_row_is_kept_on_the_row_and_flat_element():
    _, page = load("list_selected.json")
    rows = page.collections[0].rows
    assert [row.selected for row in rows] == [False, True]
    assert rows[1].cells[0].ref == 0 and rows[1].actions == [0]
    assert page.elements[0].selected is True


def test_secure_text_field_never_emits_value():
    raw, page = load("secure_field.json")
    assert "value" not in raw["elements"][0]
    assert page.elements[0].value is None
    assert page.elements[0].text == "Password"


def test_mixed_checkbox_tri_state_survives_validation():
    _, page = load("mixed_checkbox.json")
    assert page.elements[0].checked == "mixed"


def test_radio_group_membership_and_checked_state_survive_validation():
    _, page = load("radio_group.json")
    assert [(e.text, e.checked, e.group) for e in page.elements] == [
        ("1 star", False, "rating"),
        ("4 stars", True, "rating"),
    ]
    assert page.elements[1].selected is True


def test_mac_collections_roundtrip_through_page_json():
    _, page = load("outline_collapsed.json")
    assert Page.from_dict(page.to_dict()) == page
