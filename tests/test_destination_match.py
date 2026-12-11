from __future__ import annotations

from grounder_tool.server.destination_match import choose_path_match, discover_paths, nearest_path_matches
from grounder_tool.server.semantic import NavigationEdge, canonical_label


def edge(element_id: int, label: str, href: str, parent: tuple[str, ...] = ()) -> NavigationEdge:
    return NavigationEdge(
        element_id=element_id,
        node_id=f"n{element_id}",
        label=label,
        canonical=canonical_label(label),
        role="menuitem",
        tag="a",
        parent_path=parent,
        href=href,
        kind="menu",
    )


def furniture_tree() -> list[NavigationEdge]:
    return [
        edge(1, "Home & Kitchen", "/home-kitchen.html"),
        edge(2, "Furniture", "/home-kitchen/furniture.html"),
        edge(3, "Living Room Furniture", "/home-kitchen/furniture/living-room-furniture.html"),
        edge(4, "Accent Furniture", "/home-kitchen/furniture/accent-furniture.html"),
        edge(5, "Kitchen Furniture", "/home-kitchen/furniture/kitchen-furniture.html"),
    ]


def test_url_lineage_reconstructs_discovered_menu_paths():
    entries = discover_paths(furniture_tree())
    by_label = {item.edge.label: item.path for item in entries}
    assert by_label["Accent Furniture"] == ("Home & Kitchen", "Furniture", "Accent Furniture")


def test_partial_suffix_and_fuzzy_leaf_resolve_to_unique_full_path():
    entries = discover_paths(furniture_tree())
    match, candidates = choose_path_match(("Furniture", "Accent"), entries)
    assert match is not None
    assert match.path == ("Home & Kitchen", "Furniture", "Accent Furniture")
    assert match.score >= candidates[1].score if len(candidates) > 1 else True


def test_exact_leaf_wins_over_other_fuzzy_leaf_matches():
    entries = discover_paths(furniture_tree())
    match, _candidates = choose_path_match(("Furniture",), entries)
    assert match is not None
    assert match.path == ("Home & Kitchen", "Furniture")


def test_ambiguous_fuzzy_matches_return_full_candidate_paths_without_guessing():
    entries = discover_paths([
        *furniture_tree(),
        edge(6, "Accent Chairs", "/home-kitchen/furniture/accent-chairs.html"),
    ])
    match, candidates = choose_path_match(("Furniture", "Accent"), entries)
    assert match is None
    paths = [item.path for item in candidates]
    assert ("Home & Kitchen", "Furniture", "Accent Furniture") in paths
    assert ("Home & Kitchen", "Furniture", "Accent Chairs") in paths


def test_same_textual_path_with_distinct_targets_is_ambiguous():
    entries = discover_paths([
        edge(1, "Reviews", "/product/reviews"),
        edge(2, "Reviews", "/customer/reviews"),
    ])
    match, candidates = choose_path_match(("Reviews",), entries)
    assert match is None
    assert len(candidates) == 2


def test_nearest_paths_are_available_when_nothing_is_good_enough():
    entries = discover_paths(furniture_tree())
    nearest = nearest_path_matches(("Accent Tables",), entries)
    assert nearest
    assert nearest[0].path == ("Home & Kitchen", "Furniture", "Accent Furniture")


def test_nearest_paths_are_never_empty_when_navigation_was_discovered():
    entries = discover_paths(furniture_tree())
    nearest = nearest_path_matches(("zzzz unknown",), entries)
    assert nearest
    assert all(item.matched_by == "nearest" for item in nearest)


def test_more_specific_request_does_not_auto_resolve_to_broader_leaf():
    entries = discover_paths([
        edge(1, "Home & Kitchen", "/home-kitchen.html"),
        edge(2, "Furniture", "/home-kitchen/furniture.html"),
    ])
    match, candidates = choose_path_match(("Kitchen Furniture",), entries)
    assert match is None
    assert candidates


def test_close_leaf_typo_can_resolve_when_unique():
    entries = discover_paths([edge(1, "Accent", "/accent.html")])
    match, _candidates = choose_path_match(("Accnt",), entries)
    assert match is not None
    assert match.path == ("Accent",)


def test_letter_substitution_does_not_silently_open_a_different_category():
    entries = discover_paths([
        edge(1, "Men", "/men.html"),
        edge(2, "Shirts", "/men/shirts.html"),
    ])
    match, candidates = choose_path_match(("Shorts",), entries)
    assert match is None
    assert ("Men", "Shirts") in [item.path for item in candidates]


def test_url_lineage_normalises_each_navigation_href_once(monkeypatch):
    import grounder_tool.server.destination_match as destination_match

    count = 700
    edges = [
        edge(index + 1, f"Item {index}", f"/category-{index % 17}/section-{index % 5}/item-{index}.html")
        for index in range(count)
    ]
    calls = []
    original = destination_match._href_segments

    def counting(href: str):
        calls.append(href)
        return original(href)

    monkeypatch.setattr(destination_match, "_href_segments", counting)
    entries = discover_paths(edges)
    assert len(entries) == count
    assert len(calls) <= count


def test_navigation_target_segment_normalises_each_href_once(monkeypatch):
    from grounder_tool.server.navigation import DestinationNavigator, _href_path_segments
    from grounder_tool.server.navigation_model import Destination

    count = 700
    edges = [edge(1, "Category", "/category")]
    edges.extend(
        edge(index + 2, f"Item {index}", f"/category/item-{index}.html")
        for index in range(count)
    )
    calls = []

    def counting(href: str):
        calls.append(href)
        return _href_path_segments(href)

    monkeypatch.setattr("grounder_tool.server.navigation._href_path_segments", counting)
    out = DestinationNavigator._target_segment(None, Destination(("Category", "Item 3")), edges)
    assert out == "Item 3"
    assert len(calls) <= count + 1
