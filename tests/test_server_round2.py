from __future__ import annotations

import json
import pytest

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.completion import normalise_done, validate_schema_value
from grounder_tool.server.desktop import enforce_desktop_safety
from grounder_tool.server.diff import diff_pages
from grounder_tool.server.errors import ServerError
from grounder_tool.server.safety import CreatedDocumentRegistry, SafetyPolicy
from grounder_tool.server.traverse import CursorStore


def test_cursor_store_expires_entries():
    now = [100.0]
    store = CursorStore(max_size=2, ttl_seconds=10, clock=lambda: now[0])
    token = store.put({"canonical": "q", "surface": "s"})
    now[0] = 111.0
    with pytest.raises(ServerError, match="unknown, expired"):
        store.get(token, canonical="q", surface="s")


def test_cursor_store_evicts_oldest_after_pruning_expired_entries():
    now = [100.0]
    store = CursorStore(max_size=2, ttl_seconds=10, clock=lambda: now[0])
    expired = store.put({"canonical": "old", "surface": "s"})
    now[0] = 105.0
    first = store.put({"canonical": "first", "surface": "s"})
    now[0] = 111.0
    second = store.put({"canonical": "second", "surface": "s"})
    assert store.get(first, canonical="first", surface="s")["canonical"] == "first"
    assert store.get(second, canonical="second", surface="s")["canonical"] == "second"
    with pytest.raises(ServerError):
        store.get(expired, canonical="old", surface="s")


def test_cursor_store_evicts_oldest_live_entry_when_full():
    now = [100.0]
    store = CursorStore(max_size=2, ttl_seconds=50, clock=lambda: now[0])
    oldest = store.put({"canonical": "oldest", "surface": "s"})
    now[0] = 101.0
    middle = store.put({"canonical": "middle", "surface": "s"})
    newest = store.put({"canonical": "newest", "surface": "s"})
    with pytest.raises(ServerError):
        store.get(oldest, canonical="oldest", surface="s")
    assert store.get(middle, canonical="middle", surface="s")["canonical"] == "middle"
    assert store.get(newest, canonical="newest", surface="s")["canonical"] == "newest"


def test_cursor_store_rejects_query_and_surface_binding_mismatch():
    store = CursorStore(clock=lambda: 1.0)
    token = store.put({"canonical": "q", "surface": "s"})
    with pytest.raises(ServerError):
        store.get(token, canonical="other", surface="s")
    with pytest.raises(ServerError):
        store.get(token, canonical="q", surface="other")


def page_with_elements(count: int, *, prefix: str, title: str = "before", url: str = "http://x/1") -> Page:
    return Page(
        "p", url, "test", title, [800, 600], [800, 600],
        [Element(index, "button", f"{prefix}{index}", node_id=f"{prefix}{index}") for index in range(count)],
    )


def test_diff_prioritises_url_dialog_and_state_over_churn_cap():
    before = page_with_elements(50, prefix="n")
    after_elements = [
        Element(index, "button", f"churned{index}", node_id=f"n{index}")
        for index in range(50)
    ]
    after_elements[3].checked = True
    before_page = Page("p", "http://x/1", "test", "Before", [800, 600], [800, 600], before.elements)
    after_page = Page("p", "http://x/2", "test", "After", [800, 600], [800, 600], after_elements)
    diff = diff_pages(
        before_page,
        after_page,
        cap=40,
        before_meta={"url": "http://x/1", "title": "Before", "dialog_count": 0, "dialog_text": ""},
        after_meta={"url": "http://x/2", "title": "After", "dialog_count": 1, "dialog_text": "Confirm"},
    )
    kinds = [entry["type"] for entry in diff["entries"][:4]]
    assert kinds[:3] == ["page_url_changed", "page_title_changed", "dialog_changed"]
    assert "element_changed" in kinds[:4]
    assert diff["truncated"] is True
    assert diff["counts"]["elements_changed"] == 50


def test_diff_collapses_page_replacement_into_one_high_signal_entry():
    before = page_with_elements(20, prefix="old", title="Old", url="http://x/1")
    after = page_with_elements(20, prefix="new", title="New", url="http://x/2")
    diff = diff_pages(before, after)
    replacement = [entry for entry in diff["entries"] if entry["type"] == "page_replaced"]
    assert len(replacement) == 1
    assert replacement[0]["title"] == "New"
    assert replacement[0]["url"] == "http://x/2"
    assert replacement[0]["counts"]["elements_added"] == 20
    assert not any(entry["type"] == "element_removed" for entry in diff["entries"])


def row(key: str, quality: str, text: str) -> Row:
    return Row(key, key_quality=quality, cells=[Cell("name", text)])


def test_collection_row_diff_is_keyed_by_quality_and_key():
    def fixture(first_quality: str, second_quality: str) -> tuple[Page, Page]:
        def make(quality: str, text: str) -> Page:
            collection = Collection("c", "table", rows=[row("row-0", quality, text)])
            return Page("p", "http://x", "test", "t", [800, 600], [800, 600], [], collections=[collection])
        return make(first_quality, "alpha"), make(second_quality, "beta")

    before, after = fixture("source_id", "position")
    diff = diff_pages(before, after)
    entry = next(item for item in diff["entries"] if item.get("collection") == "c")
    assert entry["added_rows"] == [{"key_quality": "position", "key": "row-0"}]
    assert entry["removed_rows"] == [{"key_quality": "source_id", "key": "row-0"}]
    assert entry["changed_rows"] == []

    before, after = fixture("position", "position")
    diff = diff_pages(before, after)
    entry = next(item for item in diff["entries"] if item.get("collection") == "c")
    assert entry["changed_rows"][0]["key_quality"] == "position"
    assert entry["changed_rows"][0]["row_key"] == "row-0"


@pytest.mark.parametrize(
    ("value", "schema", "expected", "corrected"),
    [
        ("9", {"type": "integer"}, 9, True),
        ("2.0", {"type": "number"}, 2, True),
        ("true", {"type": "boolean"}, True, True),
        ("  label  ", {"type": "string"}, "label", True),
        (7.0, {"type": "integer"}, 7, True),
        ([1, 2, 3], {"type": "array", "maxItems": 2, "items": {"type": "integer"}}, [1, 2], True),
    ],
)
def test_schema_validation_table_driven_safe_corrections(value, schema, expected, corrected):
    fixed, errors, changed = validate_schema_value(value, schema)
    assert fixed == expected
    assert changed is corrected
    assert errors == []


@pytest.mark.parametrize("value", ["NaN", "inf", float("nan"), float("inf")])
def test_schema_validation_rejects_nonfinite_numbers(value):
    _fixed, errors, _changed = validate_schema_value(value, {"type": "number"})
    assert errors


def test_done_normalisation_rejects_multiple_terminal_tags():
    with pytest.raises(ServerError):
        normalise_done({"answered": 1, "blocked": "ambiguous"})


def test_done_normalisation_accepts_json_encoded_and_double_encoded_results():
    value = {"name": '16" "quoted" sheet', "count": 2}
    encoded = json.dumps({"answered": value}, ensure_ascii=False)
    assert normalise_done(encoded)["value"] == value
    assert normalise_done(json.dumps(encoded))["value"] == value
    assert normalise_done({"answered": json.dumps(value, ensure_ascii=False)})["value"] == value
    encoded_scalar = json.dumps('16" sheet')
    assert normalise_done({"answered": encoded_scalar})["value"] == encoded_scalar
    encoded_list = json.dumps(["Alpha", "Beta"])
    assert normalise_done({"answered": encoded_list})["value"] == encoded_list


def test_done_normalisation_leaves_quoted_plain_strings_unchanged():
    value = '16" sheet with "quoted" words'
    assert normalise_done({"answered": value})["value"] == value


def test_safety_policy_reports_rule_id_and_can_relax_one_desktop_rule():
    element = Element(1, "button", "Format", node_id="n1")
    with pytest.raises(AdapterError) as err:
        enforce_desktop_safety(element, {"op": "click"}, SafetyPolicy.default(), app="Fixture")
    assert err.value.code == "risky_action"
    assert "rule_id=desktop.blocked.format" in str(err.value)

    relaxed = SafetyPolicy(app_disabled={"fixtureapp": frozenset({"desktop.blocked.format"})})
    enforce_desktop_safety(element, {"op": "click"}, relaxed, app="FixtureApp")


def test_created_document_discard_is_explicitly_scoped_to_adapter_owned_document():
    registry = CreatedDocumentRegistry()
    registry.register("FixtureApp", "Untitled")
    element = Element(1, "button", "Delete", node_id="n1")
    enforce_desktop_safety(
        element,
        {"op": "click", "discard_created_document": True},
        SafetyPolicy.default(),
        app="FixtureApp",
        window_title="Untitled",
        created_documents=registry,
    )
    with pytest.raises(AdapterError) as err:
        enforce_desktop_safety(
            element,
            {"op": "click"},
            SafetyPolicy.default(),
            app="FixtureApp",
            window_title="Untitled",
            created_documents=registry,
        )
    assert "rule_id=shared.blocked.delete" in str(err.value)
    with pytest.raises(AdapterError):
        enforce_desktop_safety(
            element,
            {"op": "click", "discard_created_document": True},
            SafetyPolicy.default(),
            app="FixtureApp",
            window_title="User document",
            created_documents=registry,
        )


def test_safety_policy_from_dict_extends_rules():
    policy = SafetyPolicy.from_dict({
        "additional_rules": [{"id": "web.custom.launch", "pattern": "launch", "surfaces": ["web"]}],
    })
    rule = policy.match("Launch now", surface_kind="web")
    assert rule is not None and rule.id == "web.custom.launch"
    assert policy.match("Launch now", surface_kind="desktop") is None
