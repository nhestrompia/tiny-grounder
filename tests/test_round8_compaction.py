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


def test_emitted_refs_are_compressed_and_recompressed_in_receipts():
    from grounder_tool.server.refs import SurfaceState, commit_page, ref_for_element
    from grounder.records import Element, Page

    page = Page(
        page_id="p", url="http://x", site="x", title="t",
        viewport=[800, 600], doc_size=[800, 600],
        elements=[Element(1, "button", "Save", node_id="n1")],
    )
    state = SurfaceState("web-9", "cdp", "web")
    commit_page(state, page)
    emitted = ref_for_element(state, page.elements[0])
    assert emitted.startswith("r") and not emitted.startswith("web-9")
    # internal tables stay canonical so issuance proofs are shape-stable
    assert any(key.startswith("web-9:r") for key in state.refs)
