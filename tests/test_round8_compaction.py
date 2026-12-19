def test_snapshot_example_dedupe_keeps_first_per_operation():
    from grounder_tool.server.snapshot import _dedupe_control_examples

    class C:
        def __init__(self, value):
            self.value = value

    candidates = [
        C({"ref": "a", "example": {"op": "set_checked", "ref": "a", "checked": True}}),
        C({"ref": "b", "example": {"op": "set_checked", "ref": "b", "checked": False}}),
        C({"ref": "c", "example": {"op": "expand", "ref": "c", "expanded": True}}),
        C({"ref": "d"}),
        C({"ref": "e", "example": {"op": "expand", "ref": "e", "expanded": True}}),
    ]
    _dedupe_control_examples(candidates)
    assert candidates[0].value.get("example", {}).get("op") == "set_checked"
    assert "example" not in candidates[1].value
    assert candidates[2].value.get("example", {}).get("op") == "expand"
    assert "example" not in candidates[4].value


def test_normalise_action_coerces_boolean_and_list_strings():
    from grounder_tool.server.actions import normalise_action

    checked = normalise_action({"op": "set_checked", "ref": "x:r1:n1", "checked": "true"})
    assert checked["checked"] is True
    expanded = normalise_action({"op": "expand", "ref": "x:r1:n1", "expanded": "false"})
    assert expanded["expanded"] is False
    names = normalise_action({"op": "select_files", "names": "only.txt"})
    assert names["names"] == ["only.txt"]
    xcoerced = normalise_action({"op": "click_at", "x": "443", "y": 200})
    assert xcoerced["x"] == 443


def test_ref_compression_round_trip_and_parse_tolerance():
    from grounder_tool.server.refs import COMPACT_REF_RE, compress_ref, expand_ref, parse_ref

    canonical = "uia-40305654:r2:uia-hde10eac06d"
    compressed = compress_ref(canonical)
    assert compressed == "r2:uia-hde10eac06d"
    assert COMPACT_REF_RE.fullmatch(compressed)
    assert expand_ref(compressed, "uia-40305654") == canonical
    # canonical refs pass through both transforms unchanged
    assert compress_ref(compressed) == compressed
    assert expand_ref(canonical, "uia-40305654") == canonical

    class FakeState:
        id = "uia-40305654"

    surface, revision, node = parse_ref(compressed, FakeState())
    assert (surface, revision, node) == ("uia-40305654", 2, "uia-hde10eac06d")
    surface, revision, node = parse_ref(canonical, FakeState())
    assert (surface, revision, node) == ("uia-40305654", 2, "uia-hde10eac06d")


def test_emitted_refs_compress_on_desktop_but_stay_canonical_on_web():
    from grounder_tool.server.refs import SurfaceState, commit_page, ref_for_element
    from grounder.records import Element, Page

    page = Page(
        page_id="p", url="http://x", site="x", title="t",
        viewport=[800, 600], doc_size=[800, 600],
        elements=[Element(1, "button", "Save", node_id="n1")],
    )
    web = SurfaceState("web-9", "cdp", "web")
    commit_page(web, page)
    # web output is byte-identical to the pre-round-8 contract (published WebArena results must not move)
    assert ref_for_element(web, page.elements[0]) == "web-9:r1:n1"
    assert any(key.startswith("web-9:r") for key in web.refs)

    # Compression is gated to uia: it is battle-tested through the Windows bench rounds, while ax keeps
    # the canonical shape the macOS fixture corpus was written against. Widening compression to ax is a
    # future decision that needs the same live measurement uia received.
    expected = {"uia": "r1:n1", "ax": "desktop-1:r1:n1"}
    for adapter in ("ax", "uia"):
        desktop = SurfaceState("desktop-1", adapter, "window")
        commit_page(desktop, page)
        emitted = ref_for_element(desktop, page.elements[0])
        assert emitted == expected[adapter], (adapter, emitted)
        # internal tables stay canonical so issuance proofs are shape-stable
        assert any(key.startswith("desktop-1:r") for key in desktop.refs)


def test_web_snapshot_output_carries_no_round8_compression():
    """Web output must stay byte-compatible with the pre-round-8 contract the published
    WebArena results were measured with: canonical refs everywhere, per-control examples
    intact (no dedupe)."""
    import json
    import re

    from grounder_tool.server.snapshot import snapshot_data
    from tests.test_snapshot_budget import state_for, web_page

    page = web_page()
    state = state_for(page)  # web surface state
    out = snapshot_data(state, page, budget=3000)
    blob = json.dumps(out)

    canonical = re.compile(r'[\w-]+:r\d+:[^\s":]+')
    compressed_only = re.compile(r'(?<![\w:-])r\d+:[^\s":]+')
    assert canonical.search(blob), "expected canonical refs in web snapshot"
    assert not compressed_only.search(blob), "compressed ref leaked into web snapshot output"


def test_example_dedupe_runs_only_for_desktop_surfaces():
    """The dedupe pass must not run for web surfaces at all — web output is byte-frozen."""
    import grounder_tool.server.snapshot as snapmod
    from grounder_tool.server.snapshot import snapshot_data
    from grounder.records import Element, Page
    from grounder_tool.server.refs import SurfaceState, commit_page

    elements = [Element(1, "button", "One", node_id="n1")]
    page = Page(page_id="p", url="http://x", site="x", title="t",
                viewport=[800, 600], doc_size=[800, 600], elements=elements)

    calls = []
    original = snapmod._dedupe_control_examples
    def spy(candidates):
        calls.append(1)
        return original(candidates)
    snapmod._dedupe_control_examples = spy
    try:
        web = SurfaceState("web-1", "cdp", "web")
        commit_page(web, page)
        snapshot_data(web, page, budget=3000)
        assert not calls, "example dedupe ran for a web surface"

        desktop = SurfaceState("uia-1", "uia", "window")
        commit_page(desktop, page)
        snapshot_data(desktop, page, budget=3000)
        assert calls, "example dedupe did not run for a desktop surface"
    finally:
        snapmod._dedupe_control_examples = original


def test_compressed_refs_accepted_on_input_universally():
    """Expansion of compressed refs on input stays universal — even web surfaces accept them."""
    from grounder_tool.server.refs import SurfaceState, parse_ref

    web = SurfaceState("web-1", "cdp", "web")
    surface, revision, node = parse_ref("r3:n9", web)
    assert (surface, revision, node) == ("web-1", 3, "n9")


# ---- fix 1: state-confirming receipts ------------------------------------------------

def test_state_confirmations_cover_ref_coordinate_and_keyboard_steps():
    from grounder_tool.server.core import GrounderCore
    from grounder.records import Element, Page

    page = Page(
        page_id="p", url="uia://x", site="x", title="Settings",
        viewport=[800, 600], doc_size=[800, 600],
        elements=[
            Element(1, "checkbox", "Enable feature", node_id="n1", checked=True, abs_box=[10, 10, 200, 20]),
            Element(2, "edit", "Name", node_id="n2", value="hello", focused=True, abs_box=[10, 40, 200, 20]),
            Element(3, "listitem", "Row A", node_id="n3", selected=True, abs_box=[10, 70, 200, 20]),
        ],
    )
    out = GrounderCore._state_confirmations({"op": "set_checked"}, "n1", page)
    assert any("state confirmed: Enable feature (checkbox) checked=true" in c for c in out)

    out = GrounderCore._state_confirmations({"op": "key", "chord": "ENTER"}, None, page)
    assert any("focus confirmed" in c and "Name" in c for c in out)

    out = GrounderCore._state_confirmations({"op": "click_at", "x": 15, "y": 75}, None, page)
    assert any("Row A" in c and "selected=true" in c for c in out)

    out = GrounderCore._state_confirmations({"op": "type"}, "n2", page)
    assert any("value='hello'" in c for c in out)

    page.elements[1].role = "textbox"
    out = GrounderCore._state_confirmations({"op": "type"}, "n2", page, uia=True)
    assert any("value='hello'" in c for c in out)
    assert not any("value='hello'" in c for c in GrounderCore._state_confirmations({"op": "type"}, "n2", page))


# ---- fix 2: row actionability --------------------------------------------------------

def _row_page():
    from grounder.records import Cell, Collection, Element, Page, Row
    row = Row(key="row-2", cells=[Cell(column="name", text="Windows Time")], actions=[10])
    elements = [
        Element(10, "listitem", "Windows Time", node_id="li-10", abs_box=[0, 0, 300, 18]),
    ]
    elements[10 - 10].id = 10
    collection = Collection(id="list-1", kind="list", label="Services", columns=[], rows=[row], coverage={})
    page = Page(page_id="p", url="uia://x", site="x", title="Services",
                viewport=[800, 600], doc_size=[800, 600], elements=elements, collections=[collection])
    return page


def test_bare_row_key_resolves_to_row_backing_click():
    from grounder.records import Element
    from grounder_tool.server.refs import SurfaceState, commit_page
    from grounder_tool.server.row_actions import action_needs_row_resolution, resolve_row_scoped_action

    page = _row_page()
    state = SurfaceState("uia-1", "uia", "window")
    commit_page(state, page)
    action = {"op": "click", "ref": "row-2"}
    assert action_needs_row_resolution(action)
    rewritten, notes = resolve_row_scoped_action(action, page, state)
    assert rewritten["op"] == "click"
    assert rewritten["ref"]  # row backing ref emitted
    assert "row-2" not in str(rewritten["ref"])


def test_row_self_activation_when_no_inner_control():
    from grounder.records import Cell, Collection, Element, Page, Row
    from grounder_tool.server.refs import SurfaceState, commit_page
    from grounder_tool.server.row_actions import resolve_row_scoped_action

    # row backing is a plain listitem (not in CLICKABLE_ROLES) — activation must fall back to it
    page = _row_page()
    state = SurfaceState("uia-1", "uia", "window")
    commit_page(state, page)
    rewritten, _notes = resolve_row_scoped_action({"op": "click", "ref": "row-2"}, page, state)
    element = next(el for el in page.elements if el.node_id == "li-10")
    assert element.role == "listitem"
    assert rewritten["ref"]


def test_unknown_bare_row_key_errors_honestly():
    from grounder_tool.server.errors import ServerError
    from grounder_tool.server.refs import SurfaceState, commit_page
    from grounder_tool.server.row_actions import resolve_row_scoped_action

    page = _row_page()
    state = SurfaceState("uia-1", "uia", "window")
    commit_page(state, page)
    try:
        resolve_row_scoped_action({"op": "click", "ref": "row-99"}, page, state)
    except ServerError as exc:
        assert exc.code == "unknown_row"
    else:
        raise AssertionError("expected unknown_row")


def test_strict_batch_rebind_stable_node_id_survives_revision_bump():
    """Strict rebind: a runtime-id node match is element identity; row-key shifts in virtualized
    lists must not fail the rebind when the same live control is re-extracted."""
    from grounder.records import Element, Page
    from grounder_tool.server.refs import SurfaceState, commit_page, make_ref, validate_ref

    def make_page():
        el = Element(id=1, node_id="uia-habcdef1234", role="listitem", text="File A", context="Files")
        return Page(page_id=1, url="", site="", title="", viewport=[1000, 700], doc_size=[1000, 700],
                    elements=[el], collections=[], lang="en")

    state = SurfaceState(id="surface-1", kind="desktop", adapter="uia")
    commit_page(state, make_page())
    ref = make_ref(state.id, state.revision, "uia-habcdef1234")
    page2 = make_page()
    page2.elements.append(Element(id=2, node_id="uia-h9999", role="text", text="clock", context=""))
    commit_page(state, page2)
    assert state.revision == 2

    class FakeAdapter:
        name = "uia"
        capabilities = {"click": True}

        def resolve(self, surface_id, node):
            return {"node_id": node, "enabled": True}

    element, _resolution, node = validate_ref(state, FakeAdapter(), ref, lambda stale: {}, strict=True)
    assert element.node_id == "uia-habcdef1234"
    assert node == "uia-habcdef1234"


def test_confirmed_survives_compact_receipt():
    """The state confirmations exist to replace verification screenshots; stripping them in the
    compact receipt (the default detail level agents actually see) nullified fix 1 entirely —
    observed live in the r17 services transcript where every settled act carried no confirmation."""
    from grounder_tool.server.receipts import compact_act_receipt

    data = {
        "status": "settled",
        "action": {"op": "set_checked", "ref": "r1:n1"},
        "dispatched": True,
        "url": "uia://App",
        "title": "App",
        "confirmed": ["state confirmed: Enable feature (checkbox) checked=true"],
        "post_state": {},
    }
    out = compact_act_receipt(data, desktop=True)
    assert out.get("confirmed") == ["state confirmed: Enable feature (checkbox) checked=true"], out


def test_uia_compact_act_keeps_live_readback_without_changing_other_receipts():
    from types import SimpleNamespace
    from grounder_tool.server.core import GrounderCore
    from grounder_tool.server.receipts import compact_act_receipt
    from grounder_tool.server.refs import SurfaceState

    adapter = SimpleNamespace(name="uia", capabilities={}, extract=lambda _surface: None, close=lambda: None)
    core = GrounderCore(adapter)
    state = SurfaceState("uia-fixture", "uia", "desktop.window")
    core.states[state.id] = state
    result = core._finish_act_receipt(
        core._envelope(state.id, 0, "act", {"status": "settled", "action": "click", "readback": {"value": "typed"}}),
        {"op": "click"}, [], "compact",
    )
    assert result["data"]["readback"] == {"value": "typed"}

    web_data = {"status": "settled", "action": "click", "readback": {"value": "typed"}}
    assert compact_act_receipt(web_data, desktop=False) == {
        "status": "settled", "action": "click", "changed": ["no visible change observed"], "detail": "compact"
    }
    ax_data = {"status": "settled", "action": "click", "readback": {"value": "typed"}}
    assert compact_act_receipt(ax_data, desktop=True) == {
        "status": "settled", "action": "click", "changed": ["no visible change observed"], "detail": "compact"
    }
    core.close()


def test_strict_zero_match_settles_and_reextracts_before_stale():
    """A zero-match strict validation settles once and re-extracts: transient rebuild states
    (Qt panel re-renders) must not kill refs whose control reappears moments later."""
    import grounder_tool.server.refs as refs_mod
    from grounder.records import Element, Page
    from grounder_tool.server.adapter import DesktopAdapter
    from grounder_tool.server.refs import SurfaceState, commit_page, make_ref, validate_ref

    def make_page(with_button: bool):
        elements = []
        if with_button:
            elements.append(Element(id=1, node_id="uia-hdeadbeef01", role="checkbox", text="Display playlist tree", context="Playlist and Instances", tag="checkbox"))
        return Page(page_id=1, url="", site="", title="", viewport=[1000, 700], doc_size=[1000, 700],
                    elements=elements, collections=[], lang="en")

    class RebuildAdapter(DesktopAdapter):
        name = "uia"
        capabilities = {"click": True}

        def __init__(self):
            self.extract_calls = 0

        def extract(self, surface_id, **kwargs):
            self.extract_calls += 1
            # first re-extraction: mid-rebuild empty panel; subsequent: rebuilt
            return make_page(self.extract_calls >= 1)

        def resolve(self, surface_id, node, **kwargs):
            return {"node_id": node, "enabled": True}

        def act(self, *args, **kwargs):
            return {}

        def crop_bounds(self, *args, **kwargs):
            return None

        def open_target(self, *args, **kwargs):
            return {}

        def snapshot(self, *args, **kwargs):
            return {}

        def surfaces(self, *args, **kwargs):
            return []

    state = SurfaceState(id="surface-1", kind="desktop.window", adapter="uia")
    commit_page(state, make_page(True))
    ref = make_ref(state.id, state.revision, "uia-hdeadbeef01")
    # simulate the pre-dispatch extraction that caught the panel mid-rebuild
    commit_page(state, make_page(False))

    adapter = RebuildAdapter()
    element, resolution, node = validate_ref(state, adapter, ref, lambda stale: {}, strict=True)
    assert element.text == "Display playlist tree"
    assert node == "uia-hdeadbeef01"
    assert adapter.extract_calls >= 1


def test_compact_receipt_survives_unchanged_sentinel_post_state():
    """The post-state delta-slimmer replaces an unchanged controls list with the string
    "unchanged"; iterating that string crashed compact_act_receipt with
    'str' object has no attribute 'get' in 14-16 logs per round r47-r49."""
    from grounder_tool.server.receipts import compact_act_receipt

    data = {
        "status": "settled",
        "action": {"op": "click", "ref": "r1:n1"},
        "dispatched": True,
        "url": "uia://App",
        "title": "App",
        "post_state": {
            "title": "App",
            "controls": "unchanged",
            "collections": [{"name": "Items", "rows": "unchanged"}],
        },
    }
    out = compact_act_receipt(data, desktop=True)
    assert out.get("status") == "settled"
    handles = out.get("handles") or {}
    assert not handles.get("controls")


def test_compact_receipt_tolerates_string_rows_and_partial_entries():
    """Desktop post_state rows pair labels with refs only when backing elements resolve; bare
    string rows and non-dict entries must never crash compaction."""
    from grounder_tool.server.receipts import compact_act_receipt

    data = {
        "status": "settled",
        "action": {"op": "click", "ref": "r1:n1"},
        "dispatched": True,
        "url": "uia://App",
        "title": "App",
        "post_state": {
            "title": "App",
            "controls": [{"label": "Enabled", "checked": True}, "stray"],
            "collections": [{"name": "Items", "rows": ["a.txt", {"label": "b.txt", "ref": "r1:n9"}]}],
        },
        "field_receipts": ["stray", {"field": "x", "ok": True}],
    }
    out = compact_act_receipt(data, desktop=True)
    assert out.get("status") == "settled"
