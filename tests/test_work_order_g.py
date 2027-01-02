from __future__ import annotations

import pytest

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.query import run_query
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.errors import ServerError
from grounder_tool.server.refs import SurfaceState, commit_page, ref_for_element
from grounder_tool.server.safety import SafetyPolicy


class _DesktopAdapter:
    name = "uia"
    capabilities = {"click": True, "type": True, "key": True, "extract": True}
    capability_notes = {}

    def __init__(self, page):
        self.page = page
        self.dispatched = []

    def list_surfaces(self):
        return [{"id": "uia-fixture", "kind": "desktop.window", "title": self.page.title, "active": True}]

    def extract(self, _surface):
        return self.page

    def resolve(self, _surface, node_id):
        item = next((element for element in self.page.elements if element.node_id == node_id), None)
        return {"exists": item is not None, "enabled": True, "text": item.text if item else ""}

    def cached_action_available(self, *_args):
        return True

    def dispatch(self, surface, spec, node_id=None):
        self.dispatched.append((surface, dict(spec), node_id))
        return {"before": {}, "after": {}}

    def close(self):
        pass


def _page(elements, *, title="Fixture"):
    return Page("p", "uia://Fixture", "", title, [800, 600], [800, 600], elements, "en", [])


def _core(elements, *, title="Fixture"):
    adapter = _DesktopAdapter(_page(elements, title=title))
    core = GrounderCore(adapter)
    core._extract(core._state("uia-fixture"))
    return core, adapter


def test_g1_both_action_and_actions_merge_uia_and_keep_web_error_contract():
    from grounder_tool.server.mcp_app import build_mcp

    core, adapter = _core([Element(0, "button", "Go", node_id="n1", source="uia")])
    mcp, pool = build_mcp(core, profile="full")
    try:
        state = core._state("uia-fixture")
        ref = ref_for_element(state, state.page.elements[0])
        tool = mcp._tool_manager.get_tool("act").fn
        first = {"op": "click", "ref": ref}
        tool(action=first, actions=[first, {"op": "key", "chord": "RETURN"}])
        assert [item[1]["op"] for item in adapter.dispatched] == ["click", "key"]
        adapter.dispatched.clear()
        tool(action=first, actions=[{"op": "key", "chord": "RETURN"}, {"op": "key", "chord": "ESCAPE"}])
        assert [item[1]["op"] for item in adapter.dispatched] == ["click", "key", "key"]
        adapter.dispatched.clear()
        too_many = tool(action=first, actions=[{"op": "key", "chord": "RETURN"}] * 16)
        assert not adapter.dispatched
        assert "at most 16" in str(too_many)
        core._batch_read_adapter = lambda _actions: "web"
        web_error = tool(action=first, actions=[{"op": "key", "chord": "RETURN"}])
        assert '"detail":"pass either action or actions, not both"' in web_error
    finally:
        pool.shutdown(wait=True)
        core.close()


def test_g2_trailing_screenshot_carries_image_and_middle_read_is_rejected(monkeypatch):
    core, adapter = _core([Element(0, "button", "Go", node_id="n1", source="uia")])
    try:
        monkeypatch.setattr(core, "screenshot_image", lambda *_args, **_kwargs: (
            {"surface": "uia-fixture", "revision": 2, "kind": "screenshot", "data": {"view": "image"}},
            b"png", "image/png",
        ))
        state = core._state("uia-fixture")
        ref = ref_for_element(state, state.page.elements[0])
        out = core.act([{"op": "click", "ref": ref}, {"op": "screenshot"}])
        assert out["data"]["then"]["kind"] == "screenshot"
        assert out["_then_image_payload"] == {"data": b"png", "mime_type": "image/png"}
        from grounder_tool.server.mcp_app import build_mcp

        mcp, pool = build_mcp(core, profile="full")
        try:
            tool_result = mcp._tool_manager.get_tool("act").fn(action=[{"op": "click", "ref": ref}, {"op": "screenshot"}])
            assert tool_result[0].type == "text" and '"kind":"act"' in tool_result[0].text
            assert tool_result[-1].data == b"png"
            assert tool_result[-1]._mime_type == "image/png"
        finally:
            pool.shutdown(wait=True)
        assert "read steps (snapshot/find/screenshot/ocr) are allowed only as the last step of a batch" in core.act([
            {"op": "screenshot"}, {"op": "click", "ref": ref},
        ])["error"]["detail"]
        adapter.dispatched.clear()
        failed = core.act([{"op": "click", "ref": "u00:bad"}, {"op": "ocr"}])
        assert failed["data"]["then"] == {"skipped": "batch stopped"}
    finally:
        core.close()


def test_g3_trailing_snapshot_uses_opened_surface(monkeypatch):
    core, _adapter = _core([Element(0, "button", "Open", node_id="n1", source="uia")])
    try:
        state = core._state("uia-fixture")
        ref = ref_for_element(state, state.page.elements[0])
        seen = []
        monkeypatch.setattr(core, "snapshot", lambda **kwargs: seen.append(kwargs["surface"]) or {
            "surface": kwargs["surface"], "revision": 1, "kind": "snapshot", "data": {},
        })
        core.states["uia-new"] = SurfaceState("uia-new", "uia", "desktop.window")
        monkeypatch.setattr(core, "windows_opened_since", lambda *_args, **_kwargs: [
            {"surface": "uia-new", "title": "Save As", "active": True},
        ])
        result = core.act([{"op": "click", "ref": ref}, {"op": "snapshot"}])
        assert result["data"]["windows_opened"][0]["surface"] == "uia-new"
        assert seen == ["uia-new"]
    finally:
        core.close()


def test_g4b_non_dict_receipt_sentinels_are_ignored():
    from grounder_tool.server.receipts import compact_act_receipt

    compact = compact_act_receipt({
        "post_state": {"collections": 7, "controls": "unchanged", "navigation": "unchanged"},
        "then": "same", "record_diff": "unchanged", "field_receipts": "none", "form": "same",
    }, desktop=True)
    assert "handles" not in compact


def test_g4a_click_at_adapter_error_without_recovery_is_wrapped_safely(monkeypatch):
    from grounder_tool.server.adapter import AdapterError

    core, _adapter = _core([Element(0, "button", "Go", node_id="n1", source="uia")])
    core.safety_policy = SafetyPolicy(allow_desktop_click_at=True)
    try:
        state = core._state("uia-fixture")
        state.image_revision = 1
        state.revision = 1
        state.image_frame = {"scope": "window", "_action_image_coordinates": True}
        monkeypatch.setattr("grounder_tool.server.core.coordinate_target", lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AdapterError("invalid_bounds", "outside frame")
        ))
        with pytest.raises(ServerError, match="outside frame") as caught:
            core._validate_desktop_click_at(state, 1, {"op": "click_at", "x": 4, "y": 5})
        assert caught.value.recovery["action"] == "choose coordinates inside the captured viewport"
    finally:
        core.close()


def test_g5_key_aliases_are_case_insensitive():
    from grounder_tool.server.uia import uia_key_sequence

    assert uia_key_sequence("Return").endswith("{ENTER}")
    assert uia_key_sequence("Escape").endswith("{ESC}")
    assert uia_key_sequence("Del").endswith("{DELETE}")


@pytest.mark.parametrize("url", ["uia://Files", "https://example.test/files"])
def test_g6_text_prefix_suffix_filters_match_casefold_and_nulls_do_not_match(url):
    table = Collection("files", "list", "Files", columns=[{"id": "name", "label": "Name"}], rows=[
        Row("a", "source_id", [Cell("name", "Notes.TXT")]),
        Row("b", "source_id", [Cell("name", "draft.txt")]),
        Row("c", "source_id", [Cell("name", "", state={"null": True})]),
    ])
    page = Page("p", url, "", "Files", [800, 600], [800, 600], [], "en", [table])
    assert run_query(page, "files", where=[("name", "ends_with", ".txt")]).row_keys == ["a", "b"]
    assert run_query(page, "files", where=[("name", "starts_with", "DRAFT")]).row_keys == ["b"]
    from grounder_tool.server.inputs import normalize_where_with_notes

    normalized, _notes = normalize_where_with_notes({"name": {"ends_with": ".txt"}})
    assert normalized == [{"column": "name", "op": "ends_with", "value": ".txt"}]
    from grounder_tool.server.sql_translate import _where_sql

    assert 'LOWER("name") LIKE LOWER(\'%.txt\')' in _where_sql(("name", "ends_with", ".txt"), table, {"name": "name"})


def test_g7_name_box_survives_small_budget_and_grid_example_routes_through_it():
    elements = [
        Element(0, "textbox", "Untitled 1 - LibreOffice Spreadsheets", node_id="grid", source="uia"),
        Element(1, "combobox", "Name Box", node_id="namebox", value="A1", source="uia"),
        Element(2, "edit", "Input line", node_id="formula", value="", source="uia"),
        *[Element(i + 3, "button", f"Toolbar {i}", node_id=f"b{i}", source="uia") for i in range(80)],
    ]
    core, adapter = _core(elements, title="Untitled 1 - LibreOffice Spreadsheets")
    try:
        snap = core.snapshot("uia-fixture", budget=1000)
        controls = snap["data"].get("other_controls", [])
        name_box = next(item for item in controls if item.get("label") == "Name Box")
        assert name_box["ref"]
        full = core.snapshot("uia-fixture", budget=1000)["data"]["other_controls"]
        grid = next(item for item in full if item.get("label") == "Untitled 1 - LibreOffice Spreadsheets")
        assert grid["example"] == [
            {"op": "type", "ref": name_box["ref"], "text": "A1", "submit": True},
            {"op": "type", "text": "first value\nsecond value\n"},
        ]
        state = core._state("uia-fixture")
        grid_ref = ref_for_element(state, state.page.elements[0])
        denied = core.act({"op": "click", "ref": grid_ref})
        assert denied["error"]["code"] == "not_applied"
        assert denied["error"]["recovery"]["next_call"]["arguments"]["action"]["ref"] == name_box["ref"]
        assert adapter.dispatched == []
        post = core._base_action_receipt if hasattr(core, "_base_action_receipt") else None
        from grounder_tool.server.snapshot import compact_post_state

        post_state = compact_post_state(state, state.page, max_controls=1)
        assert any(control.get("label") == "Name Box" for control in post_state.get("controls", []))
    finally:
        core.close()


def test_g7_cell_readback_is_not_requested_without_formula_control(monkeypatch):
    core, _adapter = _core([Element(0, "combobox", "Name Box", node_id="namebox", source="uia")])
    try:
        seen = []
        monkeypatch.setattr(core, "_focused_control_readback", lambda _page, **kwargs: seen.append(kwargs["include_cell"]) or {
            "role": "window", "value_unavailable": True,
        })
        data = {}
        core._add_focus_readback(data, core._state("uia-fixture").page, {"op": "type", "text": "A1"})
        assert seen == [False]
        assert "cell" not in data.get("readback", {})
    finally:
        core.close()


def test_g8_old_frame_is_accepted_only_when_window_bounds_are_unchanged(monkeypatch):
    core, adapter = _core([Element(0, "button", "Go", node_id="n1", source="uia")])
    core.safety_policy = SafetyPolicy(allow_desktop_click_at=True)
    try:
        state = core._state("uia-fixture")
        state.revision = 2
        state.image_revision = 1
        state.image_frame = {
            "scope": "window", "_action_image_coordinates": True, "_action_image_size": [800, 600],
            "_action_image_scale": [1, 1], "window_bounds": [10, 20, 800, 600], "window_id": 9, "pid": 5,
        }
        core._dispatch_with_failure_accounting(state, adapter, {"op": "click"}, "n1", None)
        assert state.image_frame["window_bounds"] == [10, 20, 800, 600]
        adapter.screenshot_frame_unchanged = lambda _surface, _frame: True
        monkeypatch.setattr("grounder_tool.server.core.coordinate_target", lambda spec: {**spec, "x": 1})
        core._validate_desktop_click_at(state, 2, {"op": "click_at", "x": 5, "y": 5})
        # The pixel frame survives the click; the next dispatch revokes the revision so the following
        # click_at revalidates the window geometry again.
        assert state.image_frame is not None
        core._dispatch_with_failure_accounting(state, adapter, {"op": "click_at"}, None, None)
        assert state.image_revision is None and state.image_frame is not None
        core._validate_desktop_click_at(state, 2, {"op": "click_at", "x": 6, "y": 6})

        state.image_revision = 1
        state.image_frame = {
            "scope": "window", "_action_image_coordinates": True, "_action_image_size": [800, 600],
            "_action_image_scale": [1, 1], "window_bounds": [10, 20, 800, 600], "window_id": 9, "pid": 5,
        }
        adapter.screenshot_frame_unchanged = lambda _surface, _frame: False
        with pytest.raises(ServerError, match="requires a current screenshot coordinate frame"):
            core._validate_desktop_click_at(state, 2, {"op": "click_at", "x": 5, "y": 5})
    finally:
        core.close()


def test_g2_trailing_ocr_is_rendered_under_then_and_single_read_only_action_works(monkeypatch):
    core, _adapter = _core([Element(0, "button", "Go", node_id="n1", source="uia")])
    try:
        monkeypatch.setattr(core, "ocr", lambda surface=None, ref=None: {
            "surface": surface, "revision": 1, "kind": "ocr", "data": {"lines": [{"text": "Save", "center": [2, 3]}]},
        })
        state = core._state("uia-fixture")
        ref = ref_for_element(state, state.page.elements[0])
        out = core.act([{"op": "click", "ref": ref}, {"op": "ocr"}])
        assert out["data"]["then"]["kind"] == "ocr"
        assert out["data"]["then"]["data"]["lines"][0]["text"] == "Save"
        from grounder_tool.server.uia_text_blocks import compact_uia_text_blocks

        _compact, block = compact_uia_text_blocks(out)
        assert block and 'then.lines:\n"Save" @2,3' in block
        single = core.act({"op": "ocr"})
        assert single["data"]["then"]["kind"] == "ocr"
    finally:
        core.close()
