"""A bare row key that two collections share resolves once the caller names the collection."""
from __future__ import annotations

import pytest

from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool.server.errors import ServerError
from grounder_tool.server.refs import SurfaceState, commit_page
from grounder_tool.server.row_actions import resolve_row_scoped_action


def _page() -> tuple[Page, SurfaceState]:
    items = Element(id=1, node_id="n1", role="listitem", text="cartographer-target.txt", context="Items View")
    nav = Element(id=2, node_id="n2", role="listitem", text="cartographer-target.txt", context="Quick access")
    collections = [
        Collection(id="list-2", kind="list", label="Items View",
                   rows=[Row(key="row-400", cells=[Cell(column="name", text="cartographer-target.txt")], actions=[1])]),
        Collection(id="list-3", kind="list", label="Quick access",
                   rows=[Row(key="row-400", cells=[Cell(column="name", text="cartographer-target.txt")], actions=[2])]),
    ]
    page = Page("uia", "", "windows", "Explorer", [1000, 700], [1000, 700], [items, nav], collections=collections)
    state = SurfaceState("uia-1", "uia", "window")
    commit_page(state, page)
    return page, state


def test_shared_row_key_without_collection_is_ambiguous_and_names_the_collections():
    page, state = _page()
    with pytest.raises(ServerError) as excinfo:
        resolve_row_scoped_action({"op": "click", "ref": "row-400"}, page, state)
    assert excinfo.value.code == "ambiguous_row"
    assert excinfo.value.recovery["collections"] == ["list-2", "list-3"]


@pytest.mark.parametrize("name", ["Items View", "list-2"])
def test_collection_argument_disambiguates_a_shared_row_key(name):
    page, state = _page()
    rewritten, notes = resolve_row_scoped_action({"op": "click", "ref": "row-400", "collection": name}, page, state)
    assert notes[0]["row"]["collection"] == "list-2"
    assert rewritten["op"] == "click"
