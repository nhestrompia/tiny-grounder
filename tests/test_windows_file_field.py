from __future__ import annotations

from itertools import permutations

import pytest

from grounder.extract.uia import CONTROL_ROLES, page_from_tree
from grounder.records import Element, Page
from grounder_tool.server.desktop_file_panel import (
    windows_file_dialog_field,
    windows_file_dialog_next_call,
)
from grounder_tool.server.refs import SurfaceState, commit_page, ref_for_element


def dialog(*fields: Element) -> Page:
    return Page("save", "uia://dialog", "windows", "Save As", [800, 600], [800, 600], [
        *fields,
        Element(90, "button", "Save", node_id="save"),
        Element(91, "button", "Cancel", node_id="cancel"),
    ])


def aliases() -> tuple[Element, Element, Element]:
    return (
        Element(0, "combobox", "File name:", node_id="combo", abs_box=[20, 400, 500, 30]),
        Element(1, "textbox", "File name:", context="Save As · File name:",
                node_id="edit", abs_box=[22, 402, 470, 26]),
        Element(2, "text", "File name:", node_id="label"),
    )


def test_nested_edit_wins_in_every_element_order():
    fields = aliases()
    for order in permutations(fields):
        page = dialog(*order)
        field, commit = windows_file_dialog_field(page)
        assert field is fields[1]
        assert commit.node_id == "save"


def test_real_tree_exposes_combo_edit_label_and_recommends_edit_ref():
    page = page_from_tree({
        "control_type": "Window", "name": "Save As", "rect": [0, 0, 800, 600],
        "children": [
            {"control_type": "ComboBox", "name": "File name:", "automation_id": "combo",
             "rect": [20, 400, 500, 30], "children": [
                 {"control_type": "Edit", "name": "File name:", "automation_id": "edit",
                  "rect": [22, 402, 470, 26]},
             ]},
            {"control_type": "Text", "name": "File name:"},
            {"control_type": "Button", "name": "Save", "automation_id": "save"},
            {"control_type": "Button", "name": "Cancel", "automation_id": "cancel"},
        ],
    })
    state = SurfaceState("uia-save", adapter="uia", kind="desktop.window")
    commit_page(state, page)
    field, _ = windows_file_dialog_field(page)
    assert field.node_id == "uia-edit"
    result = windows_file_dialog_next_call(state, page, r"Save as C:\Documents\report.txt")
    assert result["arguments"]["actions"] == [
        {"op": "replace_text", "ref": ref_for_element(state, field),
         "text": r"C:\Documents\report.txt", "replace": True},
        {"op": "key", "chord": "ENTER"},
    ]


@pytest.mark.parametrize("label", ["File name:", "Filename", "&File name:", "  FILE NAME : "])
@pytest.mark.parametrize("role", ["textbox", "combobox"])
def test_single_safe_field_remains_supported(role, label):
    field = Element(0, role, label, node_id="filename")
    assert windows_file_dialog_field(dialog(field))[0] is field


@pytest.mark.parametrize("role", ["text", "searchbox", "button"])
def test_noneditable_or_search_roles_are_not_filename_fields(role):
    assert windows_file_dialog_field(dialog(Element(0, role, "File name:"))) is None


@pytest.mark.parametrize("label", ["File name search", "Filename filter", "Search file name", "File names"])
def test_related_labels_do_not_establish_a_filename_field(label):
    assert windows_file_dialog_field(dialog(Element(0, "textbox", label))) is None


@pytest.mark.parametrize("control", [kind for kind, role in CONTROL_ROLES.items()
                                     if role in {"textbox", "searchbox", "combobox"}])
def test_exposed_readonly_state_is_excluded(control):
    from grounder_tool.server.control_ops import semantic_operations
    from grounder_tool.server.find_text import find_text_data

    page = page_from_tree({
        "control_type": "Window", "name": "Save As", "rect": [0, 0, 800, 600],
        "children": [
            {"control_type": control, "name": "File name:", "patterns": {"Value": {"readonly": True}}},
            {"control_type": "Button", "name": "Save"},
            {"control_type": "Button", "name": "Cancel"},
        ],
    })
    assert page.elements[0].readonly
    assert "type" not in semantic_operations(page.elements[0])
    state = SurfaceState("uia-save", "uia", "desktop.window")
    commit_page(state, page)
    match = find_text_data(state, page, "File name", 3)["matches"][0]
    assert match["readonly"] and match["call"]["arguments"]["action"]["op"] != "type"
    assert windows_file_dialog_field(page) is None


@pytest.mark.parametrize("role", ["textbox", "combobox"])
def test_disabled_fields_are_excluded(role):
    assert windows_file_dialog_field(dialog(Element(0, role, "File name:", enabled=False))) is None


def test_disabled_duplicate_does_not_hide_the_safe_field():
    field = Element(0, "textbox", "File name:")
    duplicate = Element(1, "textbox", "File name:", enabled=False)
    assert windows_file_dialog_field(dialog(duplicate, field))[0] is field


@pytest.mark.parametrize("tag", ["search", "searchbox"])
def test_search_tag_is_excluded(tag):
    assert windows_file_dialog_field(dialog(Element(0, "textbox", "File name:", tag=tag))) is None


@pytest.mark.parametrize("roles", [("textbox", "textbox"), ("combobox", "combobox"), ("combobox", "textbox")])
def test_independent_filename_candidates_are_ambiguous_in_every_order(roles):
    fields = [Element(index, role, "File name:", node_id=str(index)) for index, role in enumerate(roles)]
    for order in permutations(fields):
        assert windows_file_dialog_field(dialog(*order)) is None


@pytest.mark.parametrize("missing", ["context", "bounds", "outside"])
def test_both_ancestor_context_and_containment_are_required(missing):
    combo, edit, label = aliases()
    if missing == "context":
        edit.context = "Other field"
    elif missing == "bounds":
        edit.abs_box = [0, 0, 0, 0]
    else:
        edit.abs_box = [600, 402, 100, 26]
    assert windows_file_dialog_field(dialog(combo, edit, label)) is None


def test_independent_candidate_prevents_using_a_proven_alias_pair():
    combo, edit, label = aliases()
    independent = Element(3, "combobox", "File name:", abs_box=[600, 400, 100, 30])
    assert windows_file_dialog_field(dialog(combo, edit, label, independent)) is None


def test_multiple_nested_edits_are_ambiguous():
    combo, edit, label = aliases()
    other = Element(3, "textbox", "File name:", context=edit.context, abs_box=edit.abs_box.copy())
    assert windows_file_dialog_field(dialog(combo, edit, label, other)) is None


@pytest.mark.parametrize("name", ["", "report.txt"])
def test_nested_edit_can_inherit_filename_identity(name):
    combo, edit, label = aliases()
    edit.text = name
    assert windows_file_dialog_field(dialog(combo, edit, label))[0] is edit


def test_search_edit_does_not_inherit_filename_identity():
    combo, edit, label = aliases()
    edit.text = "Search files"
    assert windows_file_dialog_field(dialog(combo, edit, label))[0] is combo


@pytest.mark.parametrize("button", ["save", "cancel"])
def test_enabled_commit_and_cancel_are_required(button):
    page = dialog(Element(0, "textbox", "File name:"))
    next(element for element in page.elements if element.node_id == button).enabled = False
    assert windows_file_dialog_field(page) is None


def test_non_windows_page_is_rejected():
    page = dialog(Element(0, "textbox", "File name:"))
    page.url = "ax://dialog"
    assert windows_file_dialog_field(page) is None


def test_missing_goal_path_still_offers_an_editable_field_template():
    page = dialog(*aliases())
    state = SurfaceState("uia-save", adapter="uia", kind="desktop.window")
    commit_page(state, page)
    result = windows_file_dialog_next_call(state, page, "Save the document")
    action = result["arguments"]["actions"][0]
    assert action["ref"] == ref_for_element(state, page.elements[1])
    assert "from the goal" in action["text"]


def test_ambiguous_fields_produce_no_recommendation():
    page = dialog(Element(0, "textbox", "File name:"), Element(1, "textbox", "File name:"))
    state = SurfaceState("uia-save", adapter="uia", kind="desktop.window")
    commit_page(state, page)
    assert windows_file_dialog_next_call(state, page, r"Save as C:\Documents\report.txt") is None


@pytest.mark.parametrize("role", ["textbox", "combobox", "searchbox"])
@pytest.mark.parametrize("focused", [False, True])
def test_readonly_row_receipt_never_invites_typing_or_committing(role, focused):
    from grounder_tool.server.receipts import (
        desktop_element_state, desktop_inline_creation_batch, desktop_inline_commit_batch,
        desktop_created_row_batch, desktop_inline_detail_actions,
    )
    field = Element(0, role, "Title", node_id="title", selected=True, focused=focused,
                    collection_row=True, readonly=True)
    page = dialog(field)
    state = SurfaceState("uia-save", "uia", "desktop.window")
    commit_page(state, page)
    item = desktop_element_state(state, field, page=page)
    assert item["readonly"] and item["selected"]
    assert "type" not in item.get("operations", [])
    assert not {"example", "input_hint", "finish_example", "editing"}.intersection(item)
    assert desktop_inline_creation_batch(state, page) is None
    diff = {"entries": [{"row_count": {"before": 0, "after": 1}}]}
    assert desktop_created_row_batch(state, page, diff) is None
    assert desktop_inline_detail_actions(state, page, page.elements[-1]) == []
    field.value = "existing"
    assert desktop_inline_commit_batch(page) is None


def test_readonly_cell_label_is_not_an_editable_name_box():
    from grounder_tool.server.snapshot import snapshot_data

    field = Element(0, "textbox", "A1", node_id="title", readonly=True)
    page = dialog(field)
    state = SurfaceState("uia-save", "uia", "desktop.window")
    commit_page(state, page)
    control = next(c for c in snapshot_data(state, page)["other_controls"] if c.get("label") == "A1")
    assert control["readonly"]
    assert "example" not in control
    assert "hint" not in control
