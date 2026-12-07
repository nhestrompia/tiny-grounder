from grounder_tool.server.binder_render import binder_family


def test_binder_family_does_not_call_catalog_review_count_a_review_collection():
    collection = {"label": "Search results", "kind": "catalog", "columns": ["title", "price", "rating", "review_count"]}
    assert binder_family("Select single-unit Sony headphones, not bundles or accessories.", collection) == "catalog"


def test_binder_family_still_detects_review_collections():
    collection = {"label": "Reviews", "kind": "grid", "columns": ["title", "rating", "author", "content"]}
    assert binder_family("Get reviews with 4 stars or above.", collection) == "reviews"
