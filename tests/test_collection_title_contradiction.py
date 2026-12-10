import pytest

from grounder.records import Cell, Collection, Page, Row
from grounder_tool.server.collection_identity import remember_collection_aliases
from grounder_tool.server.errors import ServerError
from grounder_tool.server.inputs import resolve_collection_name
from grounder_tool.server.refs import SurfaceState


def search_page(query: str, rows: int = 3) -> Page:
    collection = Collection(
        "cards-1",
        "cards",
        "Items",
        [{"id": "title", "label": "Title"}, {"id": "price", "label": "Price"}],
        [
            Row(f"r{index}", cells=[Cell("title", f"item {index}"), Cell("price", str(index + 1), index + 1)])
            for index in range(rows)
        ],
    )
    return Page(
        "p",
        "http://shop.test/search?q=1",
        "shop.test",
        f"Search results for: '{query}' | Catalog",
        [1000, 700],
        [1000, 700],
        [],
        collections=[collection],
    )


def full_title(query: str) -> str:
    return f"Search results for: '{query}' / Products"


def test_stale_composite_collection_title_is_rejected():
    page = search_page("brass bolt 8")
    with pytest.raises(ServerError) as err:
        resolve_collection_name(page, full_title("copper knob 4"))
    assert err.value.code == "unknown_collection"
    assert "not on this page" in err.value.detail
    available = err.value.recovery["available_collections"]
    assert full_title("brass bolt 8") in {item["title"] for item in available}


def test_current_composite_collection_title_still_resolves_forgivingly():
    page = search_page("brass bolt 8")
    result = resolve_collection_name(page, "  SEARCH RESULTS FOR brass bolt 8, PRODUCTS  ")
    assert result[0] == "cards-1"


def test_generic_suffix_and_heading_prefix_matches_remain_forgiving():
    page = search_page("brass bolt 8")
    assert resolve_collection_name(page, "products")[0] == "cards-1"
    assert resolve_collection_name(page, "search results for")[0] == "cards-1"


def test_remembered_stale_collection_alias_is_not_structurally_rediscovered():
    old_page = search_page("copper knob 4")
    current_page = search_page("brass bolt 8")
    state = SurfaceState("s1", "web", "web", revision=1)
    remember_collection_aliases(state, old_page)
    state.revision = 2
    
    with pytest.raises(ServerError) as err:
        resolve_collection_name(current_page, full_title("copper knob 4"), state=state)
    assert err.value.code == "unknown_collection"
    assert "not on this page" in err.value.detail


def test_changed_visible_count_remains_forgiving():
    collection = Collection(
        "table-1",
        "table",
        "Orders (42)",
        [{"id": "title", "label": "Title"}, {"id": "price", "label": "Price"}],
        [Row("r1", cells=[Cell("title", "one"), Cell("price", "2", 2)]) for _ in range(2)],
    )
    page = Page("p", "http://shop.test/orders", "shop.test", "Orders", [1000, 700], [1000, 700], [], collections=[collection])
    assert resolve_collection_name(page, "orders")[0] == "table-1"


@pytest.mark.parametrize("requested,current,expected", [
    ("Orders (42) / Rows", "Orders (41) / Rows", False),
    ("Storage / Products", "Home Storage / Products", False),
    ("Garden / Products", "Kitchen / Products", True),
    ("Men's and Women's / Products", "Men's and Women's / Products", False),
    ("Search: 'red 12' / Products", "Search: 'red 14' / Products", True),
])
def test_contradiction_needs_a_positively_different_name(requested, current, expected):
    from grounder_tool.server.semantic import collection_title_contradiction

    assert collection_title_contradiction(requested, current) is expected
