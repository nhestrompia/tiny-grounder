"""Deterministic Windows UIA document discovery without a live provider."""

from types import SimpleNamespace
import sys

import pytest

from grounder_tool.server import uia
from grounder_tool.server.adapter import AdapterError


TYPES = {1: "Window", 2: "Pane", 3: "Document", 4: "Edit"}
TYPES.update({index: name for index, name in enumerate(sorted(uia.DOCUMENT_SEARCH_SKIP), 10)})


class Node:
    def __init__(self, kind="Pane", children=(), area=10, readable=True):
        self.CurrentControlType = next(key for key, value in TYPES.items() if value == kind)
        self.children_list = list(children)
        self.next_sibling = None
        for left, right in zip(self.children_list, self.children_list[1:]):
            left.next_sibling = right
        self.area = area
        self.readable = readable
        self.element_info = SimpleNamespace(element=self)

    def rectangle(self):
        return SimpleNamespace(width=lambda: self.area, height=lambda: 1)

    def descendants(self, **kwargs):
        pytest.fail("bulk descendants walk")

    def children(self):
        pytest.fail("bulk children walk")


@pytest.fixture
def provider(monkeypatch):
    state = SimpleNamespace(now=0.0, calls=[], late_calls=[], on_call=lambda kind, node: None)

    def assert_before_deadline():
        if state.now >= uia.DOCUMENT_SEARCH_SECONDS:
            state.late_calls.append(state.now)
        assert state.now < uia.DOCUMENT_SEARCH_SECONDS, "provider called after deadline"

    class Walker:
        def GetFirstChildElement(self, node):
            assert_before_deadline()
            state.calls.append(("first", node))
            state.on_call("first", node)
            return node.children_list[0] if node.children_list else None

        def GetNextSiblingElement(self, node):
            assert_before_deadline()
            state.calls.append(("next", node))
            state.on_call("next", node)
            return node.next_sibling

    iuia = SimpleNamespace(iuia=SimpleNamespace(ControlViewWalker=Walker()), known_control_type_ids=TYPES)
    original_rectangle = Node.rectangle

    def rectangle(node):
        assert_before_deadline()
        return original_rectangle(node)

    def wrapper(node):
        assert_before_deadline()
        return node

    def pattern(node):
        assert_before_deadline()
        return object() if node.readable else None

    monkeypatch.setitem(sys.modules, "pywinauto", SimpleNamespace(uia_defines=SimpleNamespace(IUIA=lambda: iuia)))
    monkeypatch.setattr(Node, "rectangle", rectangle)
    monkeypatch.setattr(uia, "_uia_wrapper_for_element", wrapper)
    monkeypatch.setattr(uia, "_text_pattern_document_range", pattern)
    monkeypatch.setattr(uia.time, "monotonic", lambda: state.now)
    return state


def test_search_selects_largest_readable_editor_and_descends_inside_editors(provider):
    nested = Node("Document", area=200)
    outer = Node("Edit", [nested], area=20, readable=False)
    root = Node("Window", [Node("Document", area=100), outer, Node("Edit", area=150)])
    assert uia._surface_document_control(root) is nested


def test_equal_area_document_keeps_precedence_over_edit(provider):
    document = Node("Document")
    assert uia._surface_document_control(Node("Window", [Node("Edit"), document])) is document


@pytest.mark.parametrize("kind", sorted(uia.DOCUMENT_SEARCH_SKIP))
def test_search_does_not_enumerate_rows_or_commands(provider, kind):
    rows = Node(kind, [Node("Document", area=1000)])
    editor = Node("Document", area=100)
    assert uia._surface_document_control(Node("Window", [rows, editor])) is editor
    assert ("first", rows) not in provider.calls


def test_completed_empty_search_retains_not_actionable_error(provider):
    with pytest.raises(AdapterError) as raised:
        uia.perform_uia_action(Node("Window", [Node("Edit", readable=False)]), None, {"op": "read_text"})
    assert raised.value.code == "not_actionable"
    assert raised.value.detail == "the surface exposes no readable text control; pass an explicit ref"


def test_node_limit_stops_sibling_chain_and_rejects_partial_winner(provider, monkeypatch):
    monkeypatch.setattr(uia, "DOCUMENT_SEARCH_NODES", 3)
    editor = Node("Document")
    siblings = [editor, Node(), Node(), Node("Document", area=1000)]
    with pytest.raises(AdapterError) as raised:
        uia.perform_uia_action(Node("Window", siblings), None, {"op": "read_text"})
    assert raised.value.code == "timeout"
    assert raised.value.recovery["document_search"] == {
        "budget_exhausted": "nodes", "nodes": 3, "node_limit": 3, "seconds_limit": 3.0,
    }
    assert [kind for kind, _ in provider.calls] == ["first", "next", "next"]


def test_cycle_is_bounded_even_when_provider_repeats_a_sibling(provider, monkeypatch):
    monkeypatch.setattr(uia, "DOCUMENT_SEARCH_NODES", 4)
    node = Node()
    node.next_sibling = node
    with pytest.raises(AdapterError, match="exhausted its budget"):
        uia._surface_document_control(Node("Window", [node]))
    assert len(provider.calls) == 4


@pytest.mark.parametrize("operation", ["first", "next", "pattern", "rectangle", "wrapper", "type"])
def test_deadline_is_checked_between_provider_calls(provider, monkeypatch, operation):
    editor = Node("Document")
    root = Node("Window", [editor, Node("Document", area=1000)])

    def expire():
        provider.now = uia.DOCUMENT_SEARCH_SECONDS

    if operation in {"first", "next"}:
        provider.on_call = lambda kind, node: expire() if kind == operation else None
    elif operation == "pattern":
        monkeypatch.setattr(uia, "_text_pattern_document_range", lambda node: expire() or object())
    elif operation == "rectangle":
        monkeypatch.setattr(editor, "rectangle", lambda: expire() or SimpleNamespace(width=lambda: 10, height=lambda: 1))
    elif operation == "wrapper":
        monkeypatch.setattr(uia, "_uia_wrapper_for_element", lambda node: expire() or node)
    else:
        class SlowType(Node):
            @property
            def CurrentControlType(self):
                expire()
                return 3

            @CurrentControlType.setter
            def CurrentControlType(self, value):
                pass

        root = Node("Window", [SlowType("Document")])

    with pytest.raises(AdapterError) as raised:
        uia._surface_document_control(root)
    assert raised.value.code == "timeout"
    assert raised.value.recovery["document_search"]["budget_exhausted"] == "time"
    assert len(provider.calls) == (2 if operation == "next" else 1)
    assert provider.late_calls == []


@pytest.mark.parametrize("operation", ["first", "next"])
def test_failed_navigation_never_returns_a_partial_winner(provider, operation):
    broken = Node()
    editor = Node("Document")

    def fail_subtree(kind, node):
        if kind == operation and node is broken:
            raise RuntimeError("stale provider element")

    provider.on_call = fail_subtree
    with pytest.raises(AdapterError) as raised:
        uia._surface_document_control(Node("Window", [Node("Edit", area=2), broken, editor]))
    assert raised.value.code == "unavailable"


def test_explicit_ref_bypasses_document_search(provider, monkeypatch):
    monkeypatch.setattr(uia, "DOCUMENT_SEARCH_NODES", 0)
    monkeypatch.setattr(uia, "_control_text_content", lambda node: "hello\n")
    receipt = uia.perform_uia_action(Node("Window"), Node("Edit"), {"op": "read_text"})
    assert receipt == {
        "method": "UIA text read", "text": "hello\n", "structure_mutating": False,
        "ends_with_newline": True, "line_count": 1,
    }
    assert provider.calls == []


def test_missing_incremental_walker_reports_unavailable_without_bulk_fallback(provider, monkeypatch):
    monkeypatch.setitem(sys.modules, "pywinauto", SimpleNamespace(uia_defines=SimpleNamespace(IUIA=lambda: None)))
    with pytest.raises(AdapterError) as raised:
        uia._surface_document_control(Node("Window"))
    assert raised.value.code == "unavailable"
    assert "explicit ref" in raised.value.detail
    assert provider.calls == []
