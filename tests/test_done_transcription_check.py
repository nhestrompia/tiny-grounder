"""One-time done(check=true) confirmation for transcribing the displayed collection."""

from __future__ import annotations

from grounder.records import Cell, Collection, Page, Row
from grounder_tool.server.done_check import PAGE_TRANSCRIPTION_MESSAGE
from tests.test_done_check import core_for, products_page


def rows_page(count: int) -> Page:
    rows = [Row(f"r{index}", cells=[Cell("name", f"Item {index}")]) for index in range(count)]
    collection = Collection(
        "items", "table", "Items", [{"id": "name", "label": "Name"}], rows,
        {"seen": count, "total": count, "complete": True},
    )
    return Page("p", "http://x/items", "x", "Items", [800, 600], [800, 600], [], collections=[collection])


def test_check_true_blocks_page_transcription_once_with_exact_neutral_message():
    core = core_for(products_page())
    answer = {"status": "ok", "data": ["Alpha", "Bob"]}
    try:
        first = core.done({"answered": answer}, check=True)
        assert first["data"]["acknowledged"] is False
        assert first["data"]["message"] == PAGE_TRANSCRIPTION_MESSAGE
        assert first["data"]["check"]["issues"][0]["kind"] == "page_transcription"
        assert first["data"]["check"]["issues"][0]["detail"] == PAGE_TRANSCRIPTION_MESSAGE
        assert core.done_result is None

        second = core.done({"answered": answer}, check=True)
        assert second["data"]["acknowledged"] is True
        assert core.done_result == {"type": "answered", "value": answer}
    finally:
        core.close()


def test_nested_response_object_data_list_also_triggers():
    core = core_for(products_page())
    answer = {"response": {"data": [
        {"name": "Alpha", "price": "$10.00"},
        {"name": "Bob", "price": "$20.00"},
    ]}}
    try:
        out = core.done({"answered": answer}, check=True)
        assert out["data"]["acknowledged"] is False
        assert out["data"]["message"] == PAGE_TRANSCRIPTION_MESSAGE
    finally:
        core.close()


def test_no_trigger_without_check_or_without_data_list():
    answer = {"data": ["Alpha", "Bob"]}
    core = core_for(products_page())
    try:
        out = core.done({"answered": answer}, check=False)
        assert out["data"]["acknowledged"] is True
        assert "message" not in out["data"]
    finally:
        core.close()

    core = core_for(products_page())
    try:
        out = core.done({"answered": ["Alpha", "Bob"]}, check=True)
        assert out["data"]["acknowledged"] is True
        assert "message" not in out["data"]
    finally:
        core.close()


def test_no_trigger_when_answer_is_only_a_subset_of_rows():
    core = core_for(products_page())
    try:
        out = core.done({"answered": {"data": ["Alpha"]}}, check=True)
        assert out["data"]["acknowledged"] is True
        assert "message" not in out["data"]
    finally:
        core.close()


def test_no_trigger_when_collection_has_more_than_about_25_rows():
    page = rows_page(26)
    core = core_for(page)
    try:
        out = core.done({"answered": {"data": [f"Item {index}" for index in range(26)]}}, check=True)
        assert out["data"]["acknowledged"] is True
        assert "message" not in out["data"]
    finally:
        core.close()


def test_nearly_all_values_and_rows_can_trigger():
    page = rows_page(5)
    core = core_for(page)
    try:
        out = core.done({"answered": {"data": ["Item 0", "Item 1", "Item 2", "Item 3", "Item 4 extra"]}}, check=True)
        assert out["data"]["acknowledged"] is False
        assert out["data"]["message"] == PAGE_TRANSCRIPTION_MESSAGE
    finally:
        core.close()


def test_page_transcription_issue_has_no_steering_next_call():
    core = core_for(products_page())
    answer = {"status": "ok", "data": ["Alpha", "Bob"]}
    try:
        out = core.done({"answered": answer}, check=True)
        issue = out["data"]["check"]["issues"][0]
        assert issue["kind"] == "page_transcription"
        assert "next_call" not in issue
    finally:
        core.close()


def test_single_data_item_does_not_trigger_when_multiple_rows_are_visible():
    core = core_for(rows_page(3))
    try:
        out = core.done({"answered": {"data": ["Item 1"]}}, check=True)
        assert out["data"]["acknowledged"] is True
        assert "message" not in out["data"]
    finally:
        core.close()
