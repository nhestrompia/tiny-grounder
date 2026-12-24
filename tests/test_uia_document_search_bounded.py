"""Refless read_text finds the editor without walking row containers (Event Viewer timeout)."""
from __future__ import annotations

from types import SimpleNamespace

from grounder_tool.server import uia


class Node:
    def __init__(self, control_type, children=(), area=0, text=False):
        self.element_info = SimpleNamespace(control_type=control_type)
        self._children = list(children)
        self.area = area
        self.text = text
        self.visited = False

    def children(self):
        self.visited = True
        return self._children

    def rectangle(self):
        return SimpleNamespace(width=lambda: self.area, height=lambda: 1)


def test_document_search_skips_lists_and_picks_largest_editor(monkeypatch):
    monkeypatch.setattr(uia, "_text_pattern_document_range", lambda node: object() if node.text else None)
    rows = [Node("ListItem", [Node("Edit", area=5, text=True)]) for _ in range(5000)]
    event_list = Node("List", rows)
    small = Node("Edit", area=10, text=True)
    big = Node("Document", area=500, text=True)
    window = Node("Window", [Node("Pane", [event_list, small]), Node("Pane", [big])])

    assert uia._surface_document_control(window) is big
    assert not event_list.visited
    assert not any(row.visited for row in rows[:10])


def test_document_search_stops_at_its_node_budget(monkeypatch):
    monkeypatch.setattr(uia, "_text_pattern_document_range", lambda node: object() if node.text else None)
    monkeypatch.setattr(uia, "DOCUMENT_SEARCH_NODES", 50)
    deep = Node("Document", area=100, text=True)
    window = Node("Window", [Node("Pane") for _ in range(200)] + [deep])
    assert uia._surface_document_control(window) is None


class Rect:
    def __init__(self, left, top, right, bottom):
        self.left, self.top, self.right, self.bottom = left, top, right, bottom


class Box:
    def __init__(self, control_type, rect, children=()):
        self.element_info = SimpleNamespace(control_type=control_type)
        self._rect = rect
        self._children = list(children)

    def rectangle(self):
        return self._rect

    def children(self):
        return self._children


def test_report_view_rows_are_hit_on_their_first_cell():
    name_cell = Box("Text", Rect(20, 100, 120, 118))
    row = Box("ListItem", Rect(10, 100, 700, 118), [name_cell])
    assert uia._control_hit_point(row) == (70, 109)


def test_rows_without_a_cell_are_hit_near_the_left_edge_and_other_controls_at_centre():
    assert uia._control_hit_point(Box("ListItem", Rect(10, 100, 700, 118))) == (50, 109)
    assert uia._control_hit_point(Box("Button", Rect(10, 100, 700, 118))) == (355, 109)
    assert uia._control_hit_point(Box("ListItem", Rect(10, 100, 100, 118))) == (55, 109)
