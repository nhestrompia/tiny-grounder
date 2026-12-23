from __future__ import annotations

from typing import ClassVar

import pytest

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.actions import normalise_action
from grounder_tool.server.adapter import AdapterError, DesktopAdapter
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.errors import ServerError
from grounder_tool.server import compat_v1
from grounder_tool.server.navigation import DestinationNavigator
from grounder_tool.server.refs import SurfaceState, same_element_identity
from grounder_tool.server.safety import SafetyPolicy


class ActionAdapter:
    name = "actions"
    capabilities: ClassVar[dict[str, bool]] = {"extract": True, "click": True, "type": True, "key": True, "scroll": True}
    capability_notes: ClassVar[dict[str, str]] = {}

    def __init__(self, before: Page, after: Page, *, fail_extract_after_dispatch: bool = False) -> None:
        self.pages = [before, after]
        self.index = 0
        self.fail_extract_after_dispatch = fail_extract_after_dispatch
        self.extract_count = 0
        self.dispatch_count = 0
        self.dispatched = []

    def list_surfaces(self):
        return [{"id": "s-1", "kind": "test", "title": "Actions", "active": True}]

    def supported_operations(self):
        return sorted(k for k, v in self.capabilities.items() if v)

    def open(self, target, disposition="current"):
        return "s-1"

    def extract(self, surface):
        self.extract_count += 1
        if self.fail_extract_after_dispatch and self.dispatch_count:
            raise AdapterError("browser_error", "Cannot read properties of null (reading 'scrollWidth')")
        return self.pages[self.index]

    def body_text(self, surface):
        return ""

    def screenshot(self, surface):
        raise AssertionError("not used")

    def resolve(self, surface, node_id):
        return {"enabled": True, "modal_owner": True, "visible": True, "selected": node_id == "tab"}

    def dispatch(self, surface, action, node_id=None):
        self.dispatch_count += 1
        self.dispatched.append(dict(action))
        self.index = 1
        return {"before": {}, "after": {}}

    def close(self):
        pass


def action_page(*, selected: bool = False, reviews: bool = False) -> Page:
    button = Element(0, "button", "Save draft", node_id="n1", source="dom")
    tab = Element(1, "tab", "Reviews", node_id="tab", source="dom", selected=selected)
    collections = []
    if reviews:
        collections.append(Collection(
            id="cards-1",
            kind="cards",
            label="Reviews",
            columns=[{"id": "author", "label": "Author"}],
            rows=[Row("review-1", key_quality="source_id", cells=[Cell("author", "A. Baker")])],
            coverage={"seen": 1, "total": 1, "complete": True, "state": "loaded"},
        ))
    return Page("p", "http://example.test/same", "test", "Same title", [800, 600], [800, 600], [button, tab], collections=collections)


def core_and_ref(adapter: ActionAdapter) -> tuple[GrounderCore, str, int]:
    core = GrounderCore(adapter)
    observed = core.observe("s-1")
    assert "error" not in observed, observed
    revision = observed["revision"]
    return core, f"s-1:r{revision}:n1", revision


def seed_image_authority(state: SurfaceState) -> None:
    state.image_revision = state.revision
    state.image_frame = {"scope": "window", "viewport": [100, 100]}


def test_destination_navigation_dispatch_clears_coordinate_authority():
    adapter = ActionAdapter(action_page(), action_page())
    core, _ref, _revision = core_and_ref(adapter)
    state = core.states["s-1"]
    seed_image_authority(state)
    navigator = DestinationNavigator(
        extract=lambda current: current.page,
        adapter_for=lambda current: adapter,
        safety_policy=SafetyPolicy.default(),
        allowed_schemes={"http", "https"},
    )
    navigator._dispatch_action(state, {"op": "click"}, "n1")
    assert adapter.dispatch_count == 1
    assert state.image_revision is None and state.image_frame is None
    core.close()


def test_event_settled_adapter_reuses_single_post_dispatch_extraction():
    adapter = ActionAdapter(action_page(), action_page(selected=True, reviews=True))
    adapter.settled_after_dispatch = True
    core, _ref, _revision = core_and_ref(adapter)
    state = core.states["s-1"]
    adapter.index = 1
    navigator = DestinationNavigator(
        extract=lambda current: core._extract(current),
        adapter_for=lambda current: adapter,
        safety_policy=SafetyPolicy.default(),
        allowed_schemes={"http", "https"},
    )
    extract_count = adapter.extract_count
    page = navigator._settled_page(state, "before-signature", require_content=True)
    assert page.collections
    assert adapter.extract_count == extract_count + 1
    core.close()


def test_query_pager_dispatch_clears_coordinate_authority():
    adapter = ActionAdapter(action_page(), action_page())
    core, _ref, _revision = core_and_ref(adapter)
    state = core.states["s-1"]
    seed_image_authority(state)
    collection = Collection(id="grid-1", kind="grid", label="Rows", pager={"next_ref": 0})
    assert state.page is not None
    core._click_collection_control(state, state.page, collection, "next")
    assert adapter.dispatch_count == 1
    assert state.image_revision is None and state.image_frame is None
    core.close()


def test_public_type_still_requires_a_ref_and_desktop_only_internal_hook_relaxes_it():
    try:
        normalise_action({"op": "type", "text": "focused text", "submit": True})
    except ServerError as exc:
        assert exc.code == "invalid_argument"
        assert exc.detail == 'missing required field action.ref (string); expected shape: {"type":"type","ref":"<ref>","text":"text","replace":true}'
    else:
        raise AssertionError("public type validation accepted a missing ref")
    assert normalise_action({"op": "type", "text": "focused text", "submit": True}, allow_focused_type=True) == {
        "op": "type", "text": "focused text", "submit": True,
    }


def test_web_surface_refless_type_returns_the_original_act_error():
    adapter = ActionAdapter(action_page(), action_page())
    core, _ref, _revision = core_and_ref(adapter)
    result = core.act({"op": "type", "text": "focused text"})
    assert result["error"]["code"] == "invalid_argument"
    assert result["error"]["detail"] == "act operation 'type' requires a ref from the latest snapshot"
    assert adapter.dispatch_count == 0
    core.close()


def test_web_batch_refless_type_keeps_validation_first_error():
    adapter = ActionAdapter(action_page(), action_page())
    core, _ref, _revision = core_and_ref(adapter)
    result = core.act([{"op": "type", "text": "focused text"}])
    step = result["data"]["steps"][0]
    assert step["status"] == "failed"
    assert step["error"]["code"] == "invalid_argument"
    assert step["error"]["detail"] == 'missing required field action.ref (string); expected shape: {"type":"type","ref":"<ref>","text":"text","replace":true}'
    assert adapter.dispatch_count == 0
    core.close()


def test_invalid_revision_type_is_rejected_before_pre_action_refresh():
    adapter = ActionAdapter(action_page(), action_page())
    core, ref, revision = core_and_ref(adapter)
    extract_count = adapter.extract_count
    result = compat_v1.act_action(core, "s-1", True, {"click": ref})
    assert result["error"]["code"] == "invalid_argument"
    assert "revision must be the integer" in result["error"]["detail"]
    assert result["error"]["recovery"]["dispatched"] is False
    assert adapter.extract_count == extract_count
    assert adapter.dispatch_count == 0
    core.close()


def test_valid_historical_click_shorthand_dispatches_exactly_once():
    adapter = ActionAdapter(action_page(), action_page(selected=True, reviews=True))
    core, ref, revision = core_and_ref(adapter)
    result = compat_v1.act_action(core, "s-1", revision, {"click": ref})
    assert "error" not in result, result
    assert adapter.dispatch_count == 1
    assert adapter.dispatched[0]["op"] == "click"
    assert adapter.dispatched[0]["ref"] == ref
    assert result["data"]["dispatched"] is True
    core.close()


def test_radio_group_asymmetry_is_not_exact_identity():
    stale = Element(0, "radio", "Medium", context="Size", tag="input", node_id="old", group="options[1]")
    missing_group = Element(1, "radio", "Medium", context="Size", tag="input", node_id="new")
    wrong_group = Element(2, "radio", "Medium", context="Size", tag="input", node_id="newer", group="options[2]")
    same_group = Element(3, "radio", "Medium", context="Size", tag="input", node_id="same", group="options[1]")
    assert not same_element_identity(stale, missing_group)
    assert not same_element_identity(stale, wrong_group)
    assert same_element_identity(stale, same_group)


def test_stale_revision_rebinds_exact_same_entity_and_dispatches_once_more():
    adapter = ActionAdapter(action_page(), action_page(selected=True))
    core, ref, revision = core_and_ref(adapter)
    first = compat_v1.act_action(core, "s-1", revision, {"click": ref})
    assert "error" not in first, first
    assert adapter.dispatch_count == 1
    stale = compat_v1.act_action(core, "s-1", revision, {"click": ref})
    assert "error" not in stale, stale
    assert stale["data"]["re_resolved"] is True
    assert stale["data"]["target"]["re_resolved"] is True
    assert adapter.dispatch_count == 2
    assert adapter.dispatched[-1]["ref"] != ref
    core.close()


def test_stale_revision_fails_closed_when_original_entity_is_gone_or_ambiguous():
    gone_after = action_page(selected=True)
    gone_after.elements = [element for element in gone_after.elements if element.node_id != "n1"]
    adapter = ActionAdapter(action_page(), gone_after)
    core, ref, revision = core_and_ref(adapter)
    first = compat_v1.act_action(core, "s-1", revision, {"click": ref})
    assert "error" not in first, first
    stale = compat_v1.act_action(core, "s-1", revision, {"click": ref})
    assert stale["error"]["code"] == "stale_revision"
    assert stale["error"]["recovery"]["dispatched"] is False
    assert adapter.dispatch_count == 1
    core.close()

    duplicate = Element(2, "button", "Save draft", node_id="n2", source="dom")
    ambiguous_after = action_page(selected=True)
    ambiguous_after.elements = [Element(0, "button", "Save draft", node_id="n1b", source="dom"), duplicate, ambiguous_after.elements[1]]
    adapter = ActionAdapter(action_page(), ambiguous_after)
    core, ref, revision = core_and_ref(adapter)
    first = compat_v1.act_action(core, "s-1", revision, {"click": ref})
    assert "error" not in first, first
    stale = compat_v1.act_action(core, "s-1", revision, {"click": ref})
    assert stale["error"]["code"] == "stale_revision"
    assert "ambiguous" in stale["error"]["detail"]
    assert len(stale["error"].get("candidates", stale["error"]["recovery"].get("candidates", []))) == 2
    assert adapter.dispatch_count == 1
    core.close()


def test_action_validation_rejects_unknown_missing_and_unexpected_fields_before_dispatch():
    adapter = ActionAdapter(action_page(), action_page())
    core, ref, revision = core_and_ref(adapter)
    cases = [
        ({"type": "open_url", "url": "http://x"}, "not a supported operation"),
        ({"type": "type", "ref": ref}, "action.text"),
        ({"type": "click"}, "action.ref"),
        ({"type": "extract", "ref": ref}, "not a supported operation"),
    ]
    for payload, detail in cases:
        result = compat_v1.act_action(core, "s-1", revision, payload)
        assert result["error"]["code"] == "invalid_argument", result
        assert detail in result["error"]["detail"]
        assert "expected shape" in result["error"]["detail"] or "supported operations" in result["error"]["detail"]
        assert result["error"]["recovery"]["dispatched"] is False
    assert adapter.dispatch_count == 0
    core.close()


def test_action_validation_drops_and_discloses_unexpected_keys():
    adapter = ActionAdapter(action_page(), action_page())
    core, ref, revision = core_and_ref(adapter)
    clean = normalise_action({"op": "key", "chord": "ENTER", "detail": "noise"})
    assert "detail" not in clean
    assert clean["dropped_keys"] == ["detail"]
    # Misspelled required keys still fail closed through the missing-field path.
    try:
        normalise_action({"op": "type", "ref": ref, "txt": "abc"})
        raise AssertionError("misspelled required key must not silently type nothing")
    except ServerError as exc:
        assert "action.text" in str(exc)
    core.close()


def test_compatibility_normaliser_accepts_logged_shorthand():
    key = normalise_action({"key": "ENTER"})
    assert key == {"op": "key", "chord": "ENTER"}
    click = normalise_action({"click": "web-1:r1:n2"})
    assert click["op"] == "click" and click["ref"] == "web-1:r1:n2"
    legacy_type = normalise_action({"type": {"ref": "web-1:r1:n3", "text": "abc", "replace": True}})
    assert legacy_type["op"] == "type" and legacy_type["text"] == "abc"
    legacy_select = normalise_action({"select_option": {"ref": "web-1:r1:n4", "values": ["Processing"]}})
    assert legacy_select["op"] == "select_option" and legacy_select["values"] == ["Processing"]
    assert normalise_action({"fill": "web-1:r1:n5", "value": "abc"}) == {"op": "type", "ref": "web-1:r1:n5", "text": "abc"}
    assert normalise_action({"press": "ENTER"}) == {"op": "key", "chord": "ENTER"}
    select_alias = normalise_action({"op": "select", "ref": "web-1:r1:n6", "value": "Large"})
    assert select_alias["op"] == "select_option" and select_alias["values"] == ["Large"]
    click_alias = normalise_action({"op": "click_at", "ref": "web-1:r1:n7"})
    assert click_alias == {"op": "click", "ref": "web-1:r1:n7"}
    batch = normalise_action({"op": "fill", "fields": {"From": "01/01/2024", "To": "02/01/2024"}})
    assert batch["op"] == "fill" and [item["name"] for item in batch["fields"]] == ["From", "To"]


def test_post_dispatch_extraction_failure_is_sent_result_pending_with_one_dispatch():
    adapter = ActionAdapter(action_page(), action_page(), fail_extract_after_dispatch=True)
    core, ref, revision = core_and_ref(adapter)
    result = compat_v1.act_action(core, "s-1", revision, {"click": ref})
    assert "error" not in result, result
    data = result["data"]
    assert data["dispatched"] is True
    assert data["status"] == "sent_result_pending"
    assert data["outcome"] == "sent, result pending"
    assert data["extraction_error"]["code"] == "browser_error"
    assert adapter.dispatch_count == 1
    assert "repeat" not in str(data).casefold()
    core.close()


def test_settled_receipt_uses_one_snapshot_and_exposes_selected_tab_and_collection_handle():
    adapter = ActionAdapter(action_page(), action_page(selected=True, reviews=True))
    core, ref, revision = core_and_ref(adapter)
    result = compat_v1.act_action(core, "s-1", revision, {"click": ref})
    assert "error" not in result, result
    data = result["data"]
    assert data["url"] == "http://example.test/same"
    assert data["title"] == "Same title"
    assert "url_changed" not in data
    assert "title_changed" not in data
    assert any(item["role"] == "tab" and item["label"] == "Reviews" for item in data["selected_elements"])
    assert data["collection"]["handle"] == "C1"
    assert data["collection"]["label"] == "Reviews"
    assert data["collection"]["rows_visible"] == 1
    core.close()


class WrongRoleAdapter(ActionAdapter):
    capabilities: ClassVar[dict[str, bool]] = {"extract": True, "click": True, "select": True}

    def dispatch(self, surface, action, node_id=None):
        self.dispatch_count += 1
        raise AdapterError("wrong_role", "the target exposes no option/tab selection state")


def test_repeated_same_state_failure_becomes_unsupported_with_alternative():
    adapter = WrongRoleAdapter(action_page(), action_page())
    adapter.capabilities = dict(adapter.capabilities)
    core, ref, revision = core_and_ref(adapter)
    payload = {"op": "select", "ref": ref}
    first = core.act(payload)
    assert first["error"]["code"] == "wrong_role"
    second = core.act(payload)
    assert second["error"]["code"] == "unsupported"
    assert second["error"]["recovery"]["repeated_failure"] is True
    assert second["error"]["recovery"]["failure_count"] == 2
    assert second["error"].get("alternatives") or second["error"]["recovery"].get("alternatives")
    assert adapter.dispatch_count == 2
    core.close()


def test_modal_block_is_undispatched_and_has_recovery_guidance():
    class ModalAdapter(ActionAdapter):
        def resolve(self, surface, node_id):
            return {"enabled": True, "modal_owner": False, "visible": True}

    adapter = ModalAdapter(action_page(), action_page())
    core, ref, revision = core_and_ref(adapter)
    result = compat_v1.act_action(core, "s-1", revision, {"click": ref})
    assert result["error"]["code"] == "modal_blocked"
    assert result["error"]["recovery"]["dispatched"] is False
    assert "wait for it to close" in result["error"]["recovery"]["action"]
    assert adapter.dispatch_count == 0


def test_repeated_modal_block_is_marked_as_a_loop():
    class ModalAdapter(ActionAdapter):
        def resolve(self, surface, node_id):
            return {"enabled": True, "modal_owner": False, "visible": True}

    adapter = ModalAdapter(action_page(), action_page())
    core, ref, revision = core_and_ref(adapter)
    first = compat_v1.act_action(core, "s-1", revision, {"click": ref})
    second = compat_v1.act_action(core, "s-1", revision, {"click": ref})
    assert first["error"]["code"] == "modal_blocked"
    assert second["error"]["code"] == "modal_blocked"
    assert second["error"]["recovery"]["repeated_failure"] is True
    assert second["error"]["recovery"]["failure_count"] == 2
    assert "do not retry this action unchanged" in second["error"]["recovery"]["action"]
    assert adapter.dispatch_count == 0


def test_drag_target_shape_requires_exactly_one_endpoint():
    import pytest

    from grounder_tool.server.actions import normalise_action
    from grounder_tool.server.errors import ServerError

    assert normalise_action({"op": "drag", "ref": "a", "x": 10, "y": 20})["x"] == 10
    assert normalise_action({"op": "drag", "ref": "a", "to_ref": "b"})["to_ref"] == "b"
    with pytest.raises(ServerError):
        normalise_action({"op": "drag", "ref": "a"})
    with pytest.raises(ServerError):
        normalise_action({"op": "drag", "ref": "a", "to_ref": "b", "x": 10, "y": 20})
    with pytest.raises(ServerError, match="must differ"):
        normalise_action({"op": "drag", "ref": "a", "to_ref": "a"})


def test_new_folder_action_validates_name_and_normalises() -> None:
    action = normalise_action({"op": "new_folder", "name": "duplicates"})
    assert action["op"] == "new_folder"
    assert action["name"] == "duplicates"


def test_new_folder_action_rejects_missing_name() -> None:
    try:
        normalise_action({"op": "new_folder"})
    except ServerError as exc:
        assert exc.code == "invalid_argument"
    else:
        raise AssertionError("missing name must fail validation")


def test_select_files_action_validates_and_normalises() -> None:
    action = normalise_action({"op": "select_files", "names": ["a.txt", "b.txt"]})
    assert action["op"] == "select_files"
    assert action["names"] == ["a.txt", "b.txt"]
    # A bare string names one file: agents emit it constantly and the intent is unambiguous.
    coerced = normalise_action({"op": "select_files", "names": "a.txt"})
    assert coerced["names"] == ["a.txt"]
    try:
        normalise_action({"op": "select_files"})
    except ServerError as exc:
        assert exc.code == "invalid_argument"
    else:
        raise AssertionError("missing names must fail validation")


def test_select_files_matching_uses_semantic_names() -> None:
    # The matcher inside the UIA adapter resolves filesystem-real names against rows whose shell
    # display hides extensions. The unit here pins the schema-level contract: names is a list of
    # strings and the op is advertised for desktop surfaces.
    from grounder_tool.server.actions import ACTION_SCHEMA

    assert "select_files" in ACTION_SCHEMA
    assert ACTION_SCHEMA["select_files"] == {"names": (list,)}


def test_desktop_receipt_warns_on_repeated_no_progress() -> None:
    from grounder_tool.server.adapter import DesktopAdapter

    class NoChangeDesktopAdapter(ActionAdapter, DesktopAdapter):
        name = "uia"

        def surfaces(self):
            return self.list_surfaces()

        def snapshot(self, surface):
            return self.extract(surface)

        def act(self, surface, action, node_id=None):
            return self.dispatch(surface, action, node_id)

        def open_target(self, kind, target, disposition="current"):
            return "s-1"

        def crop_bounds(self, surface, node_id):
            return None

    before = Page("p-1", "uia://x", "test", "X", [800, 600], [800, 600], [Element(0, "button", "OK", node_id="n1")])
    adapter = NoChangeDesktopAdapter(before, before)
    core, ref, _revision = core_and_ref(adapter)
    data1 = core.act({"op": "click", "ref": ref}).get("data", {})
    assert "no_progress" not in data1
    data2 = core.act({"op": "click", "ref": ref}).get("data", {})
    assert "no_progress" in data2
    assert data2["no_progress"]["count"] >= 2
    assert "accessibility tree did not change" in data2["no_progress"]["warning"]
    assert "declare" not in data2["no_progress"]["warning"]
    assert "screenshot" in data2["no_progress"]["warning"]


def _no_change_uia_adapter(digests):
    from grounder_tool.server.adapter import DesktopAdapter

    class NoChangeDesktopAdapter(ActionAdapter, DesktopAdapter):
        name = "uia"

        def surfaces(self):
            return self.list_surfaces()

        def snapshot(self, surface):
            return self.extract(surface)

        def act(self, surface, action, node_id=None):
            return self.dispatch(surface, action, node_id)

        def open_target(self, kind, target, disposition="current"):
            return "s-1"

        def crop_bounds(self, surface, node_id):
            return None

        def surface_image_digest(self, surface):
            return next(digests)

    before = Page("p-1", "uia://x", "test", "X", [800, 600], [800, 600], [Element(0, "button", "OK", node_id="n1")])
    return NoChangeDesktopAdapter(before, before)


def test_pixel_change_without_tree_change_is_progress() -> None:
    adapter = _no_change_uia_adapter(iter(["a", "b", "c", "d", "e"]))
    core, ref, _revision = core_and_ref(adapter)
    for _ in range(5):
        data = core.act({"op": "click", "ref": ref}).get("data", {})
        assert "no_progress" not in data


def test_identical_pixels_and_tree_warn_without_declaring_blocked() -> None:
    adapter = _no_change_uia_adapter(iter(["same"] * 5))
    core, ref, _revision = core_and_ref(adapter)
    core.act({"op": "click", "ref": ref})
    data = core.act({"op": "click", "ref": ref}).get("data", {})
    warning = data["no_progress"]["warning"]
    assert "neither the accessibility tree nor the window image changed" in warning
    assert "declare" not in warning and "screenshot" in warning


def test_desktop_mru_surface_resolution_avoids_ambiguity():
    """When no desktop window is foreground-active, surface-less calls resolve to the last used window."""

    class TwoWindowDesktopAdapter(ActionAdapter, DesktopAdapter):
        def list_surfaces(self):
            return [
                {"id": "s-1", "kind": "desktop.window", "title": "One", "active": False},
                {"id": "s-2", "kind": "desktop.window", "title": "Two", "active": False},
            ]

        def surfaces(self):
            return self.list_surfaces()

        def snapshot(self, surface):
            return self.extract(surface)

        def act(self, surface, action, node_id=None):
            return self.dispatch(surface, action, node_id)

        def open_target(self, kind, target, disposition="current"):
            return "s-1"

        def crop_bounds(self, surface, node_id):
            return None

    before = Page("p-1", "uia://x", "test", "X", [800, 600], [800, 600], [Element(0, "button", "OK", node_id="n1")])
    adapter = TwoWindowDesktopAdapter(before, before)
    core = GrounderCore(adapter)

    # no resolution history yet: the z-order fallback resolves the first (topmost) desktop window
    first = core.snapshot()
    assert "error" not in first, first
    assert first["surface"] == "s-1"

    # surface-less calls keep resolving the z-topmost window rather than erroring ambiguous_surface
    followup = core.snapshot()
    assert "error" not in followup, followup
    assert followup["surface"] == "s-1"


def test_transfer_files_actions_validate_and_normalise() -> None:
    for op in ("move_files", "copy_files"):
        action = normalise_action({"op": op, "names": ["a.txt"], "destination": "out"})
        assert action["op"] == op
        assert action["destination"] == "out"
        coerced = normalise_action({"op": op, "names": "a.txt", "destination": "out"})
        assert coerced["names"] == ["a.txt"]
        for bad in ({}, {"names": ["a.txt"]}, {"destination": "out"}):
            try:
                normalise_action({"op": op, **bad})
            except ServerError as exc:
                assert exc.code == "invalid_argument"
            else:
                raise AssertionError(f"bad {op} payload {bad} must fail validation")


def test_slim_batch_step_preserves_transfer_outcomes() -> None:
    from grounder_tool.server.core import GrounderCore

    step = {
        "index": 0,
        "action": "move_files",
        "status": "settled",
        "selected": ["a.txt", "b.txt"],
        "transferred": ["a.txt", "b.txt"],
        "verified": ["a.txt", "b.txt"],
        "destination": "out",
    }
    slim = GrounderCore._slim_batch_step(step)
    assert slim["transferred"] == ["a.txt", "b.txt"]
    assert slim["verified"] == ["a.txt", "b.txt"]
    assert slim["destination"] == "out"
    assert slim["selected"] == ["a.txt", "b.txt"]
def test_context_menu_and_adjust_actions_are_canonical_ref_ops():
    assert normalise_action({"context_menu": "ax:r1:n2"}) == {"op": "context_menu", "ref": "ax:r1:n2"}
    assert normalise_action({"op": "adjust", "ref": "ax:r1:n3", "amount": 7}) == {"op": "adjust", "ref": "ax:r1:n3", "amount": 7}


def test_key_repeat_amount_is_accepted_and_bounded():
    assert normalise_action({"op": "key", "chord": "LEFT", "amount": 27}) == {"op": "key", "chord": "LEFT", "amount": 27}
    for bad in (0, 101, True, "27"):
        with pytest.raises(ServerError, match="amount"):
            normalise_action({"op": "key", "chord": "LEFT", "amount": bad})



def test_shift_punctuation_char_chords_rewrite_to_focused_type_on_desktop() -> None:
    # Characters outside the chord key vocabulary (shift-punctuation like ':' or '+') are guaranteed
    # invalid_argument at dispatch; the only sane reading is "type this character", and any delivery
    # is strictly better than the certain error.
    for chord in (":", "+", "*", "(", ")"):
        out = normalise_action({"op": "key", "chord": chord}, allow_focused_type=True)
        assert out["op"] == "type", (chord, out)
        assert out["text"] == chord
        assert "ref" not in out
        assert "chord" not in out


def test_expressible_chords_keep_the_key_path() -> None:
    # Alphanumerics, supported punctuation and named keys are valid chords today — rewriting them to
    # paste-typing would lose typeahead/accelerator semantics in non-editable controls.
    for chord in ("a", "Z", "5", "=", ",", "ENTER", "CTRL+C", "SHIFT+TAB"):
        out = normalise_action({"op": "key", "chord": chord}, allow_focused_type=True)
        assert out["op"] == "key", (chord, out)
        assert out["chord"] == chord


def test_char_chord_rewrite_is_desktop_only() -> None:
    out = normalise_action({"op": "key", "chord": ":"}, allow_focused_type=False)
    assert out["op"] == "key"
    assert out["chord"] == ":"
