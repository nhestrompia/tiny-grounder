from __future__ import annotations

import json

import pytest

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.errors import ServerError
from grounder_tool.server.refs import (
    SHORT_UIA_REF_RE,
    SurfaceState,
    UIARefRegistry,
    commit_page,
    make_ref,
    normalize_uia_refs,
    ref_for_element,
    validate_ref,
)


class Adapter:
    name = "uia"
    capabilities = {"click": True}

    def resolve(self, _surface, node, **_kwargs):
        return {"node_id": node, "enabled": True}


def page(*elements: Element, collections: list[Collection] | None = None) -> Page:
    return Page(
        page_id="fixture", url="uia://Fixture", site="fixture", title="Fixture",
        viewport=[800, 600], doc_size=[800, 600], elements=list(elements),
        collections=list(collections or []), lang="en",
    )


def item(node: str, *, text: str = "Open", context: str = "File menu", role: str = "button") -> Element:
    return Element(id=1, node_id=node, role=role, text=text, context=context, tag=role)


def state_with_registry(surface: str = "uia-main") -> SurfaceState:
    state = SurfaceState(surface, "uia", "desktop.window")
    state.uia_ref_registry = UIARefRegistry()
    state.uia_ref_registry.register_surface(surface)
    return state


def test_short_ref_resolves_against_latest_revision():
    state = state_with_registry()
    first = item("uia-h11111111")
    commit_page(state, page(first))
    ref = ref_for_element(state, first)
    old_revision = state.revision
    commit_page(state, page(item(first.node_id, context="File menu > Recent")))
    assert state.revision > old_revision
    resolved, _metadata, node = validate_ref(state, Adapter(), ref, lambda _stale: {})
    assert resolved.context == "File menu > Recent"
    assert node == first.node_id


def test_short_ref_rebinds_only_to_one_exact_identity():
    state = state_with_registry()
    original = item("uia-h22222222")
    commit_page(state, page(original))
    ref = ref_for_element(state, original)
    replacement = item("uia-h33333333")
    commit_page(state, page(replacement))
    resolved, metadata, _node = validate_ref(state, Adapter(), ref, lambda _stale: {})
    assert resolved.node_id == replacement.node_id
    assert metadata["identity_match"] == "exact_role_label_context"


def test_short_ref_ambiguous_rebind_returns_stale_with_snapshot_recovery():
    state = state_with_registry()
    original = item("uia-h44444444")
    commit_page(state, page(original))
    ref = ref_for_element(state, original)
    commit_page(state, page(item("uia-h55555555"), item("uia-h66666666")))
    with pytest.raises(ServerError) as caught:
        validate_ref(state, Adapter(), ref, lambda _stale: {})
    assert caught.value.code == "stale_ref"
    assert caught.value.recovery["next_call"] == {
        "tool": "snapshot", "arguments": {"surface": state.id},
    }


def test_same_node_hash_on_two_surfaces_has_uniform_distinct_refs():
    registry = UIARefRegistry()
    one = state_with_registry("uia-one")
    two = state_with_registry("uia-two")
    one.uia_ref_registry = two.uia_ref_registry = registry
    a = item("uia-h77777777")
    b = item("uia-h77777777")
    commit_page(one, page(a))
    commit_page(two, page(b))
    ref_a, ref_b = ref_for_element(one, a), ref_for_element(two, b)
    assert ref_a != ref_b
    assert len(ref_a) == len(ref_b) == 12
    assert SHORT_UIA_REF_RE.fullmatch(ref_a) and SHORT_UIA_REF_RE.fullmatch(ref_b)
    assert registry.resolve(ref_a)[:2] == ("uia-one", a.node_id)
    assert registry.resolve(ref_b)[:2] == ("uia-two", b.node_id)


def test_hash_collision_keeps_one_ref_shape_and_distinct_node_aliases(monkeypatch):
    import grounder_tool.server.refs as refs_module

    class SameDigest:
        def __init__(self, _value):
            pass

        def digest(self):
            return b"x" * 32

        def hexdigest(self):
            return (b"x" * 32).hex()

    monkeypatch.setattr(refs_module.hashlib, "sha256", SameDigest)
    state = state_with_registry()
    first, second = item("node-a"), item("node-b", text="Close")
    commit_page(state, page(first, second))
    refs = [ref_for_element(state, element) for element in (first, second)]
    assert refs[0] != refs[1]
    assert all(SHORT_UIA_REF_RE.fullmatch(ref) for ref in refs)
    assert refs[0][:4] == refs[1][:4]


def test_surface_migration_keeps_both_old_and_preseen_target_aliases_resolvable():
    registry = UIARefRegistry()
    old = SurfaceState("uia-old", "uia", "desktop.window", uia_ref_registry=registry)
    target = SurfaceState("uia-new", "uia", "desktop.window", uia_ref_registry=registry)
    old_element, new_element = item("old-node"), item("new-node")
    commit_page(old, page(old_element))
    commit_page(target, page(new_element))
    old_ref = ref_for_element(old, old_element)
    target_ref = ref_for_element(target, new_element)
    registry.migrate_surface(old.id, target.id)
    assert registry.resolve(old_ref)[:2] == ("uia-new", "old-node")
    assert registry.resolve(target_ref)[:2] == ("uia-new", "new-node")
    assert registry.register_surface("uia-new") == old_ref[1:3]


def test_legacy_long_ref_still_validates():
    state = state_with_registry()
    target = item("uia-h88888888")
    commit_page(state, page(target))
    old_ref = make_ref(state.id, state.revision, target.node_id)
    resolved, _metadata, node = validate_ref(state, Adapter(), old_ref, lambda _stale: {})
    assert resolved is target
    assert node == target.node_id


def test_legacy_long_ref_remains_accepted_by_act_target_and_find_root():
    from grounder_tool.server.core import GrounderCore

    target = item("uia-habcdef01")

    class FixtureAdapter:
        name = "uia"
        capabilities = {"extract": True, "click": True}

        def list_surfaces(self):
            return [{"id": "uia-fixture", "kind": "desktop.window"}]

        def extract(self, _surface):
            return page(target)

        def resolve(self, _surface, node, **_kwargs):
            return {"node_id": node, "enabled": True}

        def close(self):
            pass

    core = GrounderCore([FixtureAdapter()])
    state = core._state("uia-fixture")
    core._extract(state)
    long_ref = make_ref(state.id, state.revision, target.node_id)
    action, resolved_surface, revision = core._action_target({"op": "click", "ref": long_ref})
    assert action["ref"] == long_ref and resolved_surface == state.id and revision == state.revision
    found = core.find(state.id, "Open", root=long_ref)
    assert "error" not in found
    assert all(SHORT_UIA_REF_RE.fullmatch(match["ref"]) for match in found["data"]["results"])
    short_ref = ref_for_element(state, target)
    routed = core.find(None, "Open", root=short_ref)
    assert routed["surface"] == state.id and "error" not in routed
    core.close()


def test_read_rows_accepts_legacy_long_collection_anchor_ref():
    from grounder_tool.server.core import GrounderCore

    anchor = item("uia-hab123456", text="Rows", role="list")
    collection = Collection(
        id="collection-rows", kind="list", label="Rows",
        columns=[{"id": "name", "label": "Name"}],
        rows=[Row("row-1", cells=[Cell("name", "Alpha")])],
    )
    fixture_page = page(anchor, collections=[collection])

    class FixtureAdapter:
        name = "uia"
        capabilities = {"extract": True}

        def list_surfaces(self):
            return [{"id": "uia-fixture", "kind": "desktop.window"}]

        def extract(self, _surface):
            return fixture_page

        def resolve(self, _surface, node, **_kwargs):
            return {"node_id": node, "enabled": True}

        def close(self):
            pass

    core = GrounderCore([FixtureAdapter()])
    state = core._state("uia-fixture")
    core._extract(state)
    long_ref = make_ref(state.id, state.revision, anchor.node_id)
    result = core.read_rows(long_ref, surface=state.id)
    assert "error" not in result, result
    assert result["data"]["rows"] == [["Alpha"]]
    core.close()


def test_all_receipt_reference_positions_normalize_to_one_shape():
    state = state_with_registry()
    target = item("uia-h99999999")
    commit_page(state, page(target))
    old = make_ref(state.id, state.revision, target.node_id)
    receipt = {
        "snapshot": {"controls": [{"ref": old}]},
        "find": {"matches": [{"ref": old}]},
        "act": {"target": {"ref": old}, "state_changes": [{"ref": old}],
                "post_state": {"controls": [{"ref": old}]},
                "window_open": {"controls": [{"ref": old}]}},
        "error": {"recovery": {"candidates": [{"ref": old}]}},
        "next_call": {"tool": "act", "arguments": {"action": {"ref": old}}},
    }
    normalized = normalize_uia_refs(receipt, state)
    refs = []

    def walk(value):
        if isinstance(value, dict):
            refs.extend(item for key, item in value.items() if key == "ref" and isinstance(item, str))
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(normalized)
    assert len(refs) == 8
    assert len(set(refs)) == 1
    assert all(SHORT_UIA_REF_RE.fullmatch(ref) for ref in refs)
    assert all(len(ref) <= 12 for ref in refs)


def test_web_and_ax_refs_are_unchanged_by_uia_normalizer():
    value = {"ref": "web-1:r3:n1", "nested": {"ref": "ax-1:r3:n2"}}
    raw = json.dumps(value, separators=(",", ":"))
    for adapter in ("web", "ax"):
        state = SurfaceState("surface", adapter, "page")
        normalized = normalize_uia_refs(value, state)
        assert json.dumps(normalized, separators=(",", ":")) == raw


def test_ax_receipt_envelope_keeps_legacy_ref_shape():
    from grounder_tool.server.core import GrounderCore

    class AxAdapter:
        name = "ax"
        capabilities = {}

        def close(self):
            pass

    core = GrounderCore([AxAdapter()])
    state = SurfaceState("ax-window", "ax", "desktop.window")
    core.states[state.id] = state
    ref = "ax-window:r2:button-1"
    result = core._envelope(state.id, 2, "snapshot", {"controls": [{"ref": ref}]})
    assert result["data"]["controls"][0]["ref"] == ref
    core.close()
