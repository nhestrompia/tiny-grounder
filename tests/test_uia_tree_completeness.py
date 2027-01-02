"""Synthetic UIA provider failures must not establish label uniqueness."""
from types import SimpleNamespace

import pytest

from grounder.extract import uia as extract
from grounder_tool.server import uia as server
from tests.test_server_action_batch import _uia_batch_core


class Cached:
    def __init__(self, name, children=(), fail_index=None, fail_children=False):
        self.name, self.children = name, children
        self.fail_index, self.fail_children = fail_index, fail_children

    def BuildUpdatedCache(self, request):
        return self

    def GetCachedChildren(self):
        if self.fail_children:
            raise RuntimeError("provider failed")
        return self

    @property
    def Length(self):
        return len(self.children)

    def GetElement(self, index):
        if index == self.fail_index:
            raise RuntimeError("provider failed")
        return self.children[index]


def shallow(element, _defs):
    return {"control_type": "Window" if element.name == "root" else "Button",
            "name": element.name, "automation_id": "", "runtime_id": element.name,
            "native_window_handle": 1, "rect": [0, 0, 100, 30], "enabled": True,
            "offscreen": False, "focused": False, "is_dialog": False,
            "patterns": {}, "children": []}


def snapshot(monkeypatch, root, popups=0):
    monkeypatch.setattr(extract, "shallow_cached_uia_element", shallow)
    monkeypatch.setattr(server, "serialize_uia_element_cached",
                        lambda *a, **k: extract.serialize_cached_uia_tree(root, None))
    monkeypatch.setattr(server, "_fat_listview_hwnds", lambda *_: frozenset())
    monkeypatch.setattr(server, "_window_handle", lambda *_: 1)
    monkeypatch.setattr(server, "populate_win32_visible_text_tree", lambda *_: None)
    monkeypatch.setattr(server, "augment_explorer_shell_item_names", lambda *_: None)
    monkeypatch.setattr(server, "explorer_shell_items", lambda *_: [])
    monkeypatch.setattr(server, "_win32_direct_row_provider", lambda *_: None)
    monkeypatch.setattr(extract, "graft_open_popup_menus", lambda *_: popups)
    window = SimpleNamespace(element_info=SimpleNamespace(element=root), window_text=lambda: "Test")
    adapter = object.__new__(server.UIAutomationAdapter)
    adapter._window_for = lambda _: window
    adapter.canonical_surface = lambda surface: surface
    adapter._last_uia_elements = {}
    adapter._last_pages = {}
    return adapter.snapshot("uia-1")


@pytest.mark.parametrize("failure", ["element", "children", None])
def test_cached_provider_completeness_and_public_click(monkeypatch, failure):
    children = [Cached("Save draft"), Cached("Other"), Cached("Third"), Cached("Fourth"), Cached("Fifth")]
    if failure == "children":
        children[1].fail_children = True
    root = Cached("root", children, fail_index=4 if failure == "element" else None)
    page = snapshot(monkeypatch, root)
    assert bool(getattr(page, "_grounder_partial_tree", False)) == bool(failure)
    core, adapter = _uia_batch_core(page)
    try:
        result = core.act({"op": "click", "exact_label": "Save draft"})
        if failure:
            assert result["error"]["code"] == "unavailable"
            assert not adapter.dispatched
        else:
            assert "error" not in result
            assert len(adapter.dispatched) == 1
    finally:
        core.close()


def test_fallback_child_failure_marks_root(monkeypatch):
    monkeypatch.setattr(extract, "shallow_uia_element", lambda info: {"children": []})
    class Info:
        def __init__(self, children=(), fail=False):
            self.items, self.fail = children, fail
        def children(self):
            if self.fail:
                raise RuntimeError("provider failed")
            return self.items
    assert extract.serialize_uia_element(Info([Info(fail=True)]))["_grounder_partial_tree"]
    assert not extract.serialize_uia_element(Info([Info()])).get("_grounder_partial_tree")


def test_cached_depth_limit_marks_partial(monkeypatch):
    monkeypatch.setattr(extract, "shallow_cached_uia_element", shallow)
    node, _ = extract.serialize_cached_uia_tree(Cached("root", [Cached("child")]), None, max_depth=1)
    assert node["_grounder_partial_tree"]


@pytest.mark.parametrize("lazy", [False, True])
def test_skipped_sibling_keeps_live_elements_aligned(monkeypatch, lazy):
    items = [Cached(name) for name in ("broken", "Save", "Cancel")]
    root = Cached("root", items)

    def read(element, defs):
        if element is items[0]:
            raise RuntimeError("unreadable child")
        return shallow(element, defs)

    monkeypatch.setattr(extract, "shallow_cached_uia_element", read)
    if lazy:
        walker = SimpleNamespace(
            GetFirstChildElement=lambda el: items[0] if el is root else None,
            GetNextSiblingElement=lambda el: items[items.index(el) + 1] if el is not items[-1] else None,
        )
        defs = SimpleNamespace(IUIA=lambda: SimpleNamespace(iuia=SimpleNamespace(ControlViewWalker=walker)))
        monkeypatch.setattr(extract, "_uia_live_defs", lambda: defs)
        monkeypatch.setattr(extract, "make_uia_element_cache_request", lambda _: None)
        tree, paths, meta = extract.serialize_uia_element_lazy(root)
        assert meta["truncated"]
    else:
        tree, paths = extract.serialize_cached_uia_tree(root, None)
        assert tree["_grounder_partial_tree"]
    assert [child["name"] for child in tree["children"]] == ["Save", "Cancel"]
    assert paths == {"0": root, "0.0": items[1], "0.1": items[2]}


@pytest.mark.parametrize("failure", ["first", "next", None])
def test_lazy_walker_reports_provider_failures(monkeypatch, failure):
    root, child = Cached("root"), Cached("Save draft")
    class Walker:
        def GetFirstChildElement(self, element):
            if element is root:
                if failure == "first":
                    raise RuntimeError("provider failed")
                return child
            return None
        def GetNextSiblingElement(self, element):
            if failure == "next":
                raise RuntimeError("provider failed")
            return None
    automation = SimpleNamespace(ControlViewWalker=Walker())
    defs = SimpleNamespace(IUIA=lambda: SimpleNamespace(iuia=automation))
    monkeypatch.setattr(extract, "_uia_live_defs", lambda: defs)
    monkeypatch.setattr(extract, "make_uia_element_cache_request", lambda _: None)
    monkeypatch.setattr(extract, "shallow_cached_uia_element", shallow)
    _, _, meta = extract.serialize_uia_element_lazy(root)
    assert bool(meta["truncated"]) == bool(failure)


def test_popup_without_confirmed_owner_requires_an_explicit_ref(monkeypatch):
    root = Cached("root", [Cached(name) for name in ("Save draft", "One", "Two", "Three", "Four")])
    page = snapshot(monkeypatch, root, popups=1)
    core, adapter = _uia_batch_core(page)
    try:
        error = core.act({"op": "click", "exact_label": "Save draft"})["error"]
        assert error["code"] == "unavailable"
        assert "popup" in error["detail"]
        assert not adapter.dispatched
    finally:
        core.close()
